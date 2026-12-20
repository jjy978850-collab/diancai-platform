# -*- coding: utf-8 -*-
"""HTTP API handlers. Every handler receives (params, body) and returns an
HTTP-style tuple (status_code, json_dict). Kept free of http.server details
so server.py stays a thin transport.
"""
import json
import time

import db

# Default admin password. Change this (or ask for a new one) — see README.
ADMIN_PASSWORD = "admin123"


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _ok(data):
    return 200, data


def _err_handler(params, body, exc):
    return exc.status, {"error": exc.message}


def catalog(params, body):
    conn = db.connect()
    try:
        data = {
            "dishes": [dict(r) for r in conn.execute("SELECT * FROM dishes ORDER BY id")],
            "cookings": [dict(r) for r in conn.execute("SELECT * FROM cookings ORDER BY id")],
            "condiments": [dict(r) for r in conn.execute("SELECT * FROM condiments ORDER BY id")],
        }
    finally:
        conn.close()
    return _ok(data)


def _parse_items(items):
    if not isinstance(items, list) or not items:
        raise ApiError("购物篮不能为空")
    parsed = []
    for it in items:
        try:
            dish_id = int(it["dish_id"])
            qty = int(it.get("qty") or 1)
            cond_ids = [int(c) for c in (it.get("condiment_ids") or [])]
            cooking = it.get("cooking_id")
        except (KeyError, TypeError, ValueError):
            raise ApiError("商品项格式不正确")
        parsed.append(
            {
                "dish_id": dish_id,
                "cooking_id": int(cooking) if cooking else None,
                "condiment_ids": cond_ids,
                "qty": qty,
            }
        )
    return parsed


def _validate_items(conn, items):
    """Return (total, enriched_items) or raise ApiError."""
    total = 0.0
    for it in items:
        unit, dish = db.compute_unit_price(conn, it)
        total += unit * it["qty"]
        it["dish_name"] = dish["name"]
        it["unit_price"] = unit
    return round(total, 2)


