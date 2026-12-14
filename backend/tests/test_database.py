import secrets
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from api_common import ApiError
from database import MIGRATIONS, Database


def test_versioned_migrations_save_existing_users_and_orders(tmp_path):
    path = tmp_path / "original.db"
    with sqlite3.connect(path) as old:
        for statement in MIGRATIONS[0][:2]:
            old.execute(statement)
        old.execute("INSERT INTO users(email,password_hash,is_vip,vip_expire_at) VALUES(?,?,1,?)",
                    ("legacy@example.test", "legacy-hash", "2030-04-20T00:00:00Z"))
        old.execute("INSERT INTO orders(order_no,user_id,amount,status) VALUES(?,1,990,'paid')", ("SA1234567890123456abcd",))
    db = Database(path)
    db.migrate()
    db.migrate()
    assert db.ready()
    with db.connection() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("SELECT status FROM orders").fetchone()["status"] == "paid"
        assert conn.execute("SELECT vip_expire_at FROM users").fetchone()["vip_expire_at"] == "2030-04-20T00:00:00Z"
        assert conn.execute("SELECT COUNT(*) FROM entitlement_grants").fetchone()[0] == 0
    backup = tmp_path / "backup.db"
    db.backup(backup)
    restored = Database(backup)
    assert restored.ready()
    assert restored.get_user(1)["email"] == "legacy@example.test"
    with pytest.raises(FileExistsError):
        db.backup(backup)


def test_simultaneous_quota_reservations_are_capped_and_released(svc, account):
    user, _ = account
    barrier = threading.Barrier(8)
    ids = [secrets.token_hex(20) for _ in range(8)]

    def attempt(job_id):
        barrier.wait(timeout=10)
        try:
            svc.quota.reserve(user["id"], job_id)
            return job_id
        except ApiError as exc:
            assert exc.code == "QUOTA_EXHAUSTED"
            return None

    with ThreadPoolExecutor(8) as pool:
        obtained = [x for x in pool.map(attempt, ids) if x]
    assert len(obtained) == 3
    assert svc.quota.remaining(user["id"])["remaining"] == 0
    svc.quota.finish(obtained[0], False)
    assert svc.quota.remaining(user["id"])["remaining"] == 1
    svc.quota.finish(obtained[1], True)
    assert svc.quota.remaining(user["id"])["remaining"] == 1
    with pytest.raises(ApiError, match="此请求已处理"):
        svc.quota.reserve(user["id"], obtained[0])


def test_utc_day_boundary_and_provider_budget(svc, account, monkeypatch):
    user, _ = account
    old = datetime(2026, 12, 11, 23, 59, tzinfo=timezone.utc)
    new = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("quota.utcnow", lambda: old)
    job = secrets.token_hex(20)
    svc.quota.reserve(user["id"], job)
    svc.quota.finish(job, True)
    assert svc.quota.remaining(user["id"])["remaining"] == 2
    cap = svc.settings.ai_daily_token_budget
    svc.quota.charge("llm_tokens", cap)
    with pytest.raises(ApiError) as error:
        svc.quota.charge("llm_tokens", 1)
    assert error.value.code == "AI_BUDGET"
    monkeypatch.setattr("quota.utcnow", lambda: new)
    assert svc.quota.remaining(user["id"])["remaining"] == 3
    svc.quota.charge("llm_tokens", 1)
