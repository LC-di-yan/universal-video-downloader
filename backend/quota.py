"""Atomic usage reservations and conservative provider spend guards."""

import sqlite3
import time

from api_common import ApiError
from database import utcnow, vip_active


class Quota:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings

    def day(self, now=None):
        return (now or utcnow()).astimezone(self.settings.business_tz).date().isoformat()

    def reserve(self, user_id, job_id):
        now = utcnow()
        epoch = int(now.timestamp())
        day = self.day(now)
        with self.db.write() as conn:
            if conn.execute("SELECT 1 FROM ai_job_tombstones WHERE job_id=?", (job_id,)).fetchone():
                raise ApiError(409, "JOB_ALREADY_USED", "此请求已处理或过期，请刷新后重新发起")
            user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if user is None:
                raise ApiError(401, "LOGIN_REQUIRED", "请先登录")
            if vip_active(user, now):
                units = 0
            else:
                used = self._used(conn, user, day, epoch)
                if used >= self.settings.free_daily_limit:
                    raise ApiError(429, "QUOTA_EXHAUSTED", "今日免费 AI 次数已用完")
                units = 1
            conn.execute("INSERT INTO ai_job_tombstones VALUES(?,?)", (job_id, day))
            conn.execute(
                "INSERT INTO ai_reservations VALUES(?,?,?,'reserved',?,?)",
                (job_id, user_id, day, epoch + self.settings.job_seconds + 60, units),
            )

    def _used(self, conn, user, day, epoch):
        previous = int(user["daily_summary_count"] or 0) if user["last_summary_date"] == day else 0
        row = conn.execute(
            """SELECT COALESCE(SUM(units),0) FROM ai_reservations
                WHERE user_id=? AND day=? AND (state='settled' OR (state='reserved' AND expires>?))""",
            (user["id"], day, epoch),
        ).fetchone()
        return previous + row[0]

    def remaining(self, user_id):
        now = utcnow()
        user = self.db.get_user(user_id)
        limit = self.settings.free_daily_limit
        if user is None:
            return {"remaining": 0, "limit": limit}
        if vip_active(user, now):
            return {"remaining": -1, "limit": limit}
        with self.db.connection() as conn:
            used = self._used(conn, user, self.day(now), int(now.timestamp()))
        return {"remaining": max(0, limit - used), "limit": limit}

    def finish(self, job_id, useful):
        # A successful result must not be published before this write commits.
        with self.db.write() as conn:
            row = conn.execute(
                """UPDATE ai_reservations SET state=?
                    WHERE job_id=? AND state='reserved'""",
                ("settled" if useful else "released", job_id),
            )
            if useful and not row.rowcount:
                raise sqlite3.IntegrityError("missing quota reservation")

    def charge(self, kind, units):
        cap = self.settings.asr_daily_seconds if kind == "asr_seconds" else self.settings.ai_daily_token_budget
        with self.db.write() as conn:
            day = self.day()
            row = conn.execute("SELECT units FROM ai_spend WHERE day=? AND kind=?", (day, kind)).fetchone()
            if units <= 0 or units + (row["units"] if row else 0) > cap:
                raise ApiError(503, "AI_BUDGET", "AI 服务已达到今日用量上限")
            conn.execute("""INSERT INTO ai_spend VALUES(?,?,?)
                ON CONFLICT(day,kind) DO UPDATE SET units=ai_spend.units+excluded.units""", (day, kind, units))

    def sweep(self):
        day = self.day()
        with self.db.write() as conn:
            conn.execute("DELETE FROM ai_reservations WHERE day < date(?, '-2 day') AND expires < ?", (day, int(time.time())))
            conn.execute("DELETE FROM ai_spend WHERE day < date(?, '-14 day')", (day,))
            conn.execute("DELETE FROM ai_job_tombstones WHERE day < date(?, '-14 day')", (day,))
