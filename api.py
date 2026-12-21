# -*- coding: utf-8 -*-
"""HTTP API handlers. Every handler receives (params, body) and returns either
(status_code, json_dict) or (status_code, bytes, content_type) for raw downloads.

Fifth-version additions:
- shop_status / admin_shop_save (business hours toggle)
- category CRUD
- admin_report / admin_report_csv (daily report + CSV export)
- admin_low_stock (low stock warning)
- admin_backup_download / admin_backup_restore (DB backup)
- Receipt printing is pure-JS (no backend needed)
"""
import base64
import csv
import io
import json
import os
import re
import shutil
import time
import uuid

import db

ADMIN_PASSWORD = "admin123"

MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_SIGNATURES = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"RIFF", "webp"),
]
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
UPLOADS_DIR = os.path.join(STATIC_DIR, "uploads")


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _ok(data):
    return 200, data


def _err_handler(params, body, exc):
    return exc.status, {"error": exc.message}


def ensure_upload_dir():
    os.makedirs(UPLOADS_DIR, exist_ok=True)


# ---------------------------------------------------------------- catalog ---

def _recipes(conn):
    recipes = []
    for r in conn.execute("SELECT * FROM recipes ORDER BY id"):
        r = dict(r)
        r["items"] = [
            dict(x)
            for x in conn.execute(
                """SELECT ri.dish_id, di.name AS dish_name, ri.qty
                   FROM recipe_items ri
                   JOIN dishes di ON di.id = ri.dish_id
                   WHERE ri.recipe_id=? ORDER BY ri.id""",
                (r["id"],),
            )
        ]
        ck = conn.execute(
            "SELECT name FROM cookings WHERE id=?", (r["cooking_id"],)
        ).fetchone()
        r["cooking_name"] = ck["name"] if (r["cooking_id"] and ck) else ""
        max_qty = None
        for x in r["items"]:
            stock = conn.execute(
                "SELECT stock FROM dishes WHERE id=?", (x["dish_id"],)
            ).fetchone()
            avail = (stock["stock"] // x["qty"]) if stock else 0
            if max_qty is None or avail < max_qty:
                max_qty = avail
        r["max_qty"] = max_qty if max_qty is not None else 0
        r["allergens"] = db.parse_allergens(r["allergens"])
        r["special_price"] = r["special_price"] or 0
        r["has_special"] = r["special_price"] > 0
        recipes.append(r)
    return recipes


def _combos(conn):
    combos = []
    for c in conn.execute("SELECT * FROM combos ORDER BY id"):
        c = dict(c)
        c["items"] = [
            dict(x)
            for x in conn.execute(
                """SELECT ci.dish_id, di.name AS dish_name, ci.qty
                   FROM combo_items ci
                   JOIN dishes di ON di.id = ci.dish_id
                   WHERE ci.combo_id=? ORDER BY ci.id""",
                (c["id"],),
            )
        ]
        ck = conn.execute(
            "SELECT name FROM cookings WHERE id=?", (c["cooking_id"],)
        ).fetchone()
        c["cooking_name"] = ck["name"] if (c["cooking_id"] and ck) else ""
        max_qty = None
        for x in c["items"]:
            stock = conn.execute(
                "SELECT stock FROM dishes WHERE id=?", (x["dish_id"],)
            ).fetchone()
            avail = (stock["stock"] // x["qty"]) if stock else 0
            if max_qty is None or avail < max_qty:
                max_qty = avail
        c["max_qty"] = max_qty if max_qty is not None else 0
        c["allergens"] = db.parse_allergens(c["allergens"])
        c["special_price"] = c["special_price"] or 0
        c["has_special"] = c["special_price"] > 0
        combos.append(c)
    return combos


def catalog(params, body):
    conn = db.connect()
    try:
        data = {
            "dishes": _dishes(conn),
            "cookings": [dict(r) for r in conn.execute("SELECT * FROM cookings ORDER BY id")],
            "condiments": [dict(r) for r in conn.execute("SELECT * FROM condiments ORDER BY id")],
            "recipes": _recipes(conn),
            "combos": _combos(conn),
            "tables": [dict(r) for r in conn.execute("SELECT * FROM tables ORDER BY no")],
            "coupons": _usable_coupons(conn),
            "categories": [dict(r) for r in conn.execute("SELECT * FROM categories ORDER BY sort_order, id")],
        }
    finally:
        conn.close()
    return _ok(data)


def _dishes(conn):
    out = []
    for r in conn.execute("SELECT * FROM dishes ORDER BY id"):
        d = dict(r)
        d["allergens"] = db.parse_allergens(d["allergens"])
        d["special_price"] = d["special_price"] or 0
        d["has_special"] = d["special_price"] > 0
        out.append(d)
    return out


def _usable_coupons(conn):
    now = int(time.time())
    out = []
    for r in conn.execute(
        "SELECT code, type, value, valid_until, is_enabled, used FROM coupons"
    ).fetchall():
        if not r["is_enabled"] or r["used"]:
            continue
        if r["valid_until"] and now > r["valid_until"]:
            continue
        if r["type"] == "fixed":
            desc = "立减 %s 元" % ("%.2f" % r["value"]).rstrip("0").rstrip(".")
        else:
            desc = "全场 %.1f 折" % r["value"]
        out.append({"code": r["code"], "type": r["type"], "value": r["value"], "desc": desc})
    return out


# --------------------------------------------------------------- shop status ---

def shop_status(params, body):
    """Public endpoint: returns whether the shop is open and accepting orders."""
    conn = db.connect()
    try:
        status = db.shop_open_status(conn)
    finally:
        conn.close()
    if not status["accepting"]:
        if not status["is_open"]:
            msg = "本店当前暂停营业，欢迎稍后再来"
        else:
            msg = "本店营业时间为 %s ~ %s，欢迎届时光临" % (
                status["open_time"], status["close_time"]
            )
        status["closed_message"] = msg
    else:
        status["closed_message"] = ""
    return _ok(status)


def admin_shop_save(params, body):
    """Update shop settings: is_open, open_time, close_time, low_stock_threshold."""
    _require_admin(body)
    conn = db.connect()
    try:
        with conn:
            if "is_open" in body:
                db.set_setting(conn, "is_open", "1" if body["is_open"] else "0")
            if "open_time" in body:
                t = str(body["open_time"]).strip()
                if not re.match(r"^\d{2}:\d{2}$", t):
                    raise ApiError("时间格式必须是 HH:MM")
                db.set_setting(conn, "open_time", t)
            if "close_time" in body:
                t = str(body["close_time"]).strip()
                if not re.match(r"^\d{2}:\d{2}$", t):
                    raise ApiError("时间格式必须是 HH:MM")
                db.set_setting(conn, "close_time", t)
            if "low_stock_threshold" in body:
                try:
                    thr = int(body["low_stock_threshold"])
                    if thr < 0:
                        raise ValueError
                except (TypeError, ValueError):
                    raise ApiError("低库存阈值必须是非负整数")
                db.set_setting(conn, "low_stock_threshold", str(thr))
    finally:
        conn.close()
    return _ok({"saved": True})


def admin_shop_status(params, body):
    """Admin: get current shop settings."""
    _require_admin(body)
    conn = db.connect()
    try:
        status = db.shop_open_status(conn)
        status["low_stock_threshold"] = int(db.get_setting(conn, "low_stock_threshold", "3"))
    finally:
        conn.close()
    return _ok(status)


# ------------------------------------------------------------------ items ---

def _parse_items(items):
    if not isinstance(items, list) or not items:
        raise ApiError("购物篮不能为空")
    parsed = []
    for it in items:
        if not isinstance(it, dict):
            raise ApiError("商品项格式不正确")
        mode = it.get("mode")
        if mode not in (None, "free", "recipe", "combo"):
            raise ApiError("商品项格式不正确")
        if mode is None:
            mode = "free"
        try:
            qty = int(it.get("qty") or 1)
            if qty < 1:
                raise ValueError
            cond_ids = [int(c) for c in (it.get("condiment_ids") or [])]
        except (TypeError, ValueError):
            raise ApiError("商品项格式不正确")
        if mode == "recipe":
            try:
                recipe_id = int(it["recipe_id"])
            except (KeyError, TypeError, ValueError):
                raise ApiError("菜谱项格式不正确")
            parsed.append({"mode": "recipe", "recipe_id": recipe_id,
                           "condiment_ids": cond_ids, "qty": qty})
        elif mode == "combo":
            try:
                combo_id = int(it["combo_id"])
            except (KeyError, TypeError, ValueError):
                raise ApiError("套餐项格式不正确")
            parsed.append({"mode": "combo", "combo_id": combo_id,
                           "condiment_ids": cond_ids, "qty": qty})
        else:
            raw_ids = it.get("dish_ids")
            if raw_ids:
                try:
                    dish_ids = sorted({int(d) for d in raw_ids})
                except (TypeError, ValueError):
                    raise ApiError("商品项格式不正确")
            elif it.get("dish_id") is not None:
                try:
                    dish_ids = [int(it["dish_id"])]
                except (TypeError, ValueError):
                    raise ApiError("商品项格式不正确")
            else:
                raise ApiError("自由组合至少需要一个食材")
            cooking = it.get("cooking_id")
            parsed.append({"mode": "free", "dish_ids": dish_ids,
                           "cooking_id": int(cooking) if cooking else None,
                           "condiment_ids": cond_ids, "qty": qty})
    return parsed


def _validate_items(conn, items):
    described = []
    total = 0.0
    for it in items:
        try:
            d = db.describe_item(conn, it)
        except ValueError as exc:
            raise ApiError(str(exc))
        total += d["unit_price"] * d["qty"]
        described.append(d)
    return round(total, 2), described


def place_order(params, body):
    items = _parse_items(body.get("items"))
    name = str(body.get("customer_name") or "").strip()
    phone = str(body.get("customer_phone") or "").strip()
    if not name:
        raise ApiError("姓名必填")
    if not phone:
        raise ApiError("电话必填")
    coupon_code = str(body.get("coupon_code") or "").strip()

    conn = db.connect()
    try:
        with conn:
            total, described = _validate_items(conn, items)
            discount = 0.0
            if coupon_code:
                try:
                    discount = db.coupon_discount(conn, coupon_code, total)
                except db.CouponError as exc:
                    raise ApiError(str(exc))
                paid_total = round(total - discount, 2)
                if paid_total < 0:
                    paid_total = 0.0
            try:
                db.check_and_decrement_stock(conn, described)
            except ValueError as exc:
                raise ApiError(str(exc))
            order_no = db.make_order_no()
            now = int(time.time())
            if coupon_code:
                db.claim_coupon(conn, coupon_code, order_no)
            conn.execute(
                """INSERT INTO orders
                   (order_no, customer_name, customer_phone, table_no, note,
                    pickup_time, items_json, total, discount, coupon_code,
                    status, source, created_at, created_iso)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    order_no, name, phone,
                    str(body.get("table_no") or "").strip() or None,
                    str(body.get("note") or "").strip() or None,
                    str(body.get("pickup_time") or "").strip() or None,
                    json.dumps(described, ensure_ascii=False),
                    total, discount, coupon_code or None,
                    "待付款", "扫码", now,
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                ),
            )
    finally:
        conn.close()
    result = {"order_no": order_no, "total": total, "discount": discount}
    if coupon_code:
        result["paid"] = round(total - discount, 2)
    return _ok(result)


def _load_order_by_no(conn, order_no):
    row = conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
    if row is None:
        raise ApiError("订单不存在", 404)
    return row


def _enrich_items_for_display(conn, items):
    out = []
    for it in items:
        if "mode" in it:
            out.append(it)
        else:
            try:
                out.append(db.describe_item(conn, it))
            except ValueError:
                out.append(it)
    return out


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
        data["items"] = _enrich_items_for_display(conn, db.items_from_json(row["items_json"]))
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
        with conn:
            row = _load_order_by_no(conn, order_no)
            if row["customer_phone"] != phone:
                raise ApiError("订单号或电话不正确", 404)
            if not db.order_cancellable(row):
                raise ApiError("该订单已超过 5 分钟取消时限或状态不允许取消")
            db.restore_stock(conn, db.items_from_json(row["items_json"]))
            db.release_coupon(conn, row["coupon_code"])
            conn.execute("UPDATE orders SET status='已取消' WHERE id=?", (row["id"],))
    finally:
        conn.close()
    return _ok({"cancelled": True})


# ---------------------------------------------------------------- admin ----

def _require_admin(body):
    if body.get("password") != ADMIN_PASSWORD:
        raise ApiError("登录密码错误", 401)


def admin_login(params, body):
    if str(body.get("password") or "") != ADMIN_PASSWORD:
        raise ApiError("登录密码错误", 401)
    return _ok({"ok": True})


def admin_catalog(params, body):
    _require_admin(body)
    conn = db.connect()
    try:
        data = {
            "dishes": _dishes(conn),
            "cookings": [dict(r) for r in conn.execute("SELECT * FROM cookings ORDER BY id")],
            "condiments": [dict(r) for r in conn.execute("SELECT * FROM condiments ORDER BY id")],
            "recipes": _recipes(conn),
            "combos": _combos(conn),
            "tables": [dict(r) for r in conn.execute("SELECT * FROM tables ORDER BY no")],
            "coupons": [dict(r) for r in conn.execute("SELECT * FROM coupons ORDER BY id DESC")],
            "categories": [dict(r) for r in conn.execute("SELECT * FROM categories ORDER BY sort_order, id")],
        }
    finally:
        conn.close()
    return _ok(data)


def _save_table(table, body):
    if table not in ("dishes", "cookings", "condiments"):
        raise ApiError("未知表格: %s" % table)
    if table == "dishes":
        values = {
            "name": str(body.get("name") or "").strip(),
            "price": float(body["price"]),
            "stock": int(body["stock"]),
        }
        if "image_path" in body:
            values["image_path"] = body.get("image_path") or None
        if "special_price" in body:
            sp = body.get("special_price")
            values["special_price"] = float(sp) if sp else None
            if values["special_price"] is not None:
                values["special_price"] = max(0.0, values["special_price"])
        if "allergens" in body:
            raw_tags = body.get("allergens") or []
            if isinstance(raw_tags, str):
                raw_tags = [t.strip() for t in raw_tags.split(",")]
            values["allergens"] = db.allergens_json(
                [str(t) for t in raw_tags if str(t).strip()]
            )
        # v5: category_id
        if "category_id" in body:
            cid = body.get("category_id")
            values["category_id"] = int(cid) if cid else None
        missing = [k for k in ("name", "price", "stock") if k not in body]
        if missing:
            raise ApiError("缺少字段: %s" % ", ".join(missing))
    else:
        if "name" not in body or "extra_price" not in body:
            raise ApiError("缺少字段: name / extra_price")
        values = {
            "name": str(body["name"]).strip(),
            "extra_price": float(body["extra_price"]),
        }
    if not values["name"]:
        raise ApiError("名称不能为空")
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            if body.get("id") is not None:
                old_image = conn.execute(
                    "SELECT image_path FROM %s WHERE id=?" % table,
                    (int(body["id"]),)
                ).fetchone()
                if table == "dishes" and "image_path" in body:
                    new_img = values.get("image_path")
                    if old_image and old_image["image_path"] and new_img != old_image["image_path"]:
                        _remove_upload_file(old_image["image_path"])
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
    return _save_table(body.get("table"), body)


def admin_delete_item(params, body):
    table = body.get("table")
    if table not in ("dishes", "cookings", "condiments"):
        raise ApiError("未知表格: %s" % table)
    try:
        item_id = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError("缺少 id")
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = conn.execute("SELECT * FROM %s WHERE id=?" % table, (item_id,)).fetchone()
            if row is None:
                raise ApiError("记录不存在")
            if table == "dishes" and (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM recipe_items WHERE dish_id=?", (item_id,)
                ).fetchone()["c"]
                or conn.execute(
                    "SELECT COUNT(*) AS c FROM combo_items WHERE dish_id=?", (item_id,)
                ).fetchone()["c"]
            ):
                raise ApiError("该食材仍被菜谱/套餐引用，请先更新或删除相关菜谱或套餐")
            if table == "dishes":
                _remove_upload_file(row["image_path"])
            conn.execute("DELETE FROM %s WHERE id=?" % table, (item_id,))
    finally:
        conn.close()
    return _ok({"deleted": True})


# ---------------------------------------------------------------- recipes ---

def admin_save_recipe(params, body):
    name = str(body.get("name") or "").strip()
    if not name:
        raise ApiError("菜谱名称不能为空")
    try:
        price = float(body.get("price"))
    except (TypeError, ValueError):
        raise ApiError("菜谱定价必须是数字")
    cooking = body.get("cooking_id")
    cooking_id = int(cooking) if cooking else None
    is_active = 1 if body.get("is_active", True) else 0
    items = body.get("items") or []
    has_image_key = "image_path" in body
    image_path = body.get("image_path") or None
    special_price = body.get("special_price")
    special_price = float(special_price) if special_price else None
    if special_price is not None:
        special_price = max(0.0, special_price)
    raw_tags = body.get("allergens") or []
    if isinstance(raw_tags, str):
        raw_tags = [t.strip() for t in raw_tags.split(",")]
    allergens = db.allergens_json([str(t) for t in raw_tags if str(t).strip()])
    cleaned = []
    for it in items:
        try:
            cleaned.append({
                "dish_id": int(it["dish_id"]),
                "qty": max(1, int(it.get("qty") or 1)),
            })
        except (KeyError, TypeError, ValueError):
            raise ApiError("菜谱包含的食材格式不正确")
    image_path = body.get("image_path") or None

    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            for it in cleaned:
                if conn.execute("SELECT 1 FROM dishes WHERE id=?", (it["dish_id"],)).fetchone() is None:
                    raise ApiError("菜谱引用了不存在的食材 #%d" % it["dish_id"])
            if cooking_id and conn.execute("SELECT 1 FROM cookings WHERE id=?", (cooking_id,)).fetchone() is None:
                raise ApiError("菜谱引用的做法不存在")
            rid = body.get("id")
            if rid is not None:
                rid = int(rid)
                old = conn.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
                if old is None:
                    raise ApiError("菜谱不存在")
                if not has_image_key:
                    image_path = old["image_path"]
                elif image_path and image_path != old["image_path"]:
                    _remove_upload_file(old["image_path"])
                if "special_price" not in body:
                    special_price = old["special_price"]
                if "allergens" not in body:
                    allergens = old["allergens"]
                conn.execute(
                    """UPDATE recipes SET name=?, price=?, image_path=?, cooking_id=?,
                       is_active=?, special_price=?, allergens=? WHERE id=?""",
                    (name, price, image_path, cooking_id, is_active, special_price, allergens, rid),
                )
                conn.execute("DELETE FROM recipe_items WHERE recipe_id=?", (rid,))
            else:
                cur = conn.execute(
                    """INSERT INTO recipes(name, price, image_path, cooking_id,
                       is_active, special_price, allergens, created_at) VALUES (?,?,?,?,?,?,?,?)""",
                    (name, price, image_path, cooking_id, is_active, special_price, allergens, int(time.time())),
                )
                rid = cur.lastrowid
            if cleaned:
                conn.executemany(
                    "INSERT INTO recipe_items(recipe_id, dish_id, qty) VALUES (?,?,?)",
                    [(rid, it["dish_id"], it["qty"]) for it in cleaned],
                )
    finally:
        conn.close()
    return _ok({"saved": True, "id": rid})


def admin_delete_recipe(params, body):
    try:
        rid = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError("缺少 id")
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = conn.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
            if row is None:
                raise ApiError("菜谱不存在")
            _remove_upload_file(row["image_path"])
            conn.execute("DELETE FROM recipe_items WHERE recipe_id=?", (rid,))
            conn.execute("DELETE FROM recipes WHERE id=?", (rid,))
    finally:
        conn.close()
    return _ok({"deleted": True})


# ---------------------------------------------------------------- combos ---

def admin_save_combo(params, body):
    name = str(body.get("name") or "").strip()
    if not name:
        raise ApiError("套餐名称不能为空")
    try:
        price = float(body.get("price"))
    except (TypeError, ValueError):
        raise ApiError("套餐定价必须是数字")
    cooking = body.get("cooking_id")
    cooking_id = int(cooking) if cooking else None
    is_active = 1 if body.get("is_active", True) else 0
    items = body.get("items") or []
    has_image_key = "image_path" in body
    image_path = body.get("image_path") or None
    special_price = body.get("special_price")
    special_price = float(special_price) if special_price else None
    if special_price is not None:
        special_price = max(0.0, special_price)
    raw_tags = body.get("allergens") or []
    if isinstance(raw_tags, str):
        raw_tags = [t.strip() for t in raw_tags.split(",")]
    allergens = db.allergens_json([str(t) for t in raw_tags if str(t).strip()])
    cleaned = []
    for it in items:
        try:
            cleaned.append({
                "dish_id": int(it["dish_id"]),
                "qty": max(1, int(it.get("qty") or 1)),
            })
        except (KeyError, TypeError, ValueError):
            raise ApiError("套餐包含的食材格式不正确")

    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            for it in cleaned:
                if conn.execute("SELECT 1 FROM dishes WHERE id=?", (it["dish_id"],)).fetchone() is None:
                    raise ApiError("套餐引用了不存在的食材 #%d" % it["dish_id"])
            if cooking_id and conn.execute("SELECT 1 FROM cookings WHERE id=?", (cooking_id,)).fetchone() is None:
                raise ApiError("套餐引用的做法不存在")
            cid = body.get("id")
            if cid is not None:
                cid = int(cid)
                old = conn.execute("SELECT * FROM combos WHERE id=?", (cid,)).fetchone()
                if old is None:
                    raise ApiError("套餐不存在")
                if not has_image_key:
                    image_path = old["image_path"]
                elif image_path and image_path != old["image_path"]:
                    _remove_upload_file(old["image_path"])
                if "special_price" not in body:
                    special_price = old["special_price"]
                if "allergens" not in body:
                    allergens = old["allergens"]
                conn.execute(
                    """UPDATE combos SET name=?, price=?, image_path=?, cooking_id=?,
                       is_active=?, special_price=?, allergens=? WHERE id=?""",
                    (name, price, image_path, cooking_id, is_active, special_price, allergens, cid),
                )
                conn.execute("DELETE FROM combo_items WHERE combo_id=?", (cid,))
            else:
                cur = conn.execute(
                    """INSERT INTO combos(name, price, image_path, cooking_id,
                       is_active, special_price, allergens, created_at) VALUES (?,?,?,?,?,?,?,?)""",
                    (name, price, image_path, cooking_id, is_active, special_price, allergens, int(time.time())),
                )
                cid = cur.lastrowid
            if cleaned:
                conn.executemany(
                    "INSERT INTO combo_items(combo_id, dish_id, qty) VALUES (?,?,?)",
                    [(cid, it["dish_id"], it["qty"]) for it in cleaned],
                )
    finally:
        conn.close()
    return _ok({"saved": True, "id": cid})


def admin_delete_combo(params, body):
    try:
        cid = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError("缺少 id")
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = conn.execute("SELECT * FROM combos WHERE id=?", (cid,)).fetchone()
            if row is None:
                raise ApiError("套餐不存在")
            _remove_upload_file(row["image_path"])
            conn.execute("DELETE FROM combo_items WHERE combo_id=?", (cid,))
            conn.execute("DELETE FROM combos WHERE id=?", (cid,))
    finally:
        conn.close()
    return _ok({"deleted": True})


# --------------------------------------------------------------- uploads ----

def _sniff_image_ext(data):
    for sig, ext in IMAGE_SIGNATURES:
        if data.startswith(sig):
            if ext == "webp" and data[8:12] != b"WEBP":
                continue
            return ext
    return None


def _remove_upload_file(rel_path):
    if not rel_path:
        return
    full = os.path.normpath(os.path.join(STATIC_DIR, rel_path))
    if full.startswith(UPLOADS_DIR + os.sep) and os.path.isfile(full):
        try:
            os.remove(full)
        except OSError:
            pass


def admin_upload_image(params, body):
    table = body.get("table")
    if table not in ("dishes", "recipes", "combos"):
        raise ApiError("图片仅支持食材、菜谱或套餐")
    raw = str(body.get("data") or "")
    m = re.match(r"^data:[^,]*,(.*)$", raw, re.S)
    b64 = m.group(1) if m else raw
    if len(b64) * 3 // 4 > MAX_IMAGE_BYTES:
        raise ApiError("图片大小不能超过 5MB")
    try:
        data = base64.b64decode(b64, validate=True)
    except Exception:
        raise ApiError("图片数据无效")
    if len(data) > MAX_IMAGE_BYTES:
        raise ApiError("图片大小不能超过 5MB")
    ext = _sniff_image_ext(data)
    if ext is None:
        raise ApiError("仅支持 png / jpg / webp 图片格式")

    _require_admin(body)
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    target_id = body.get("id")
    label = str(target_id) if target_id is not None else "new"
    path = "uploads/%s_%s_%s.%s" % (table, label, uuid.uuid4().hex[:8], ext)
    with open(os.path.join(STATIC_DIR, path), "wb") as f:
        f.write(data)
    return _ok({"path": path})


# --------------------------------------------------------------- orders ----

def admin_orders(params, body):
    _require_admin(body)
    conn = db.connect()
    try:
        rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 200")
        ]
        for r in rows:
            r["items"] = _enrich_items_for_display(conn, db.items_from_json(r["items_json"]))
    finally:
        conn.close()
    return _ok({"orders": rows})


def admin_set_status(params, body):
    order_no = str(body.get("order_no") or "").strip()
    new_status = str(body.get("status") or "").strip()
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = _load_order_by_no(conn, order_no)
            allowed = db.STATUS_TRANSITIONS.get(row["status"], set())
            if new_status not in allowed:
                raise ApiError("状态不能从 %s 改为 %s" % (row["status"], new_status))
            if new_status == "已取消":
                db.restore_stock(conn, db.items_from_json(row["items_json"]))
                db.release_coupon(conn, row["coupon_code"])
            conn.execute("UPDATE orders SET status=? WHERE order_no=?", (new_status, order_no))
    finally:
        conn.close()
    return _ok({"status": new_status})


def admin_add_order(params, body):
    items = _parse_items(body.get("items"))
    coupon_code = str(body.get("coupon_code") or "").strip()
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            total, described = _validate_items(conn, items)
            discount = 0.0
            if coupon_code:
                try:
                    discount = db.coupon_discount(conn, coupon_code, total)
                except db.CouponError as exc:
                    raise ApiError(str(exc))
            try:
                db.check_and_decrement_stock(conn, described)
            except ValueError as exc:
                raise ApiError(str(exc))
            order_no = db.make_order_no()
            if coupon_code:
                db.claim_coupon(conn, coupon_code, order_no)
            now = int(time.time())
            status = str(body.get("status") or "").strip()
            if status not in ("待付款", "已付款"):
                status = "已付款"
            conn.execute(
                """INSERT INTO orders
                   (order_no, customer_name, customer_phone, table_no, note,
                    pickup_time, items_json, total, discount, coupon_code,
                    status, source, created_at, created_iso)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    order_no,
                    str(body.get("customer_name") or "线下顾客").strip() or "线下顾客",
                    str(body.get("customer_phone") or "").strip(),
                    str(body.get("table_no") or "").strip() or None,
                    str(body.get("note") or "").strip() or None,
                    None,
                    json.dumps(described, ensure_ascii=False),
                    total, discount, coupon_code or None,
                    status, "手动", now,
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                ),
            )
    finally:
        conn.close()
    result = {"order_no": order_no, "total": total, "discount": discount}
    if coupon_code:
        result["paid"] = round(total - discount, 2)
    return _ok(result)


import qrsvg


# ------------------------------------------------ tables ---

def _lan_base_url():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        ip = "127.0.0.1"
    return "http://%s:8080" % ip


def admin_table_save(params, body):
    no = str(body.get("no") or "").strip()
    if not no:
        raise ApiError("桌号不能为空")
    label = str(body.get("label") or "").strip() or None
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            tid = body.get("id")
            if tid is not None:
                tid = int(tid)
                row = conn.execute("SELECT * FROM tables WHERE id=?", (tid,)).fetchone()
                if row is None:
                    raise ApiError("桌号不存在")
                dup = conn.execute("SELECT 1 FROM tables WHERE no=? AND id<>?", (no, tid)).fetchone()
                if dup:
                    raise ApiError("已有其他桌使用桌号 %s" % no)
                conn.execute("UPDATE tables SET no=?, label=? WHERE id=?", (no, label, tid))
            else:
                dup = conn.execute("SELECT 1 FROM tables WHERE no=?", (no,)).fetchone()
                if dup:
                    raise ApiError("桌号 %s 已存在" % no)
                conn.execute(
                    "INSERT INTO tables(no, label, created_at) VALUES (?,?,?)",
                    (no, label, int(time.time())),
                )
    finally:
        conn.close()
    return _ok({"saved": True})


def admin_table_delete(params, body):
    try:
        tid = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError("缺少 id")
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = conn.execute("SELECT * FROM tables WHERE id=?", (tid,)).fetchone()
            if row is None:
                raise ApiError("桌号不存在")
            conn.execute("DELETE FROM tables WHERE id=?", (tid,))
    finally:
        conn.close()
    return _ok({"deleted": True})


def admin_tables(params, body):
    _require_admin(body)
    conn = db.connect()
    try:
        base = _lan_base_url()
        out = []
        for r in conn.execute("SELECT * FROM tables ORDER BY no"):
            url = "%s/?table=%s" % (base, r["no"])
            out.append({
                "id": r["id"], "no": r["no"], "label": r["label"],
                "url": url, "qr_svg": qrsvg.qr_svg(url),
            })
    finally:
        conn.close()
    return _ok({"tables": out})


def table_orders(params, body):
    _require_admin(body)
    table_no = str(params.get("table") or body.get("table") or "").strip()
    if not table_no:
        raise ApiError("请提供桌号")
    conn = db.connect()
    try:
        orders, total = db.table_order_summary(conn, table_no)
    finally:
        conn.close()
    return _ok({"table": table_no, "orders": orders, "total": total})


# ------------------------------------------------- coupons --

def admin_coupon_save(params, body):
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            cid = body.get("id")
            if cid is not None:
                cid = int(cid)
                row = conn.execute("SELECT * FROM coupons WHERE id=?", (cid,)).fetchone()
                if row is None:
                    raise ApiError("优惠券不存在")
                if row["used"]:
                    raise ApiError("该优惠券已被使用，不能修改")
                is_enabled = 1 if body.get("is_enabled", True) else 0
                value = body.get("value")
                valid_until = body.get("valid_until")
                conn.execute(
                    "UPDATE coupons SET is_enabled=?, value=?, valid_until=? WHERE id=?",
                    (
                        is_enabled,
                        float(value) if value is not None else row["value"],
                        valid_until if valid_until is not None else row["valid_until"],
                        cid,
                    ),
                )
                return _ok({"saved": True, "id": cid})
            code = str(body.get("code") or "").strip().upper()
            if len(code) < 2:
                raise ApiError("券码至少 2 个字符")
            ctype = body.get("type")
            if ctype not in ("fixed", "percent"):
                raise ApiError("优惠券类型必须是 fixed 或 percent")
            try:
                value = float(body["value"])
            except (TypeError, KeyError, ValueError):
                raise ApiError("优惠值必须是数字")
            if value <= 0:
                raise ApiError("优惠值必须大于 0")
            if ctype == "percent" and value >= 100:
                raise ApiError("折扣率必须小于 100")
            valid_until = body.get("valid_until")
            if valid_until is not None:
                valid_until = int(valid_until)
            dup = conn.execute("SELECT 1 FROM coupons WHERE code=?", (code,)).fetchone()
            if dup:
                raise ApiError("券码 %s 已存在" % code)
            cur = conn.execute(
                """INSERT INTO coupons(code, type, value, valid_until,
                   is_enabled, used, created_at) VALUES (?,?,?,?,?,0,?)""",
                (code, ctype, value, valid_until, 1 if body.get("is_enabled", True) else 0, int(time.time())),
            )
            return _ok({"saved": True, "id": cur.lastrowid})
    finally:
        conn.close()


def admin_coupon_delete(params, body):
    try:
        cid = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError("缺少 id")
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = conn.execute("SELECT * FROM coupons WHERE id=?", (cid,)).fetchone()
            if row is None:
                raise ApiError("优惠券不存在")
            if row["used"]:
                raise ApiError("该优惠券已被使用，不能删除")
            conn.execute("DELETE FROM coupons WHERE id=?", (cid,))
    finally:
        conn.close()
    return _ok({"deleted": True})


# ------------------------------------------- status advance --

def admin_advance_status(params, body):
    order_no = str(body.get("order_no") or "").strip()
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = _load_order_by_no(conn, order_no)
            current = row["status"]
            if current not in db.STATUS_ADVANCE:
                raise ApiError("订单已处于终态（%s），无法继续推进" % current)
            new_status = db.STATUS_ADVANCE[current]
            conn.execute("UPDATE orders SET status=? WHERE order_no=?", (new_status, order_no))
    finally:
        conn.close()
    return _ok({"status": new_status})


# ------------------------------------------------- v5: categories --

def admin_category_save(params, body):
    name = str(body.get("name") or "").strip()
    if not name:
        raise ApiError("分类名称不能为空")
    try:
        sort_order = int(body.get("sort_order") or 0)
    except (TypeError, ValueError):
        sort_order = 0
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            cid = body.get("id")
            if cid is not None:
                cid = int(cid)
                row = conn.execute("SELECT 1 FROM categories WHERE id=?", (cid,)).fetchone()
                if row is None:
                    raise ApiError("分类不存在")
                conn.execute(
                    "UPDATE categories SET name=?, sort_order=? WHERE id=?",
                    (name, sort_order, cid),
                )
            else:
                dup = conn.execute("SELECT 1 FROM categories WHERE name=?", (name,)).fetchone()
                if dup:
                    raise ApiError("分类名称「%s」已存在" % name)
                cur = conn.execute(
                    "INSERT INTO categories(name, sort_order) VALUES (?,?)",
                    (name, sort_order),
                )
                cid = cur.lastrowid
    finally:
        conn.close()
    return _ok({"saved": True, "id": cid})


def admin_category_delete(params, body):
    try:
        cid = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError("缺少 id")
    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            row = conn.execute("SELECT 1 FROM categories WHERE id=?", (cid,)).fetchone()
            if row is None:
                raise ApiError("分类不存在")
            # Unlink dishes from this category
            conn.execute("UPDATE dishes SET category_id=NULL WHERE category_id=?", (cid,))
            conn.execute("DELETE FROM categories WHERE id=?", (cid,))
    finally:
        conn.close()
    return _ok({"deleted": True})


# ------------------------------------------------- v5: low stock --

def admin_low_stock(params, body):
    _require_admin(body)
    conn = db.connect()
    try:
        dishes, threshold = db.low_stock_dishes(conn)
    finally:
        conn.close()
    return _ok({"low_stock": dishes, "threshold": threshold})


# ------------------------------------------------- v5: daily report --

def _day_range(date_str):
    """Return (start_ts, end_ts) Unix timestamps for a YYYY-MM-DD date string."""
    import calendar
    try:
        t = time.strptime(date_str, "%Y-%m-%d")
    except (ValueError, TypeError):
        t = time.localtime()
    start = time.mktime(time.struct_time((t.tm_year, t.tm_mon, t.tm_mday,
                                          0, 0, 0, 0, 0, -1)))
    end = start + 86400
    return int(start), int(end)


def admin_report(params, body):
    _require_admin(body)
    date_str = str(params.get("date") or body.get("date") or "").strip()
    if not date_str:
        date_str = time.strftime("%Y-%m-%d")
    start_ts, end_ts = _day_range(date_str)
    conn = db.connect()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM orders WHERE created_at >= ? AND created_at < ? ORDER BY id",
            (start_ts, end_ts),
        )]
        for r in rows:
            r["items"] = db.items_from_json(r["items_json"])

        total_count = len(rows)
        cancelled_count = sum(1 for r in rows if r["status"] == "已取消")

        # Revenue: orders that are paid (not cancelled, not 待付款)
        paid_statuses = {"已付款", "待确认", "制作中", "已出餐", "已完成"}
        completed_statuses = {"已完成"}
        paid_revenue = sum(
            (r["total"] - (r.get("discount") or 0))
            for r in rows if r["status"] in paid_statuses
        )
        completed_revenue = sum(
            (r["total"] - (r.get("discount") or 0))
            for r in rows if r["status"] in completed_statuses
        )

        # Top dishes by qty in paid orders
        dish_qty = {}
        for r in rows:
            if r["status"] not in paid_statuses:
                continue
            for it in r["items"]:
                mode = it.get("mode", "free")
                qty = it.get("qty", 1)
                if mode == "free":
                    title = it.get("title") or it.get("dish_name") or "未知食材"
                elif mode == "recipe":
                    title = it.get("recipe_name") or it.get("title") or "未知菜谱"
                else:
                    title = it.get("combo_name") or it.get("title") or "未知套餐"
                dish_qty[title] = dish_qty.get(title, 0) + qty

        top5 = sorted(dish_qty.items(), key=lambda x: x[1], reverse=True)[:5]

        result = {
            "date": date_str,
            "total_count": total_count,
            "cancelled_count": cancelled_count,
            "paid_revenue": round(paid_revenue, 2),
            "completed_revenue": round(completed_revenue, 2),
            "top_dishes": [{"name": n, "qty": q} for n, q in top5],
        }
    finally:
        conn.close()
    return _ok(result)


