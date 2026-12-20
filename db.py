# -*- coding: utf-8 -*-
"""Database layer: SQLite connection, schema init, seed data, order helpers.

All stock mutations happen inside a single connection + transaction so that
check-and-decrement is atomic.
"""
import json
import os
import sqlite3
import time

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "diancai.db")

ORDER_CANCELLABLE_WINDOW = 300  # seconds after creation a customer may cancel

# Allowed status transitions for the admin panel.
STATUS_TRANSITIONS = {
    "待付款": {"已付款", "已取消"},
    "已付款": {"制作中", "已取消"},
    "制作中": {"已完成"},
    "已完成": set(),
    "已取消": set(),
}


def connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """Create tables and seed sample data on first run. Idempotent."""
    conn = connect()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS dishes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            stock INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS cookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            extra_price REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS condiments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            extra_price REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_no TEXT NOT NULL UNIQUE,
            customer_name TEXT NOT NULL,
            customer_phone TEXT NOT NULL,
            table_no TEXT,
            note TEXT,
            pickup_time TEXT,
            items_json TEXT NOT NULL,
            total REAL NOT NULL,
            status TEXT NOT NULL DEFAULT '待付款',
            source TEXT NOT NULL DEFAULT '扫码',
            created_at INTEGER NOT NULL,
            created_iso TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_orders_no ON orders(order_no);
        """
    )
    if cur.execute("SELECT COUNT(*) AS c FROM dishes").fetchone()["c"] == 0:
        seed(conn)
    conn.commit()
    conn.close()


def seed(conn):
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO dishes(name, price, stock) VALUES (?,?,?)",
        [
            ("红烧排骨", 38.0, 10),
            ("清炒西兰花", 15.0, 20),
            ("酸菜鱼", 45.0, 8),
            ("番茄蛋汤", 12.0, 30),
            ("米饭", 3.0, 100),
        ],
    )
    cur.executemany(
        "INSERT INTO cookings(name, extra_price) VALUES (?,?)",
        [("炒", 0), ("蒸", 2.0), ("煮", 2.0), ("煎", 3.0)],
    )
    cur.executemany(
        "INSERT INTO condiments(name, extra_price) VALUES (?,?)",
        [("辣椒", 1.0), ("蒜", 0.5), ("姜", 0.5), ("葱花", 0)],
    )


def make_order_no():
    return time.strftime("%y%m%d%H%M%S") + str(int(time.time() * 1000) % 100)


def compute_unit_price(conn, item):
    """Return (unit_price, dish_row) for one cart item; raises ValueError on bad input.

    item: {dish_id, cooking_id, condiment_ids, qty}
    """
    dish = conn.execute("SELECT * FROM dishes WHERE id=?", (item["dish_id"],)).fetchone()
    if dish is None:
        raise ValueError("菜品不存在")
    qty = int(item.get("qty") or 1)
    if qty < 1:
        raise ValueError("数量必须大于 0")
    cooking = conn.execute(
        "SELECT * FROM cookings WHERE id=?", (item.get("cooking_id"),)
    ).fetchone()
    extra = cooking["extra_price"] if cooking else 0.0
    for cid in item.get("condiment_ids") or []:
        row = conn.execute("SELECT * FROM condiments WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError("调料不存在")
        extra += row["extra_price"]
    return round(dish["price"] + extra, 2), dict(dish)


def check_and_decrement_stock(conn, items):
    """Atomically verify stock for every dish and decrement it.

    Raises ValueError (with a readable message) when stock is insufficient.
    Caller must be inside the same transaction.
    """
    # Sum quantities per dish
    per_dish = {}
    for it in items:
        d = it["dish_id"]
        per_dish[d] = per_dish.get(d, 0) + int(it.get("qty") or 1)
    for dish_id, need in per_dish.items():
        row = conn.execute(
            "SELECT name, stock FROM dishes WHERE id=?", (dish_id,)
        ).fetchone()
        if row is None:
            raise ValueError("菜品不存在")
        if row["stock"] < need:
            raise ValueError(
                "「%s」库存不足：现有 %d 份，需要 %d 份" % (row["name"], row["stock"], need)
            )
    for dish_id, need in per_dish.items():
        conn.execute("UPDATE dishes SET stock = stock - ? WHERE id=?", (need, dish_id))


def restore_stock(conn, items):
    """Return stock for the dishes in items (used on cancellation)."""
    per_dish = {}
    for it in items:
        d = it["dish_id"]
        per_dish[d] = per_dish.get(d, 0) + int(it.get("qty") or 1)
    for dish_id, qty in per_dish.items():
        conn.execute("UPDATE dishes SET stock = stock + ? WHERE id=?", (qty, dish_id))


def items_from_json(raw):
    return json.loads(raw)


def order_cancellable(order_row):
    """Customer-side cancel: only while 待付款 and within the 5-minute window."""
    if order_row["status"] != "待付款":
        return False
    created = order_row["created_at"]
    return (time.time() - created) <= ORDER_CANCELLABLE_WINDOW