def place_order(params, body):
    items = _parse_items(body.get("items"))
    name = str(body.get("customer_name") or "").strip()
    phone = str(body.get("customer_phone") or "").strip()
    if not name:
        raise ApiError("姓名必填")
    if not phone:
        raise ApiError("电话必填")

    conn = db.connect()
    try:
        with conn:  # transaction
            total = _validate_items(conn, items)
            db.check_and_decrement_stock(conn, items)
            order_no = db.make_order_no()
            now = int(time.time())
            conn.execute(
                """INSERT INTO orders
                   (order_no, customer_name, customer_phone, table_no, note,
                    pickup_time, items_json, total, status, source, created_at, created_iso)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    order_no,
                    name,
                    phone,
                    str(body.get("table_no") or "").strip() or None,
                    str(body.get("note") or "").strip() or None,
                    str(body.get("pickup_time") or "").strip() or None,
                    json.dumps(items, ensure_ascii=False),
                    total,
                    "待付款",
                    "扫码",
                    now,
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                ),
            )
    finally:
        conn.close()
    return _ok({"order_no": order_no, "total": total})


def _load_order_by_no(conn, order_no):
    row = conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
    if row is None:
        raise ApiError("订单不存在", 404)
    return row


def query_order(params, body):
    order_no = str(params.get("order_no") or "").strip()
    phone = str(params.get("phone") or "").strip()
    if not order_no or not phone:
        raise ApiError("请提供订单号和电话")
    conn = db.connect()
    try:
        row = _load_order_by_no(conn, order_no)
        if row["customer_phone"] != phone:
            raise ApiError("订单号或电话不正确", 404)
        data = dict(row)
        data["items"] = db.items_from_json(row["items_json"])
    finally:
        conn.close()
    return _ok(data)


def cancel_order(params, body):
    order_no = str(body.get("order_no") or "").strip()
    phone = str(body.get("phone") or "").strip()
    if not order_no or not phone:
        raise ApiError("请提供订单号和电话")
    conn = db.connect()
    try:
        with conn:  # transaction
            row = _load_order_by_no(conn, order_no)
            if row["customer_phone"] != phone:
                raise ApiError("订单号或电话不正确", 404)
            if not db.order_cancellable(row):
                raise ApiError("该订单已超过 5 分钟取消时限或状态不允许取消")
            db.restore_stock(conn, db.items_from_json(row["items_json"]))
            conn.execute("UPDATE orders SET status='已取消' WHERE id=?", (row["id"],))
    finally:
        conn.close()
    return _ok({"cancelled": True})


# ---------------------------------------------------------------- admin ----


def _require_admin(conn, body, allow_missing=False):
    pwd = body.get("password")
    if pwd != ADMIN_PASSWORD:
        raise ApiError("登录密码错误", 401)
    return conn


def admin_login(params, body):
    if str(body.get("password") or "") != ADMIN_PASSWORD:
        raise ApiError("登录密码错误", 401)
    return _ok({"ok": True})


def admin_catalog(params, body):
    conn = db.connect()
    try:
        _require_admin(conn, body)
        data = {
            "dishes": [dict(r) for r in conn.execute("SELECT * FROM dishes ORDER BY id")],
            "cookings": [dict(r) for r in conn.execute("SELECT * FROM cookings ORDER BY id")],
            "condiments": [dict(r) for r in conn.execute("SELECT * FROM condiments ORDER BY id")],
        }
    finally:
        conn.close()
    return _ok(data)


def _save_table(table, cols, body, is_admin=True):
    """Generic add/update for dishes / cookings / condiments."""
    if table not in ("dishes", "cookings", "condiments"):
        raise ApiError("unknown table")
    if table == "dishes":
        required = ["name", "price", "stock"]
    else:
        required = ["name", "extra_price"]
    values = {}
    for k in required:
        if k not in body:
            raise ApiError("缺少字段: %s" % k)
    if table == "dishes":
        values = {
            "name": str(body["name"]).strip(),
            "price": float(body["price"]),
            "stock": int(body["stock"]),
        }
    else:
        values = {
            "name": str(body["name"]).strip(),
            "extra_price": float(body["extra_price"]),
        }
    if not values["name"]:
        raise ApiError("名称不能为空")
    conn = db.connect()
    try:
        with conn:
            _require_admin(conn, body)
            if body.get("id") is not None:
                conn.execute(
                    "UPDATE %s SET %s WHERE id=?"
                    % (table, ", ".join("%s=?" % k for k in values)),
                    list(values.values()) + [int(body["id"])],
                )
            else:
                conn.execute(
                    "INSERT INTO %s(%s) VALUES(%s)"
                    % (table, ",".join(values), ",".join("?" * len(values))),
                    list(values.values()),
                )
    finally:
        conn.close()
    return _ok({"saved": True})


def admin_save_item(params, body):
    """Public handler for adding/updating dishes, cookings and condiments."""
    return _save_table(body.get("table"), None, body)


def admin_delete_item(params, body):
    table = body.get("table")
    item_id = int(body.get("id"))
    if table not in ("dishes", "cookings", "condiments"):
        raise ApiError("unknown table")
    conn = db.connect()
    try:
        with conn:
            _require_admin(conn, body)
            if table == "dishes" and int(
                conn.execute("SELECT COUNT(*) AS c FROM dishes WHERE id=?", (item_id,)).fetchone()["c"]
            ) == 0:
                raise ApiError("菜品不存在")
            conn.execute("DELETE FROM %s WHERE id=?" % table, (item_id,))
    finally:
        conn.close()
    return _ok({"deleted": True})


def admin_orders(params, body):
    conn = db.connect()
    try:
        _require_admin(conn, body)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM orders ORDER BY id DESC LIMIT 200")]
        for r in rows:
            r["items"] = db.items_from_json(r["items_json"])
    finally:
        conn.close()
    return _ok({"orders": rows})


def admin_set_status(params, body):
    order_no = str(body.get("order_no") or "").strip()
    new_status = str(body.get("status") or "").strip()
    conn = db.connect()
    try:
        with conn:
            _require_admin(conn, body)
            row = _load_order_by_no(conn, order_no)
            allowed = db.STATUS_TRANSITIONS.get(row["status"], set())
            if new_status not in allowed:
                raise ApiError("状态不能从 %s 改为 %s" % (row["status"], new_status))
            if new_status == "已取消":
                db.restore_stock(conn, db.items_from_json(row["items_json"]))
            conn.execute(
                "UPDATE orders SET status=? WHERE order_no=?", (new_status, order_no)
            )
    finally:
        conn.close()
    return _ok({"status": new_status})


def admin_add_order(params, body):
    """Manual offline order; marked paid (已付款) by default."""
    items = _parse_items(body.get("items"))
    conn = db.connect()
    try:
        with conn:
            _require_admin(conn, body)
            total = _validate_items(conn, items)
            db.check_and_decrement_stock(conn, items)
            order_no = db.make_order_no()
            now = int(time.time())
            status = str(body.get("status") or "").strip()
            if status not in ("待付款", "已付款"):
                status = "已付款"  # offline orders are paid unless told otherwise
            conn.execute(
                """INSERT INTO orders
                   (order_no, customer_name, customer_phone, table_no, note,
                    pickup_time, items_json, total, status, source, created_at, created_iso)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    order_no,
                    str(body.get("customer_name") or "线下顾客").strip() or "线下顾客",
                    str(body.get("customer_phone") or "").strip(),
                    str(body.get("table_no") or "").strip() or None,
                    str(body.get("note") or "").strip() or None,
                    None,
                    json.dumps(items, ensure_ascii=False),
                    total,
                    status,
                    "手动",
                    now,
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                ),
            )
    finally:
        conn.close()
    return _ok({"order_no": order_no, "total": total})
