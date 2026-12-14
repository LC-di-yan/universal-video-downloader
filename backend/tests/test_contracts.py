import re
import sqlite3
from pathlib import Path

import pytest


def test_all_business_routes_are_documented(app):
    document = Path(__file__).resolve().parents[2] / "docs" / "API.md"
    actual = {
        (verb, row.rule)
        for row in app.url_map.iter_rules()
        for verb in row.methods & {"GET", "POST", "DELETE"}
    }
    stated = set(re.findall(r"^\| (GET|POST|DELETE) \| \x60(/api/[^\x60]+)\x60", document.read_text("utf-8"), flags=re.M))
    assert actual == stated


def test_database_refuses_invalid_order_transitions_and_snapshot_edits(svc, account):
    user, _ = account
    order = svc.orders.new(user["id"], "purchase_idempotency_A")
    with pytest.raises(sqlite3.IntegrityError), svc.db.write() as conn:
        conn.execute("UPDATE orders SET status='refunded' WHERE id=?", (order["id"],))
    with pytest.raises(sqlite3.IntegrityError), svc.db.write() as conn:
        conn.execute("UPDATE orders SET amount=500 WHERE id=?", (order["id"],))
    assert svc.orders.find(user["id"], order["order_no"])["amount"] == 990
