# -*- coding: utf-8 -*-
"""HTTP API handlers. Every handler receives (params, body) and returns an
HTTP-style tuple (status_code, json_dict). Kept free of http.server details
so server.py stays a thin transport.

Second-version additions: reference-image upload for dishes and recipes,
recipe CRUD (fixed dish combination + fixed cooking style + fixed price),
dual-mode order lines (free combinations / recipe), and richer order detail.
"""
import base64
import json
import os
import re
import time
import uuid

import db

# Default admin password. Change this (or ask for a new one) — see README.
ADMIN_PASSWORD = "admin123"

# Image upload limits: png / jpg / webp only, up to 5 MB.
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_SIGNATURES = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"RIFF", "webp"),  # confirmed by the WEBP chunk at offset 8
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
    """Create static/uploads if missing. Called at server start."""
    os.makedirs(UPLOADS_DIR, exist_ok=True)


# ---------------------------------------------------------------- catalog ---

def _recipes(conn):
    """Return recipe rows, each with its dishes, cooking name and max qty.

    ``max_qty`` is how many copies of the recipe the current stock supports
    (the limiting dish) — used to grey out recipes on the frontend.
    """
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
        # Fourth version: allergen tags + special (promotion) price.
        r["allergens"] = db.parse_allergens(r["allergens"])
        r["special_price"] = r["special_price"] or 0
        r["has_special"] = r["special_price"] > 0
        recipes.append(r)
    return recipes


def _combos(conn):
    """Return combo rows, each with its dishes, cooking name and max qty."""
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
        # Fourth version: allergen tags + special (promotion) price.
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
            # Fourth version: table numbers and currently usable coupons.
            "tables": [dict(r) for r in conn.execute("SELECT * FROM tables ORDER BY no")],
            "coupons": _usable_coupons(conn),
        }
    finally:
        conn.close()
    return _ok(data)


def _dishes(conn):
    """Dish rows with v4 fields decoded (allergens list, special price flag)."""
    out = []
    for r in conn.execute("SELECT * FROM dishes ORDER BY id"):
        d = dict(r)
        d["allergens"] = db.parse_allergens(d["allergens"])
        d["special_price"] = d["special_price"] or 0
        d["has_special"] = d["special_price"] > 0
        out.append(d)
    return out


def _usable_coupons(conn):
    """Coupons the customer may use right now: enabled, unused, unexpired.

    Only the code and a human description are exposed (no internals).
    """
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
            # Legacy shape: {dish_id, cooking_id, condiment_ids, qty}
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
            parsed.append(
                {
                    "mode": "recipe",
                    "recipe_id": recipe_id,
                    "condiment_ids": cond_ids,
                    "qty": qty,
                }
            )
        elif mode == "combo":
            try:
                combo_id = int(it["combo_id"])
            except (KeyError, TypeError, ValueError):
                raise ApiError("套餐项格式不正确")
            parsed.append(
                {
                    "mode": "combo",
                    "combo_id": combo_id,
                    "condiment_ids": cond_ids,
                    "qty": qty,
                }
            )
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
                raise ApiError("自由组合至少需要一个菜品")
            cooking = it.get("cooking_id")
            parsed.append(
                {
                    "mode": "free",
                    "dish_ids": dish_ids,
                    "cooking_id": int(cooking) if cooking else None,
                    "condiment_ids": cond_ids,
                    "qty": qty,
                }
            )
    return parsed


def _validate_items(conn, items):
    """Return (total, described_items) or raise ApiError.

    Described items are enriched with names, stock snapshot and unit price so
    they can be persisted verbatim into items_json.
    """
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
    # Fourth version: optional coupon code.
    coupon_code = str(body.get("coupon_code") or "").strip()

    conn = db.connect()
    try:
        with conn:  # transaction
            total, described = _validate_items(conn, items)
            # Coupon (invalid / expired / already used -> 明确报错，不下单)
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
                    order_no,
                    name,
                    phone,
                    str(body.get("table_no") or "").strip() or None,
                    str(body.get("note") or "").strip() or None,
                    str(body.get("pickup_time") or "").strip() or None,
                    json.dumps(described, ensure_ascii=False),
                    total,
                    discount,
                    coupon_code or None,
                    "待付款",
                    "扫码",
                    now,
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
    """Add names / stock snapshot to legacy items (stored before v2).

    New items already carry mode, names and unit price; legacy items
    (single dish_id) are described in place so both render uniformly.
    """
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
        with conn:  # transaction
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
            # Fourth version: table numbers + full coupon list (incl. used/disabled).
            "tables": [dict(r) for r in conn.execute("SELECT * FROM tables ORDER BY no")],
            "coupons": [dict(r) for r in conn.execute("SELECT * FROM coupons ORDER BY id DESC")],
        }
    finally:
        conn.close()
    return _ok(data)