def admin_report_csv(params, body):
    """Return raw CSV bytes for download."""
    _require_admin(body)
    date_str = str(params.get("date") or body.get("date") or "").strip()
    if not date_str:
        date_str = time.strftime("%Y-%m-%d")
    start_ts, end_ts = _day_range(date_str)
    conn = db.connect()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM orders WHERE created_at >= ? AND created_at < ? ORDER BY id",
            (start_ts, end_ts),
        )]
        for r in rows:
            r["items"] = db.items_from_json(r["items_json"])
    finally:
        conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["订单号", "日期时间", "顾客姓名", "电话", "桌号",
                     "菜品明细", "总价", "优惠", "实付", "状态", "来源"])
    for r in rows:
        # Build item summary string
        parts = []
        for it in r["items"]:
            mode = it.get("mode", "free")
            qty = it.get("qty", 1)
            if mode == "recipe":
                title = it.get("recipe_name") or it.get("title") or "菜谱"
            elif mode == "combo":
                title = it.get("combo_name") or it.get("title") or "套餐"
            else:
                title = it.get("title") or it.get("dish_name") or "食材"
            parts.append("%s×%d" % (title, qty))
        items_str = "；".join(parts)
        discount = r.get("discount") or 0
        paid = round(r["total"] - discount, 2)
        writer.writerow([
            r["order_no"],
            r.get("created_iso", ""),
            r.get("customer_name", ""),
            r.get("customer_phone", ""),
            r.get("table_no") or "",
            items_str,
            "%.2f" % r["total"],
            "%.2f" % discount,
            "%.2f" % paid,
            r.get("status", ""),
            r.get("source", ""),
        ])

    # UTF-8 BOM so Excel opens without encoding issues
    csv_bytes = b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")
    return 200, csv_bytes, "text/csv; charset=utf-8"


