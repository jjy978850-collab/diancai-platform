# -*- coding: utf-8 -*-
"""Database layer: SQLite connection, schema init, seed data, order helpers.

All stock mutations happen inside a single connection + transaction so that
check-and-decrement is atomic.

Second-version additions:
- Dishes and recipes carry an optional reference image path (``image_path``,
  relative to static/, e.g. "uploads/dish_1_ab12.png").
- Owner-preset recipes (``recipes`` + ``recipe_items``): a fixed dish
  combination, a fixed recipe-level cooking style and a fixed price.
- A unified order-line item model (``mode``: "free" or "recipe") with a
  stock-demand snapshot (``stock_map``) so cancellations restore stock even
  if the referenced dishes or recipes are later deleted.
"""
import json
import os
import sqlite3
import time
import itertools

# DB path is overridable via the DIANCAI_DB environment variable so the app
# can be exercised against an isolated test database.
DB_PATH = os.environ.get(
    "DIANCAI_DB",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "diancai.db"),
)

ORDER_CANCELLABLE_WINDOW = 300  # seconds after creation a customer may cancel

# Allowed status transitions for the admin panel.
# Fourth version status model: the payment flow plus a kitchen / serving
# workflow. 待确认 (kitchen acknowledged) and 已出餐 (served) refine the
# old 制作中 -> 已完成 jump; 已取消 stays reachable up to serving.
STATUS_TRANSITIONS = {
    "待付款": {"已付款", "已取消"},
    "已付款": {"待确认", "已取消"},
    "待确认": {"制作中", "已取消"},
    "制作中": {"已出餐", "已完成"},
    "已出餐": {"已完成"},
    "已完成": set(),
    "已取消": set(),
}
# One-click "advance" flow used by the kitchen panel button.
STATUS_ADVANCE = {
    "待付款": "已付款",
    "已付款": "待确认",
    "待确认": "制作中",
    "制作中": "已出餐",
    "已出餐": "已完成",
}
ORDER_TERMINAL = ("已完成", "已取消")


def connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """Create tables, migrate first-version DBs, and seed sample data.

    Idempotent. A brand-new database gets the full schema plus sample dishes,
    cookings, condiments and two recipes. An existing first-version database
    gains the new column and tables without losing its data.

    Fourth-version additions (applied on top of any previous schema):
    - ``tables``: the shop's table numbers; each table gets a fixed QR code
      (generated locally) whose URL carries the table number.
    - ``allergens``: free-text allergy/caveat tags on dishes, recipes and
      combos (comma-separated JSON list), shown on the customer page.
    - ``special_price``: optional promotion price (0/NULL = no promotion);
      orders price at the special price, stock rules are unchanged.
    - ``coupons``: owner-defined discount coupons (fixed 满减 or 折扣),
      with validity window and single-use semantics; order totals carry the
      applied discount.
    - Kitchen workflow: 待确认 → 制作中 → 已出餐 → 已完成 on top of the
      existing 待付款 → 已付款 flow.
    """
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
        CREATE TABLE IF NOT EXISTS combos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            image_path TEXT,
            cooking_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS combo_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            combo_id INTEGER NOT NULL,
            dish_id INTEGER NOT NULL,
            qty INTEGER NOT NULL DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS idx_combo_items ON combo_items(combo_id);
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
        -- Fourth version: per-table numbers and the coupon system.
        CREATE TABLE IF NOT EXISTS tables (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            no TEXT NOT NULL UNIQUE,
            label TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS coupons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            type TEXT NOT NULL CHECK (type IN ('fixed', 'percent')),
            value REAL NOT NULL,
            valid_until INTEGER,
            is_enabled INTEGER NOT NULL DEFAULT 1,
            used INTEGER NOT NULL DEFAULT 0,
            used_by_order_no TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_coupons_code ON coupons(code);
        CREATE INDEX IF NOT EXISTS idx_orders_table ON orders(table_no);
        """
    )

    # --- migration: first-version DBs lack the recipe tables ---
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS recipes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            image_path TEXT,
            cooking_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS recipe_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_id INTEGER NOT NULL,
            dish_id INTEGER NOT NULL,
            qty INTEGER NOT NULL DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS idx_recipe_items ON recipe_items(recipe_id);
        """
    )
    # --- column migrations: every table exists at this point ---
    def _table_cols(name):
        return [r[1] for r in cur.execute("PRAGMA table_info(%s)" % name)]

    dish_cols = _table_cols("dishes")
    if "image_path" not in dish_cols:  # first-version DB
        cur.execute("ALTER TABLE dishes ADD COLUMN image_path TEXT")
    for _name in ("dishes", "recipes", "combos"):  # fourth version
        _cols = _table_cols(_name)
        if "special_price" not in _cols:
            cur.execute("ALTER TABLE %s ADD COLUMN special_price REAL" % _name)
        if "allergens" not in _cols:
            cur.execute("ALTER TABLE %s ADD COLUMN allergens TEXT" % _name)
    orders_cols = _table_cols("orders")
    if "coupon_code" not in orders_cols:
        cur.execute("ALTER TABLE orders ADD COLUMN coupon_code TEXT")
    if "discount" not in orders_cols:
        cur.execute("ALTER TABLE orders ADD COLUMN discount REAL NOT NULL DEFAULT 0")

    if cur.execute("SELECT COUNT(*) AS c FROM dishes").fetchone()["c"] == 0:
        seed(conn)
    # Seed sample recipes only while the table is empty (new or migrated DB).
    if conn.execute("SELECT COUNT(*) AS c FROM recipes").fetchone()["c"] == 0:
        seed_recipes(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM combos").fetchone()["c"] == 0:
        seed_combos(conn)
    # Fourth-version sample data: a few table numbers and one starter coupon
    # so the owner can try the new features right away.
    if conn.execute("SELECT COUNT(*) AS c FROM tables").fetchone()["c"] == 0:
        seed_tables(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM coupons").fetchone()["c"] == 0:
        seed_coupons(conn)
    conn.commit()
    conn.close()


def seed_tables(conn):
    """Insert a few sample table numbers on a brand-new database."""
    now = int(time.time())
    conn.executemany(
        "INSERT INTO tables(no, label, created_at) VALUES (?,?,?)",
        [(str(n), None, now) for n in range(1, 6)],
    )


def seed_coupons(conn):
    """Insert a starter 满减 coupon (one-time use) on a brand-new database."""
    now = int(time.time())
    conn.execute(
        """INSERT INTO coupons(code, type, value, valid_until, is_enabled,
           used, created_at) VALUES (?,?,?,?,?,0,?)""",
        ("NEW10", "fixed", 10.0, now + 30 * 86400, 1, now),
    )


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


def seed_recipes(conn):
    """Insert two sample recipes built from the seeded dishes."""
    now = int(time.time())
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO recipes(name, price, image_path, cooking_id, is_active, created_at)
           VALUES (?,?,?,?,?,?)""",
        ("家常套餐", 58.0, None, 2, 1, now),  # 蒸
    )
    r1 = cur.lastrowid
    cur.executemany(
        "INSERT INTO recipe_items(recipe_id, dish_id, qty) VALUES (?,?,?)",
        [(r1, 1, 1), (r1, 2, 1), (r1, 5, 2)],
    )
    cur.execute(
        """INSERT INTO recipes(name, price, image_path, cooking_id, is_active, created_at)
           VALUES (?,?,?,?,?,?)""",
        ("酸菜鱼双人餐", 88.0, None, 3, 1, now),  # 煮
    )
    r2 = cur.lastrowid
    cur.executemany(
        "INSERT INTO recipe_items(recipe_id, dish_id, qty) VALUES (?,?,?)",
        [(r2, 3, 1), (r2, 4, 1), (r2, 5, 2)],
    )
    conn.commit()


def seed_combos(conn):
    """Insert two sample combos built from the seeded dishes."""
    now = int(time.time())
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO combos(name, price, image_path, cooking_id, is_active, created_at)
           VALUES (?,?,?,?,?,?)""",
        ("招牌双人套餐", 68.0, None, 1, 1, now),  # 炒
    )
    c1 = cur.lastrowid
    cur.executemany(
        "INSERT INTO combo_items(combo_id, dish_id, qty) VALUES (?,?,?)",
        [(c1, 1, 1), (c1, 2, 1), (c1, 4, 1), (c1, 5, 2)],
    )
    cur.execute(
        """INSERT INTO combos(name, price, image_path, cooking_id, is_active, created_at)
           VALUES (?,?,?,?,?,?)""",
        ("豪华三口套餐", 128.0, None, 2, 1, now),  # 蒸
    )
    c2 = cur.lastrowid
    cur.executemany(
        "INSERT INTO combo_items(combo_id, dish_id, qty) VALUES (?,?,?)",
        [(c2, 1, 1), (c2, 3, 1), (c2, 2, 1), (c2, 5, 3)],
    )
    conn.commit()


def make_order_no():
    # Timestamp plus a per-process sequence so two orders in the same
    # centisecond never collide (the DB enforces UNIQUE order_no).
    return time.strftime("%y%m%d%H%M%S") + "%03d" % (next(_ORDER_SEQ) % 1000)


# ------------------------------------------------------------------ items ---

def normalize_item(it):
    """Coerce a stored or incoming order-line item into the canonical shape.

    Accepts new-style items (``mode`` present), legacy first-version items
    (single ``dish_id``) and returns:
      free:   {mode, dish_ids, cooking_id, condiment_ids, qty}
      recipe: {mode, recipe_id, condiment_ids, qty}
      combo:  {mode, combo_id, condiment_ids, qty}
    Raises ValueError on invalid input.
    """
    mode = it.get("mode")
    if mode in (None, "free"):
        if it.get("dish_ids"):
            dish_ids = [int(d) for d in it["dish_ids"]]
        elif "dish_id" in it:
            dish_ids = [int(it["dish_id"])]
        else:
            raise ValueError("自由组合至少需要一个菜品")
        cooking = it.get("cooking_id")
        return {
            "mode": "free",
            "dish_ids": dish_ids,
            "cooking_id": int(cooking) if cooking else None,
            "condiment_ids": [int(c) for c in (it.get("condiment_ids") or [])],
            "qty": int(it.get("qty") or 1),
        }
    if mode == "recipe":
        return {
            "mode": "recipe",
            "recipe_id": int(it["recipe_id"]),
            "condiment_ids": [int(c) for c in (it.get("condiment_ids") or [])],
            "qty": int(it.get("qty") or 1),
        }
    if mode == "combo":
        return {
            "mode": "combo",
            "combo_id": int(it["combo_id"]),
            "condiment_ids": [int(c) for c in (it.get("condiment_ids") or [])],
            "qty": int(it.get("qty") or 1),
        }
    raise ValueError("未知的订单项类型")


def _recipe_content(conn, recipe_id):
    """The dishes a recipe contains: rows of (dish_id, qty, dish name, image)."""
    return conn.execute(
        """SELECT ri.dish_id, ri.qty, di.name AS dish_name, di.image_path AS dish_image
           FROM recipe_items ri JOIN dishes di ON di.id = ri.dish_id
           WHERE ri.recipe_id=?""",
        (recipe_id,),
    ).fetchall()


def _combo_content(conn, combo_id):
    """The dishes a combo contains: rows of (dish_id, qty, dish name, image)."""
    return conn.execute(
        """SELECT ci.dish_id, ci.qty, di.name AS dish_name, di.image_path AS dish_image
           FROM combo_items ci JOIN dishes di ON di.id = ci.dish_id
           WHERE ci.combo_id=?""",
        (combo_id,),
    ).fetchall()


def item_demand(conn, item):
    """Return {dish_id: total_qty} stock demand for one line item (qty applied)."""
    it = normalize_item(item)
    if it["mode"] == "recipe":
        rows = _recipe_content(conn, it["recipe_id"])
        if not rows:
            raise ValueError("菜谱不存在或尚未包含菜品")
        return {r["dish_id"]: r["qty"] * it["qty"] for r in rows}
    if it["mode"] == "combo":
        rows = _combo_content(conn, it["combo_id"])
        if not rows:
            raise ValueError("套餐不存在或尚未包含菜品")
        return {r["dish_id"]: r["qty"] * it["qty"] for r in rows}
    return {d: it["qty"] for d in it["dish_ids"]}


def item_price(conn, item):
    """Unit price per line (before qty): base + cooking + condiments.

    Fourth version: when a dish/recipe/combo has a live special price
    (``special_price > 0``), the special price replaces the regular base.
    """
    regular, effective = item_price_pair(conn, item)
    return effective


def effective_base_price(row):
    """Return (regular, effective) base price for a dishes/recipes/combos row."""
    regular = row["price"]
    special = row["special_price"]
    if special and special > 0:
        return regular, round(special, 2)
    return regular, regular


def item_price_pair(conn, item):
    """Return (regular_unit, effective_unit) before qty, cooking and condiments.

    The pair lets order lines show 原价划掉 + 特价 while charging the
    effective price. Stock rules are unchanged.
    """
    it = normalize_item(item)
    if it["mode"] == "recipe":
        row = conn.execute("SELECT * FROM recipes WHERE id=?", (it["recipe_id"],)).fetchone()
        if row is None:
            raise ValueError("菜谱不存在")
        regular, effective = effective_base_price(row)
    elif it["mode"] == "combo":
        row = conn.execute("SELECT * FROM combos WHERE id=?", (it["combo_id"],)).fetchone()
        if row is None:
            raise ValueError("套餐不存在")
        regular, effective = effective_base_price(row)
    else:
        regular = 0.0
        effective = 0.0
        for d in it["dish_ids"]:
            dish = conn.execute("SELECT * FROM dishes WHERE id=?", (d,)).fetchone()
            if dish is None:
                raise ValueError("菜品不存在")
            r, e = effective_base_price(dish)
            regular += r
            effective += e
        if it["cooking_id"]:
            ck = conn.execute("SELECT * FROM cookings WHERE id=?", (it["cooking_id"],)).fetchone()
            if ck is None:
                raise ValueError("做法不存在")
            surcharge = ck["extra_price"]
            regular += surcharge
            effective += surcharge
    for cid in it["condiment_ids"]:
        c = conn.execute("SELECT * FROM condiments WHERE id=?", (cid,)).fetchone()
        if c is None:
            raise ValueError("调料不存在")
        regular += c["extra_price"]
        effective += c["extra_price"]
    return round(regular, 2), round(effective, 2)


def _condiments(conn, ids):
    out = []
    for cid in ids:
        row = conn.execute("SELECT * FROM condiments WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise ValueError("调料不存在")
        out.append({"id": cid, "name": row["name"]})
    return out


def _cooking_name(conn, cooking_id):
    if not cooking_id:
        return ""
    row = conn.execute("SELECT name FROM cookings WHERE id=?", (cooking_id,)).fetchone()
    return row["name"] if row else ""


def describe_item(conn, item):
    """Return a display-ready copy of an item, safe to persist in items_json.

    Embeds names, the recipe composition and a ``stock_map`` snapshot so that
    cancellation can restore stock even if dishes or recipes are deleted later.
    """
    it = normalize_item(item)
    out = dict(it)
    out["condiments"] = _condiments(conn, it["condiment_ids"])
    out["condiment_names"] = [c["name"] for c in out["condiments"]]
    if it["mode"] == "recipe":
        row = conn.execute("SELECT * FROM recipes WHERE id=?", (it["recipe_id"],)).fetchone()
        out["recipe_name"] = row["name"] if row else "已删除菜谱"
        out["title"] = out["recipe_name"]
        out["dishes"] = [
            {"name": r["dish_name"], "qty": r["qty"]}
            for r in _recipe_content(conn, it["recipe_id"])
        ]
        out["cooking_name"] = (
            _cooking_name(conn, row["cooking_id"]) if row else ""
        )
    elif it["mode"] == "combo":
        row = conn.execute("SELECT * FROM combos WHERE id=?", (it["combo_id"],)).fetchone()
        out["combo_name"] = row["name"] if row else "已删除套餐"
        out["title"] = out["combo_name"]
        out["dishes"] = [
            {"name": r["dish_name"], "qty": r["qty"]}
            for r in _combo_content(conn, it["combo_id"])
        ]
        out["cooking_name"] = (
            _cooking_name(conn, row["cooking_id"]) if row else ""
        )
    else:
        names = []
        for d in it["dish_ids"]:
            row = conn.execute("SELECT name FROM dishes WHERE id=?", (d,)).fetchone()
            names.append(row["name"] if row else "菜品#%d" % d)
        out["dish_names"] = names
        out["dishes"] = [{"name": n, "qty": it["qty"]} for n in names]
        out["dish_name"] = names[0] if len(names) == 1 else "、".join(names)
        out["title"] = out["dish_name"]
        out["cooking_name"] = _cooking_name(conn, it["cooking_id"])
    out["stock_map"] = item_demand(conn, it)
    regular, effective = item_price_pair(conn, it)
    out["unit_price"] = effective
    # 特价展示：原价（regular）供前端划线，实际计费用 effective。
    if regular != effective:
        out["unit_price_regular"] = regular
    out["allergens"] = _item_allergens(conn, it)
    return out


def _item_allergens(conn, it):
    """Allergen/caveat tags for a line item, merging dish and parent tags."""
    tags = []
    if it["mode"] == "recipe":
        row = conn.execute(
            "SELECT allergens FROM recipes WHERE id=?", (it["recipe_id"],)
        ).fetchone()
        if row:
            tags.extend(parse_allergens(row["allergens"]))
        rows = _recipe_content(conn, it["recipe_id"])
        for r in rows:
            d = conn.execute("SELECT allergens FROM dishes WHERE id=?", (r["dish_id"],)).fetchone()
            if d:
                tags.extend(parse_allergens(d["allergens"]))
    elif it["mode"] == "combo":
        row = conn.execute(
            "SELECT allergens FROM combos WHERE id=?", (it["combo_id"],)
        ).fetchone()
        if row:
            tags.extend(parse_allergens(row["allergens"]))
        rows = _combo_content(conn, it["combo_id"])
        for r in rows:
            d = conn.execute("SELECT allergens FROM dishes WHERE id=?", (r["dish_id"],)).fetchone()
            if d:
                tags.extend(parse_allergens(d["allergens"]))
    else:
        for d in it["dish_ids"]:
            row = conn.execute("SELECT allergens FROM dishes WHERE id=?", (d,)).fetchone()
            if row:
                tags.extend(parse_allergens(row["allergens"]))
    # de-duplicate, keep order
    seen = set()
    out = []
    for t in tags:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def check_and_decrement_stock(conn, items):
    """Atomically verify stock for every dish and decrement it.

    ``items`` are order-line items (new or legacy). Caller must be inside the
    same transaction. Raises ValueError when stock is insufficient.
    """
    demand = {}
    for it in items:
        for d, q in item_demand(conn, it).items():
            demand[d] = demand.get(d, 0) + q
    for dish_id, need in demand.items():
        row = conn.execute(
            "SELECT name, stock FROM dishes WHERE id=?", (dish_id,)
        ).fetchone()
        if row is None:
            raise ValueError("菜品不存在")
        if row["stock"] < need:
            raise ValueError(
                "「%s」库存不足：现有 %d 份，需要 %d 份" % (row["name"], row["stock"], need)
            )
    for dish_id, need in demand.items():
        conn.execute("UPDATE dishes SET stock = stock - ? WHERE id=?", (need, dish_id))


def restore_stock(conn, items):
    """Return stock for the dishes referenced by items (used on cancellation).

    Prefers the per-item ``stock_map`` snapshot (new items) and falls back to
    live lookup for legacy items, so it keeps working even if a recipe or dish
    is deleted after the order was placed.
    """
    demand = {}
    for it in items:
        snap = it.get("stock_map")
        if isinstance(snap, dict):
            src = {int(k): int(v) for k, v in snap.items()}
        else:
            src = item_demand(conn, it)
        for d, q in src.items():
            demand[d] = demand.get(d, 0) + q
    for dish_id, qty in demand.items():
        conn.execute("UPDATE dishes SET stock = stock + ? WHERE id=?", (qty, dish_id))


def items_from_json(raw):
    return json.loads(raw)


def order_cancellable(order_row):
    """Customer-side cancel: only while 待付款 and within the 5-minute window."""
    if order_row["status"] != "待付款":
        return False
    created = order_row["created_at"]
    return (time.time() - created) <= ORDER_CANCELLABLE_WINDOW


# ------------------------------------------------------------------ v4 ---

def parse_allergens(raw):
    """Decode the JSON list stored in an ``allergens`` column (None -> [])."""
    if not raw:
        return []
    try:
        out = json.loads(raw)
        return [str(x) for x in out] if isinstance(out, list) else []
    except (ValueError, TypeError):
        return []


def allergens_json(tags):
    """Encode a list of tags for the ``allergens`` column (empty -> None)."""
    if not tags:
        return None
    return json.dumps(tags, ensure_ascii=False)


class CouponError(Exception):
    """Raised when a coupon cannot be applied; message is customer-facing."""


def validate_coupon(conn, code):
    """Look up a coupon by code and check it is usable *right now*.

    Returns the row. Raises CouponError when the code is unknown, disabled,
    expired, or already spent, so callers fail the order with a clear message.
    """
    row = conn.execute("SELECT * FROM coupons WHERE code=?", (code,)).fetchone()
    if row is None:
        raise CouponError("优惠券不存在")
    if not row["is_enabled"]:
        raise CouponError("优惠券已停用")
    if row["used"]:
        raise CouponError("优惠券已使用过")
    if row["valid_until"] and int(time.time()) > row["valid_until"]:
        raise CouponError("优惠券已过期")
    return row


def coupon_discount(conn, code, subtotal):
    """Return the discount amount for a subtotal.

    fixed:   value is an absolute 满减 amount.
    percent: value is a discount percentage (e.g. 8.5 for 85 折).
    The discount is clamped so it can never exceed the subtotal.
    """
    row = validate_coupon(conn, code)
    if row["type"] == "fixed":
        discount = row["value"]
    elif row["type"] == "percent":
        discount = subtotal * row["value"] / 100.0
    else:
        raise CouponError("优惠券类型无效")
    return round(min(discount, subtotal), 2)


def claim_coupon(conn, code, order_no):
    """Mark the coupon as used by this order (inside the caller's txn)."""
    conn.execute(
        "UPDATE coupons SET used = 1, used_by_order_no = ? WHERE code = ?",
        (order_no, code),
    )


def release_coupon(conn, code):
    """Free a claimed coupon again (used when its order gets cancelled)."""
    if code:
        conn.execute(
            "UPDATE coupons SET used = 0, used_by_order_no = NULL WHERE code = ?",
            (code,),
        )


def table_order_summary(conn, table_no):
    """Unsettled orders for one table (everything except the terminal ones).

    Returns one row per open order with items, total, status; sorted by
    oldest first so the kitchen sees what is waiting longest.
    """
    rows = conn.execute(
        """SELECT * FROM orders
           WHERE table_no = ? AND status NOT IN ('已完成', '已取消')
           ORDER BY id""",
        (table_no,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["items"] = items_from_json(r["items_json"])
        out.append(d)
    total = 0.0
    for o in out:
        total += o["total"] - o.get("discount", 0)
    return out, round(total, 2)
_ORDER_SEQ = itertools.count()