def _save_table(table, body):
    """Generic add/update for dishes / cookings / condiments."""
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
        # Fourth version: optional special price + allergen/caveat tags.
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
            old_image = None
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
    """Add/update dishes, cookings and condiments."""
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
                    "SELECT COUNT(*) AS c FROM recipe_items WHERE dish_id=?",
                    (item_id,),
                ).fetchone()["c"]
                or conn.execute(
                    "SELECT COUNT(*) AS c FROM combo_items WHERE dish_id=?",
                    (item_id,),
                ).fetchone()["c"]
            ):
                raise ApiError("该菜品仍被菜谱/套餐引用，请先更新或删除相关菜谱或套餐")
            if table == "dishes":
                _remove_upload_file(row["image_path"])
            conn.execute("DELETE FROM %s WHERE id=?" % table, (item_id,))
    finally:
        conn.close()
    return _ok({"deleted": True})


# ---------------------------------------------------------------- recipes ---

def admin_save_recipe(params, body):
    """Add or update a recipe.

    body: {name, price, cooking_id|null, is_active, image_path?, items:
          [{dish_id, qty}], id?}
    """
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
    # image_path omitted -> keep the current image; present (even "") -> set/clear.
    has_image_key = "image_path" in body
    image_path = body.get("image_path") or None
    # Fourth version: optional special price + allergen tags (both optional).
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
            cleaned.append(
                {
                    "dish_id": int(it["dish_id"]),
                    "qty": max(1, int(it.get("qty") or 1)),
                }
            )
        except (KeyError, TypeError, ValueError):
            raise ApiError("菜谱包含的菜品格式不正确")
    image_path = body.get("image_path") or None

    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            for it in cleaned:
                if (
                    conn.execute("SELECT 1 FROM dishes WHERE id=?", (it["dish_id"],))
                    .fetchone()
                    is None
                ):
                    raise ApiError("菜谱引用了不存在的菜品 #%d" % it["dish_id"])
            if cooking_id and (
                conn.execute("SELECT 1 FROM cookings WHERE id=?", (cooking_id,)).fetchone()
                is None
            ):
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
                # absent keys keep the previous values (toggle on/off paths).
                if "special_price" not in body:
                    special_price = old["special_price"]
                if "allergens" not in body:
                    allergens = old["allergens"]
                conn.execute(
                    """UPDATE recipes
                       SET name=?, price=?, image_path=?, cooking_id=?, is_active=?,
                          special_price=?, allergens=?
                       WHERE id=?""",
                    (
                        name, price, image_path, cooking_id, is_active,
                        special_price, allergens, rid,
                    ),
                )
                conn.execute("DELETE FROM recipe_items WHERE recipe_id=?", (rid,))
            else:
                cur = conn.execute(
                    """INSERT INTO recipes
                       (name, price, image_path, cooking_id, is_active,
                        special_price, allergens, created_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (
                        name, price, image_path, cooking_id, is_active,
                        special_price, allergens, int(time.time()),
                    ),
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
    """Add or update a combo (套餐).

    body: {name, price, cooking_id|null, is_active, image_path?, items:
          [{dish_id, qty}], id?}
    """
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
    # Fourth version: optional special price + allergen tags (both optional).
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
            cleaned.append(
                {
                    "dish_id": int(it["dish_id"]),
                    "qty": max(1, int(it.get("qty") or 1)),
                }
            )
        except (KeyError, TypeError, ValueError):
            raise ApiError("套餐包含的菜品格式不正确")

    conn = db.connect()
    try:
        with conn:
            _require_admin(body)
            for it in cleaned:
                if (
                    conn.execute("SELECT 1 FROM dishes WHERE id=?", (it["dish_id"],))
                    .fetchone()
                    is None
                ):
                    raise ApiError("套餐引用了不存在的菜品 #%d" % it["dish_id"])
            if cooking_id and (
                conn.execute("SELECT 1 FROM cookings WHERE id=?", (cooking_id,)).fetchone()
                is None
            ):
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
                # absent keys keep the previous values (toggle on/off paths).
                if "special_price" not in body:
                    special_price = old["special_price"]
                if "allergens" not in body:
                    allergens = old["allergens"]
                conn.execute(
                    """UPDATE combos
                       SET name=?, price=?, image_path=?, cooking_id=?, is_active=?,
                          special_price=?, allergens=?
                       WHERE id=?""",
                    (
                        name, price, image_path, cooking_id, is_active,
                        special_price, allergens, cid,
                    ),
                )
                conn.execute("DELETE FROM combo_items WHERE combo_id=?", (cid,))
            else:
                cur = conn.execute(
                    """INSERT INTO combos
                       (name, price, image_path, cooking_id, is_active,
                        special_price, allergens, created_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (
                        name, price, image_path, cooking_id, is_active,
                        special_price, allergens, int(time.time()),
                    ),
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
    """Return a file extension from magic bytes, or None if unsupported."""
    for sig, ext in IMAGE_SIGNATURES:
        if data.startswith(sig):
            if ext == "webp" and data[8:12] != b"WEBP":
                continue
            return ext
    return None


def _remove_upload_file(rel_path):
    """Best-effort removal of a stored upload (path relative to static/)."""
    if not rel_path:
        return
    full = os.path.normpath(os.path.join(STATIC_DIR, rel_path))
    if full.startswith(UPLOADS_DIR + os.sep) and os.path.isfile(full):
        try:
            os.remove(full)
        except OSError:
            pass


def admin_upload_image(params, body):
    """Store a reference image, return its static-relative path.

    body: {table: dishes|recipes|combos, data: base64 or data URL, filename: hint,
           id: optional record to attach to}
    The image is written to static/uploads/ immediately; attaching to a
    record happens on save.
    """
    table = body.get("table")
    if table not in ("dishes", "recipes", "combos"):
        raise ApiError("图片仅支持菜品、菜谱或套餐")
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
            conn.execute(
                "UPDATE orders SET status=? WHERE order_no=?", (new_status, order_no)
            )
    finally:
        conn.close()
    return _ok({"status": new_status})


def admin_add_order(params, body):
    """Manual offline order; marked paid (已付款) by default.

    Accepts the same item model as customer orders (free combinations and/or
    recipe lines), so an owner can book offline recipe orders too.
    """
    items = _parse_items(body.get("items"))
    # Fourth version: manual offline orders may carry a coupon too.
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
                status = "已付款"  # offline orders are paid unless told otherwise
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
                    total,
                    discount,
                    coupon_code or None,
                    status,
                    "手动",
                    now,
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




# ------------------------------------------------ fourth version: tables ---

def _lan_base_url():
    """Best-effort LAN base URL used for the fixed table QR codes."""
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
    """Add or update a table number.

    body: {no, label?, id?} - id present means update, absent means create.
    """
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
                dup = conn.execute(
                    "SELECT 1 FROM tables WHERE no=? AND id<>?", (no, tid)
                ).fetchone()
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
    """All table numbers, each with its fixed QR code (SVG, generated locally)."""
    _require_admin(body)
    conn = db.connect()
    try:
        base = _lan_base_url()
        out = []
        for r in conn.execute("SELECT * FROM tables ORDER BY no"):
            url = "%s/?table=%s" % (base, r["no"])
            out.append(
                {
                    "id": r["id"],
                    "no": r["no"],
                    "label": r["label"],
                    "url": url,
                    "qr_svg": qrsvg.qr_svg(url),
                }
            )
    finally:
        conn.close()
    return _ok({"tables": out})


def table_orders(params, body):
    """Open (unsettled) orders for one table, plus the per-table total.

    params: table=<no>. Admin-only: the per-table open-order rollup exposes
    other guests' name/phone, so the password is required.
    """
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


# ------------------------------------------------- fourth version: coupons --

def admin_coupon_save(params, body):
    """Create, or update (enable/disable / value / validity) a coupon.

    body: {code?, type: 'fixed'|'percent', value, valid_until?, is_enabled?,
          id?} - id present means update, absent means create by code.
    """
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
                    """UPDATE coupons SET is_enabled=?, value=?, valid_until=?
                       WHERE id=?""",
                    (
                        is_enabled,
                        float(value) if value is not None else row["value"],
                        valid_until if valid_until is not None else row["valid_until"],
                        cid,
                    ),
                )
                return _ok({"saved": True, "id": cid})
            # create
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
                (
                    code,
                    ctype,
                    value,
                    valid_until,
                    1 if body.get("is_enabled", True) else 0,
                    int(time.time()),
                ),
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


# ------------------------------------------- fourth version: status advance --

def admin_advance_status(params, body):
    """One-click advance: 待付款->已付款->待确认->制作中->已出餐->已完成."""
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
