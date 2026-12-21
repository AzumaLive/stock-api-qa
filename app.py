"""Local inventory service for black-box HTTP tests."""

import sqlite3
from contextlib import closing
from uuid import uuid4

from flask import Flask, jsonify, request


def create_app(path):
    app = Flask(__name__)

    def connect():
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS stock (
                sku TEXT PRIMARY KEY, available INTEGER CHECK(available >= 0)
            );
            INSERT OR IGNORE INTO stock VALUES ('CAM', 5), ('MIC', 1);
            CREATE TABLE IF NOT EXISTS holds (
                id TEXT PRIMARY KEY, token TEXT UNIQUE, sku TEXT,
                qty INTEGER, status TEXT
            );
        """)

    def error(code, status):
        return jsonify(error=code), status

    def lookup(db, field, value):
        assert field in ("token", "id")
        return db.execute(
            f"SELECT id, sku, qty, status FROM holds WHERE {field}=?", (value,)
        ).fetchone()

    @app.get("/stock/<sku>")
    def inventory(sku):
        with closing(connect()) as db:
            row = db.execute("SELECT * FROM stock WHERE sku=?", (sku,)).fetchone()
            return jsonify(dict(row)) if row else error("unknown_sku", 404)

    @app.post("/holds")
    def reserve():
        token = request.headers.get("Idempotency-Key", "").strip()
        if not token:
            return error("missing_key", 400)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("sku"), str):
            return error("invalid_body", 400)
        sku, qty = data["sku"], data.get("qty")
        if type(qty) is not int or not 1 <= qty <= 5:
            return error("invalid_qty", 422)
        with closing(connect()) as db, db:
            # Serialize key lookup and stock mutation in one write transaction.
            db.execute("BEGIN IMMEDIATE")
            old = lookup(db, "token", token)
            if old:
                if (old["sku"], old["qty"]) != (sku, qty):
                    return error("key_conflict", 409)
                return jsonify(dict(old)), 200
            row = db.execute(
                "SELECT available FROM stock WHERE sku=?", (sku,)
            ).fetchone()
            if not row:
                return error("unknown_sku", 404)
            if row["available"] < qty:
                return error("out_of_stock", 409)
            db.execute("UPDATE stock SET available=available-? WHERE sku=?", (qty, sku))
            db.execute(
                "INSERT INTO holds VALUES (?,?,?,?,'active')",
                (uuid4().hex, token, sku, qty),
            )
            return jsonify(dict(lookup(db, "token", token))), 201

    @app.delete("/holds/<hold_id>")
    def cancel(hold_id):
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = lookup(db, "id", hold_id)
            if not row:
                return error("unknown_hold", 404)
            if row["status"] == "active":
                db.execute(
                    "UPDATE stock SET available=available+? WHERE sku=?",
                    (row["qty"], row["sku"]),
                )
                db.execute("UPDATE holds SET status='cancelled' WHERE id=?", (hold_id,))
            return "", 204

    return app


if __name__ == "__main__":
    create_app("demo.db").run(port=5050)
