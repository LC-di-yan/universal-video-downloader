"""SQLite connection lifecycle and versioned migrations."""

import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def utcnow():
    return datetime.now(timezone.utc)


def parse_time(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    except (TypeError, ValueError):
        return None


def vip_active(user, now):
    expiry = parse_time(user["vip_expire_at"])
    return bool(user["is_vip"] and expiry and expiry > now)


MIGRATIONS = (
    (
        """CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, is_vip INTEGER DEFAULT 0, vip_expire_at TEXT,
            daily_summary_count INTEGER DEFAULT 0, last_summary_date TEXT,
            created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now'))
        )""",
        """CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, order_no TEXT UNIQUE NOT NULL,
            user_id INTEGER NOT NULL REFERENCES users(id), amount INTEGER NOT NULL,
            currency TEXT DEFAULT 'cny', status TEXT DEFAULT 'pending',
            plan_type TEXT DEFAULT 'monthly', stripe_session_id TEXT UNIQUE,
            stripe_payment_intent_id TEXT, paid_at TEXT,
            created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now'))
        )""",
        "DROP INDEX IF EXISTS idx_users_email",
        "DROP INDEX IF EXISTS idx_orders_user_id",
        "CREATE INDEX IF NOT EXISTS orders_user_created ON orders(user_id, created_at DESC, id DESC)",
        "CREATE INDEX IF NOT EXISTS users_email_normalized ON users(lower(trim(email)))",
        """CREATE TABLE rate_windows (
            bucket TEXT NOT NULL, window INTEGER NOT NULL, hits INTEGER NOT NULL,
            expires INTEGER NOT NULL, PRIMARY KEY(bucket, window)
        )""",
        "CREATE INDEX rate_expiry ON rate_windows(expires)",
        "CREATE TABLE revoked_sessions (jti TEXT PRIMARY KEY, expires INTEGER NOT NULL)",
    ),
    (
        """CREATE TABLE ai_reservations (
            job_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            day TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('reserved', 'settled', 'released')),
            expires INTEGER NOT NULL, units INTEGER NOT NULL CHECK(units IN (0, 1))
        )""",
        "CREATE INDEX ai_reservations_user_day ON ai_reservations(user_id, day, state)",
        "CREATE INDEX ai_reservations_day ON ai_reservations(day)",
        """CREATE TABLE ai_spend (
            day TEXT NOT NULL, kind TEXT NOT NULL,
            units INTEGER NOT NULL CHECK(units >= 0), PRIMARY KEY(day, kind)
        )""",
        """CREATE TABLE ai_job_tombstones (
            job_id TEXT PRIMARY KEY, day TEXT NOT NULL
        )""",
        "CREATE INDEX ai_job_tombstones_day ON ai_job_tombstones(day)",
    ),
    (
        "ALTER TABLE orders ADD COLUMN request_key TEXT",
        "CREATE UNIQUE INDEX orders_purchase_key ON orders(user_id, request_key) WHERE request_key IS NOT NULL",
        "CREATE INDEX orders_payment_intent ON orders(stripe_payment_intent_id)",
        "CREATE INDEX orders_status_id ON orders(status, id)",
        """CREATE TABLE stripe_events (
            event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, order_no TEXT,
            verdict TEXT NOT NULL CHECK (verdict IN ('processed', 'ignored', 'retry', 'review')),
            reason TEXT, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE vip_baselines (
            user_id INTEGER PRIMARY KEY REFERENCES users(id), expires_at TEXT
        )""",
        """CREATE TABLE entitlement_grants (
            order_id INTEGER PRIMARY KEY REFERENCES orders(id), user_id INTEGER NOT NULL REFERENCES users(id),
            payment_intent TEXT UNIQUE NOT NULL, granted_at TEXT NOT NULL,
            months INTEGER NOT NULL CHECK(months > 0), revoked_at TEXT
        )""",
        "CREATE INDEX entitlement_user_time ON entitlement_grants(user_id, granted_at, order_id)",
        """CREATE TABLE entitlement_adjustments (
            order_id INTEGER NOT NULL REFERENCES orders(id), kind TEXT NOT NULL,
            event_id TEXT NOT NULL REFERENCES stripe_events(event_id), created_at TEXT NOT NULL,
            PRIMARY KEY(order_id, kind)
        )""",
    ),
    (
        """CREATE TRIGGER validate_new_order BEFORE INSERT ON orders
            WHEN NEW.status NOT IN ('creating','pending') OR NEW.status IS NULL
              OR typeof(NEW.amount) != 'integer' OR NEW.amount <= 0
              OR NEW.currency IS NULL OR NEW.currency NOT GLOB '[a-z][a-z][a-z]'
              OR NEW.plan_type NOT IN ('monthly','yearly') OR NEW.plan_type IS NULL
            BEGIN SELECT RAISE(ABORT,'invalid order'); END""",
        """CREATE TRIGGER protect_order_snapshot BEFORE UPDATE OF amount,currency,plan_type,user_id,order_no ON orders
            WHEN NEW.amount IS NOT OLD.amount OR NEW.currency IS NOT OLD.currency
              OR NEW.plan_type IS NOT OLD.plan_type OR NEW.user_id IS NOT OLD.user_id
              OR NEW.order_no IS NOT OLD.order_no
            BEGIN SELECT RAISE(ABORT,'immutable order snapshot'); END""",
        """CREATE TRIGGER validate_order_transition BEFORE UPDATE OF status ON orders
            WHEN NEW.status IS NOT OLD.status AND NOT COALESCE((
              (OLD.status = 'creating' AND NEW.status IN ('pending','creation_failed','expired','payment_failed','paid'))
              OR (OLD.status = 'pending' AND NEW.status IN ('expired','payment_failed','paid'))
              OR (OLD.status IN ('expired','payment_failed') AND NEW.status = 'paid')
              OR (OLD.status = 'paid' AND NEW.status = 'refunded')
            ), 0)
            BEGIN SELECT RAISE(ABORT,'invalid order state transition'); END""",
    ),
)


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self):
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def migrate(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("无法启用 SQLite WAL；请检查本地持久卷")
        with self.write() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError("数据库架构比应用更新，请勿降级启动")
            for i in range(version, len(MIGRATIONS)):
                for statement in MIGRATIONS[i]:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version={i + 1}")

    def ready(self):
        with self.connection() as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)

    def get_user(self, user_id):
        with self.connection() as conn:
            return conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()

    def find_user(self, email):
        with self.connection() as conn:
            # Do not merge pre-migration accounts which only differ by case.
            rows = conn.execute(
                "SELECT * FROM users WHERE lower(trim(email))=? LIMIT 2", (email.lower(),)
            ).fetchall()
            if len(rows) == 1:
                return rows[0]
            return next((row for row in rows if row["email"] == email), None)

    def register_user(self, email, password_hash):
        with self.write() as conn:
            if conn.execute("SELECT 1 FROM users WHERE lower(trim(email))=? LIMIT 1", (email,)).fetchone():
                return None
            uid = conn.execute(
                "INSERT INTO users(email, password_hash) VALUES(?,?)", (email, password_hash),
            ).lastrowid
            return conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def session_revoked(self, jti):
        with self.connection() as conn:
            return conn.execute("SELECT 1 FROM revoked_sessions WHERE jti=?", (jti,)).fetchone() is not None

    def revoke_session(self, jti, expires):
        with self.write() as conn:
            conn.execute("DELETE FROM revoked_sessions WHERE expires<=?", (int(time.time()),))
            conn.execute("INSERT OR IGNORE INTO revoked_sessions VALUES(?,?)", (jti, expires))

    def allow_rate(self, keys, seconds):
        now = int(time.time())
        window = now // seconds
        end = (window + 1) * seconds
        with self.write() as conn:
            conn.execute("DELETE FROM rate_windows WHERE expires<=?", (now,))
            for bucket, limit in keys:
                row = conn.execute("SELECT hits FROM rate_windows WHERE bucket=? AND window=?", (bucket, window)).fetchone()
                if row is not None and row["hits"] >= limit:
                    return False
            for bucket, _ in keys:
                conn.execute("""INSERT INTO rate_windows VALUES(?,?,1,?)
                    ON CONFLICT(bucket,window) DO UPDATE SET hits=hits+1""", (bucket, window, end))
        return True

    def backup(self, target: Path):
        target = Path(target).resolve()
        if target == self.path.resolve():
            raise ValueError("备份目标不能是原库")
        with target.open("xb"):
            pass
        dest = None
        try:
            dest = sqlite3.connect(target)
            with self.connection() as source:
                source.backup(dest)
            if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("数据库备份校验失败")
        except Exception:
            if dest:
                dest.close()
            target.unlink(missing_ok=True)
            raise
        finally:
            if dest:
                dest.close()
