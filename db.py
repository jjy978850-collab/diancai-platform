# -*- coding: utf-8 -*-
"""Database layer: SQLite connection, schema init, seed data, order helpers.

All stock mutations happen inside a single connection + transaction so that
check-and-decrement is atomic.

Fifth-version additions:
- ``shop_settings``: key/value store for business hours toggle, low-stock
  threshold and future settings.
- ``categories``: dish category CRUD; ``dishes.category_id`` FK.
- ``migrate_v5_seed_data``: moves old finished-dish seeds into the recipes
  table and replaces them with ingredient seeds.
"""
import json
import os
import sqlite3
import time
import itertools

DB_PATH = os.environ.get(
    "DIANCAI_DB",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "diancai.db"),
)

ORDER_CANCELLABLE_WINDOW = 300  # seconds after creation a customer may cancel

STATUS_TRANSITIONS = {
    "待付款": {"已付款", "已取消"},
    "已付款": {"待确认", "已取消"},
    "待确认": {"制作中", "已取消"},
    "制作中": {"已出餐", "已完成"},
    "已出餐": {"已完成"},
    "已完成": set(),
    "已取消": set(),
}
STATUS_ADVANCE = {
    "待付款": "已付款",
    "已付款": "待确认",
    "待确认": "制作中",
    "制作中": "已出餐",
    "已出餐": "已完成",
}
ORDER_TERMINAL = ("已完成", "已取消")

# Default shop settings
_DEFAULT_SETTINGS = {
    "is_open": "1",
    "open_time": "00:00",
    "close_time": "23:59",
    "low_stock_threshold": "3",
}


def connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """Create tables, migrate existing DBs, seed sample data. Idempotent."""
    conn = connect()
    cur = conn.cursor()

    # ---- core tables ----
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

    # ---- recipe tables ----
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

    # ---- v5 tables ----
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS shop_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        """
    )

    # ---- column migrations ----
    def _cols(tbl):
        return [r[1] for r in cur.execute("PRAGMA table_info(%s)" % tbl)]

    dish_cols = _cols("dishes")
    if "image_path" not in dish_cols:
        cur.execute("ALTER TABLE dishes ADD COLUMN image_path TEXT")
    for _name in ("dishes", "recipes", "combos"):
        _c = _cols(_name)
        if "special_price" not in _c:
            cur.execute("ALTER TABLE %s ADD COLUMN special_price REAL" % _name)
        if "allergens" not in _c:
            cur.execute("ALTER TABLE %s ADD COLUMN allergens TEXT" % _name)
    if "category_id" not in _cols("dishes"):
        cur.execute("ALTER TABLE dishes ADD COLUMN category_id INTEGER")
    orders_cols = _cols("orders")
    if "coupon_code" not in orders_cols:
        cur.execute("ALTER TABLE orders ADD COLUMN coupon_code TEXT")
    if "discount" not in orders_cols:
        cur.execute("ALTER TABLE orders ADD COLUMN discount REAL NOT NULL DEFAULT 0")

    conn.commit()

    # ---- seed default settings ----
    for k, v in _DEFAULT_SETTINGS.items():
        conn.execute(
            "INSERT OR IGNORE INTO shop_settings(key, value) VALUES (?,?)", (k, v)
        )
    conn.commit()

    # ---- seed data (only on fresh DB) ----
    if conn.execute("SELECT COUNT(*) AS c FROM dishes").fetchone()["c"] == 0:
        seed(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM cookings").fetchone()["c"] == 0:
        _seed_cookings(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM condiments").fetchone()["c"] == 0:
        _seed_condiments(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM recipes").fetchone()["c"] == 0:
        seed_recipes(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM combos").fetchone()["c"] == 0:
        seed_combos(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM tables").fetchone()["c"] == 0:
        seed_tables(conn)
    if conn.execute("SELECT COUNT(*) AS c FROM coupons").fetchone()["c"] == 0:
        seed_coupons(conn)

    # ---- v5 migration: convert old finished-dish seeds to recipes ----
    migrate_v5_seed_data(conn)

    conn.close()


def migrate_v5_seed_data(conn):
    """Move old finished-dish seeds into recipes; replace with ingredient seeds.

    Only runs when it detects the original v1 seed names in the dishes table
    AND the ingredient seeds have not been added yet.  Safe to call repeatedly.
    """
    OLD_FINISHED = ["红烧排骨", "清炒西兰花", "酸菜鱼", "番茄蛋汤"]
    INGREDIENT_MARKER = "排骨"  # presence means v5 seeds are already in place

    # Check whether any old finished-dish seeds still exist in dishes
    old_present = []
    for name in OLD_FINISHED:
        row = conn.execute("SELECT id FROM dishes WHERE name=?", (name,)).fetchone()
        if row:
            old_present.append((name, row["id"]))

    if not old_present:
        return  # nothing to migrate

    ingredient_exists = conn.execute(
        "SELECT 1 FROM dishes WHERE name=?", (INGREDIENT_MARKER,)
    ).fetchone()

    with conn:
        if not ingredient_exists:
            # Add ingredient seeds
            now = int(time.time())
            ingredients = [
                ("排骨", 18.0, 15),
                ("西兰花", 8.0, 20),
                ("鱼块", 20.0, 12),
                ("番茄", 5.0, 25),
                ("鸡蛋", 3.0, 50),
                ("米饭", 3.0, 100),
                ("土豆", 6.0, 20),
                ("青椒", 5.0, 20),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO dishes(name, price, stock) VALUES (?,?,?)",
                ingredients,
            )

        # Look up cooking ids (may differ per DB)
        def _ck(name):
            r = conn.execute("SELECT id FROM cookings WHERE name=?", (name,)).fetchone()
            return r["id"] if r else None

        # Convert each old finished dish to a recipe if it isn't yet one
        now = int(time.time())
        for dish_name, dish_id in old_present:
            # Only convert if no recipe by this name exists
            existing = conn.execute(
                "SELECT 1 FROM recipes WHERE name=?", (dish_name,)
            ).fetchone()
            if not existing:
                # Map old dish → recipe with sensible ingredient references
                cooking_id = None
                items = []  # list of (ingredient_name, qty)
                if dish_name == "红烧排骨":
                    cooking_id = _ck("炒")
                    items = [("排骨", 1), ("青椒", 1)]
                elif dish_name == "清炒西兰花":
                    cooking_id = _ck("炒")
                    items = [("西兰花", 2)]
                elif dish_name == "酸菜鱼":
                    cooking_id = _ck("煮")
                    items = [("鱼块", 1), ("番茄", 1)]
                elif dish_name == "番茄蛋汤":
                    cooking_id = _ck("煮")
                    items = [("番茄", 1), ("鸡蛋", 2)]

                # Determine price from old dish row
                old_row = conn.execute(
                    "SELECT price FROM dishes WHERE id=?", (dish_id,)
                ).fetchone()
                price = old_row["price"] if old_row else 20.0

                cur = conn.execute(
                    """INSERT INTO recipes(name, price, image_path, cooking_id,
                       is_active, created_at) VALUES (?,?,NULL,?,1,?)""",
                    (dish_name, price, cooking_id, now),
                )
                rid = cur.lastrowid
                for ing_name, qty in items:
                    ing = conn.execute(
                        "SELECT id FROM dishes WHERE name=?", (ing_name,)
                    ).fetchone()
                    if ing:
                        conn.execute(
                            "INSERT INTO recipe_items(recipe_id, dish_id, qty) VALUES (?,?,?)",
                            (rid, ing["id"], qty),
                        )

            # Remove old finished dish from dishes if it isn't referenced
            # by recipe_items or combo_items (other than the one we just created)
            refs_recipe = conn.execute(
                "SELECT COUNT(*) AS c FROM recipe_items WHERE dish_id=?", (dish_id,)
            ).fetchone()["c"]
            refs_combo = conn.execute(
                "SELECT COUNT(*) AS c FROM combo_items WHERE dish_id=?", (dish_id,)
            ).fetchone()["c"]
            if refs_recipe == 0 and refs_combo == 0:
                conn.execute("DELETE FROM dishes WHERE id=?", (dish_id,))


def _seed_cookings(conn):
    conn.executemany(
        "INSERT INTO cookings(name, extra_price) VALUES (?,?)",
        [("炒", 0), ("蒸", 2.0), ("煮", 2.0), ("煎", 3.0)],
    )
    conn.commit()


def _seed_condiments(conn):
    conn.executemany(
        "INSERT INTO condiments(name, extra_price) VALUES (?,?)",
        [("辣椒", 1.0), ("蒜", 0.5), ("姜", 0.5), ("葱花", 0)],
    )
    conn.commit()


def seed_tables(conn):
    now = int(time.time())
    conn.executemany(
        "INSERT INTO tables(no, label, created_at) VALUES (?,?,?)",
        [(str(n), None, now) for n in range(1, 6)],
    )


def seed_coupons(conn):
    now = int(time.time())
    conn.execute(
        """INSERT INTO coupons(code, type, value, valid_until, is_enabled,
           used, created_at) VALUES (?,?,?,?,?,0,?)""",
        ("NEW10", "fixed", 10.0, now + 30 * 86400, 1, now),
    )


def seed(conn):
    """Seed ingredient dishes (v5 schema)."""
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO dishes(name, price, stock) VALUES (?,?,?)",
        [
            ("排骨", 18.0, 15),
            ("西兰花", 8.0, 20),
            ("鱼块", 20.0, 12),
            ("番茄", 5.0, 25),
            ("鸡蛋", 3.0, 50),
            ("米饭", 3.0, 100),
            ("土豆", 6.0, 20),
            ("青椒", 5.0, 20),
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
    conn.commit()


def seed_recipes(conn):
    """Seed finished-dish recipes using ingredient dish IDs."""
    now = int(time.time())
    cur = conn.cursor()

    def _dish(name):
        r = conn.execute("SELECT id FROM dishes WHERE name=?", (name,)).fetchone()
        return r["id"] if r else None

    def _ck(name):
        r = conn.execute("SELECT id FROM cookings WHERE name=?", (name,)).fetchone()
        return r["id"] if r else None

    # 红烧排骨
    cur.execute(
        "INSERT INTO recipes(name, price, image_path, cooking_id, is_active, created_at) VALUES (?,?,?,?,?,?)",
        ("红烧排骨", 38.0, None, _ck("炒"), 1, now),
    )
    r1 = cur.lastrowid
    for ing, qty in [("排骨", 1), ("青椒", 1)]:
        d = _dish(ing)
        if d:
            cur.execute("INSERT INTO recipe_items(recipe_id, dish_id, qty) VALUES (?,?,?)", (r1, d, qty))

    # 酸菜鱼
    cur.execute(
        "INSERT INTO recipes(name, price, image_path, cooking_id, is_active, created_at) VALUES (?,?,?,?,?,?)",
        ("酸菜鱼", 45.0, None, _ck("煮"), 1, now),
    )
    r2 = cur.lastrowid
    for ing, qty in [("鱼块", 1), ("番茄", 1)]:
        d = _dish(ing)
        if d:
            cur.execute("INSERT INTO recipe_items(recipe_id, dish_id, qty) VALUES (?,?,?)", (r2, d, qty))

    conn.commit()


def seed_combos(conn):
    """Seed combo meals using ingredient dish IDs."""
    now = int(time.time())
    cur = conn.cursor()

    def _dish(name):
        r = conn.execute("SELECT id FROM dishes WHERE name=?", (name,)).fetchone()
        return r["id"] if r else None

    def _ck(name):
        r = conn.execute("SELECT id FROM cookings WHERE name=?", (name,)).fetchone()
        return r["id"] if r else None

    cur.execute(
        "INSERT INTO combos(name, price, image_path, cooking_id, is_active, created_at) VALUES (?,?,?,?,?,?)",
        ("招牌双人套餐", 68.0, None, _ck("炒"), 1, now),
    )
    c1 = cur.lastrowid
    for ing, qty in [("排骨", 1), ("西兰花", 1), ("番茄", 1), ("米饭", 2)]:
        d = _dish(ing)
        if d:
            cur.execute("INSERT INTO combo_items(combo_id, dish_id, qty) VALUES (?,?,?)", (c1, d, qty))

    cur.execute(
        "INSERT INTO combos(name, price, image_path, cooking_id, is_active, created_at) VALUES (?,?,?,?,?,?)",
        ("豪华三口套餐", 128.0, None, _ck("蒸"), 1, now),
    )
    c2 = cur.lastrowid
    for ing, qty in [("排骨", 1), ("鱼块", 1), ("西兰花", 1), ("米饭", 3)]:
        d = _dish(ing)
        if d:
            cur.execute("INSERT INTO combo_items(combo_id, dish_id, qty) VALUES (?,?,?)", (c2, d, qty))

    conn.commit()


def make_order_no():
    return time.strftime("%y%m%d%H%M%S") + "%03d" % (next(_ORDER_SEQ) % 1000)


# ------------------------------------------------------------------ items ---

def normalize_item(it):
    mode = it.get("mode")
    if mode in (None, "free"):
        if it.get("dish_ids"):
            dish_ids = [int(d) for d in it["dish_ids"]]
        elif "dish_id" in it:
            dish_ids = [int(it["dish_id"])]
        else:
            raise ValueError("自由组合至少需要一个食材")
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
    return conn.execute(
        """SELECT ri.dish_id, ri.qty, di.name AS dish_name, di.image_path AS dish_image
           FROM recipe_items ri JOIN dishes di ON di.id = ri.dish_id
           WHERE ri.recipe_id=?""",
        (recipe_id,),
    ).fetchall()


def _combo_content(conn, combo_id):
    return conn.execute(
        """SELECT ci.dish_id, ci.qty, di.name AS dish_name, di.image_path AS dish_image
           FROM combo_items ci JOIN dishes di ON di.id = ci.dish_id
           WHERE ci.combo_id=?""",
        (combo_id,),
    ).fetchall()


def item_demand(conn, item):
    it = normalize_item(item)
    if it["mode"] == "recipe":
        rows = _recipe_content(conn, it["recipe_id"])
        if not rows:
            raise ValueError("菜谱不存在或尚未包含食材")
        return {r["dish_id"]: r["qty"] * it["qty"] for r in rows}
    if it["mode"] == "combo":
        rows = _combo_content(conn, it["combo_id"])
        if not rows:
            raise ValueError("套餐不存在或尚未包含食材")
        return {r["dish_id"]: r["qty"] * it["qty"] for r in rows}
    return {d: it["qty"] for d in it["dish_ids"]}


def item_price(conn, item):
    _, effective = item_price_pair(conn, item)
    return effective


def effective_base_price(row):
    regular = row["price"]
    special = row["special_price"]
    if special and special > 0:
        return regular, round(special, 2)
    return regular, regular


def item_price_pair(conn, item):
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
                raise ValueError("食材不存在")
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
            names.append(row["name"] if row else "食材#%d" % d)
        out["dish_names"] = names
        out["dishes"] = [{"name": n, "qty": it["qty"]} for n in names]
        out["dish_name"] = names[0] if len(names) == 1 else "、".join(names)
        out["title"] = out["dish_name"]
        out["cooking_name"] = _cooking_name(conn, it["cooking_id"])
    out["stock_map"] = item_demand(conn, it)
    regular, effective = item_price_pair(conn, it)
    out["unit_price"] = effective
    if regular != effective:
        out["unit_price_regular"] = regular
    out["allergens"] = _item_allergens(conn, it)
    return out


def _item_allergens(conn, it):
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
    seen = set()
    out = []
    for t in tags:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def check_and_decrement_stock(conn, items):
    demand = {}
    for it in items:
        for d, q in item_demand(conn, it).items():
            demand[d] = demand.get(d, 0) + q
    for dish_id, need in demand.items():
        row = conn.execute(
            "SELECT name, stock FROM dishes WHERE id=?", (dish_id,)
        ).fetchone()
        if row is None:
            raise ValueError("食材不存在")
        if row["stock"] < need:
            raise ValueError(
                "「%s」库存不足：现有 %d 份，需要 %d 份" % (row["name"], row["stock"], need)
            )
    for dish_id, need in demand.items():
        conn.execute("UPDATE dishes SET stock = stock - ? WHERE id=?", (need, dish_id))


def restore_stock(conn, items):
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
    if order_row["status"] != "待付款":
        return False
    created = order_row["created_at"]
    return (time.time() - created) <= ORDER_CANCELLABLE_WINDOW


# ------------------------------------------------------------------ v4 ---

def parse_allergens(raw):
    if not raw:
        return []
    try:
        out = json.loads(raw)
        return [str(x) for x in out] if isinstance(out, list) else []
    except (ValueError, TypeError):
        return []


def allergens_json(tags):
    if not tags:
        return None
    return json.dumps(tags, ensure_ascii=False)


class CouponError(Exception):
    pass


def validate_coupon(conn, code):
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
    row = validate_coupon(conn, code)
    if row["type"] == "fixed":
        discount = row["value"]
    elif row["type"] == "percent":
        discount = subtotal * row["value"] / 100.0
    else:
        raise CouponError("优惠券类型无效")
    return round(min(discount, subtotal), 2)


def claim_coupon(conn, code, order_no):
    conn.execute(
        "UPDATE coupons SET used = 1, used_by_order_no = ? WHERE code = ?",
        (order_no, code),
    )


def release_coupon(conn, code):
    if code:
        conn.execute(
            "UPDATE coupons SET used = 0, used_by_order_no = NULL WHERE code = ?",
            (code,),
        )


def table_order_summary(conn, table_no):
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


# ------------------------------------------------------------------ v5 ---

def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM shop_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute(
        "INSERT OR REPLACE INTO shop_settings(key, value) VALUES (?,?)", (key, str(value))
    )


def shop_open_status(conn):
    """Return dict with is_open, in_hours, open_time, close_time."""
    is_open = get_setting(conn, "is_open", "1") == "1"
    open_time = get_setting(conn, "open_time", "00:00")
    close_time = get_setting(conn, "close_time", "23:59")

    # Check if current time is within hours
    now_str = time.strftime("%H:%M", time.localtime())
    in_hours = open_time <= now_str <= close_time

    return {
        "is_open": is_open,
        "in_hours": in_hours,
        "open_time": open_time,
        "close_time": close_time,
        "accepting": is_open and in_hours,
    }


def low_stock_dishes(conn):
    threshold = int(get_setting(conn, "low_stock_threshold", "3"))
    rows = conn.execute(
        "SELECT id, name, stock FROM dishes WHERE stock < ? ORDER BY stock ASC",
        (threshold,),
    ).fetchall()
    return [dict(r) for r in rows], threshold


_ORDER_SEQ = itertools.count()