# ------------------------------------------------- v5: backup --

def admin_backup_download(params, body):
    """Return the SQLite DB file as a binary download."""
    _require_admin(body)
    db_path = db.DB_PATH
    if not os.path.isfile(db_path):
        raise ApiError("数据库文件不存在", 404)
    with open(db_path, "rb") as f:
        data = f.read()
    return 200, data, "application/octet-stream"


def admin_backup_restore(params, body):
    """Receive base64-encoded DB, save a timestamped copy of the current DB,
    write the new one, and return {restored: true}."""
    _require_admin(body)
    raw = str(body.get("data") or "")
    m = re.match(r"^data:[^,]*,(.*)$", raw, re.S)
    b64 = m.group(1) if m else raw
    if not b64:
        raise ApiError("备份数据不能为空")
    try:
        new_db_bytes = base64.b64decode(b64, validate=True)
    except Exception:
        raise ApiError("备份文件数据无效")
    # Minimal SQLite magic check
    if not new_db_bytes.startswith(b"SQLite format 3"):
        raise ApiError("上传的文件不是有效的 SQLite 数据库")

    db_path = db.DB_PATH
    db_dir = os.path.dirname(db_path)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(db_dir, "diancai_backup_%s.db" % stamp)

    # Save current DB first
    if os.path.isfile(db_path):
        shutil.copy2(db_path, backup_path)

    # Write the new DB
    with open(db_path, "wb") as f:
        f.write(new_db_bytes)

    return _ok({"restored": True, "backup_saved_as": os.path.basename(backup_path)})
