# Scan-to-Order Platform (扫码点菜)

A minimal, self-hosted QR-code ordering system for a small restaurant. Customers
scan a code, open the webpage on their phone, order freely combined dishes,
preset recipes, or preset combos (套餐) with condiments, place an order, and
pay offline. The owner manages dishes, cooking styles, condiments, recipes,
combos, images, and orders from a single admin page.

Both pages share one warm food-app style: tomato-red accent color, white
rounded cards, large price text, large dish photos, and a fixed bottom cart
bar on the customer page. No external fonts, images, or JavaScript
libraries are loaded (offline-safe, pure CSS).

Scope: under 30 dishes, under 10 orders/day, one owner, local deployment on a
shop computer. Built with the **Python standard library only** (`http.server` +
`sqlite3`) — no third-party packages, no build step.

## Features

### Customer page (`/`)

- **Dish & recipe reference images**: displays uploaded photos for dishes and
  recipes and combos; items without an image show a clean placeholder.
- **Three ordering modes** (top tabs: 自由组合 / 菜谱 / 套餐):
  - **Free mode (自由模式)**: combine one or more single dishes into a single
    order item, choose one cooking style (optional) and any number of
    condiments (optional).
    - Unit price = `Σ(dish prices) + cooking surcharge + condiment surcharges`.
    - Stock: decrements stock for every dish in the combination.
  - **Recipe mode (菜谱模式)**: choose from owner-preset recipes with fixed
    dish combinations and a fixed cooking style (locked/read-only). Customers can
    only choose condiments (optional, multi-select).
    - Unit price = `recipe price + condiment surcharges`.
    - Stock: decrements stock for every dish included in the recipe (× quantity
      in the recipe × order item quantity).
  - **Combo mode (套餐模式, new in v3)**: owner-preset combos bundle
    several dishes (each with a quantity) into one combo price with a fixed
    cooking style. Customers pick a combo and may add condiments; the
    cooking style stays fixed.
    - Unit price = `combo price + condiment surcharges`.
    - Stock: decrements stock for every dish included in the combo (×
      quantity in the combo × order item quantity).
- **Mixed basket**: freely mix free-combo, recipe, and combo items in one
  basket with a live total in the fixed bottom cart bar (item count, total
  price, checkout button) and aggregate stock checking across all dishes in
  the basket.
- Checkout requires name and phone; table number, pickup time and notes are
  optional.
- Placing an order decrements stock atomically (only dishes carry stock).
  Insufficient stock is reported clearly.
- On success the order number and total are shown, with placeholder slots for
  the WeChat / Alipay payment codes. Customers scan and pay offline.
- **Order lookup & cancel**: look up an order by order number + phone. Each
  item clearly shows its mode (`自由组合` / `菜谱` / `套餐`), included
  dishes and quantities, cooking style, and condiments. Sold-out, low-stock,
  and selected items have distinct visual states. Within 5 minutes of
  placing a `待付款` order, the customer can cancel it and all dish stock is
  restored.

### Admin page (`/admin`)

- Password login (default `admin123`).
- Add / edit / delete dishes (with optional reference image upload), cooking
  styles, and condiments.
  - Image uploads accept `png`, `jpg`/`jpeg`, and `webp` up to **5 MB**. Files
    are validated by extension, size, and header signature, and saved under
    `static/uploads/` (excluded from git via `.gitignore`).
  - Dishes currently referenced by a recipe cannot be deleted until the recipe
    is updated or removed.
- **Recipe management (菜谱管理)**: add, edit, delete, and toggle on/off shelf
  for preset recipes (name, included dishes & quantities, fixed cooking style,
  fixed price, optional reference image, active status).
- **Combo management (套餐管理, new in v3)**: add, edit, delete, and toggle
  on/off shelf for preset combos (name, included dishes & quantities, combo
  price, optional fixed cooking style, optional reference image, active
  status).
- **Order list**: clearly displays each item's mode (`自由组合` / `菜谱` /
  `套餐`), included dishes and quantities, cooking style, condiments, unit
  price, and line total. Status workflow:
  `待付款 → 已付款 → 制作中 → 已完成 / 已取消`.
  Cancelling an order from the admin side restores stock.
- New-order notification: the admin page polls every 4 seconds, plays a short
  beep and highlights new orders.
- Manually add offline orders (supports free-combo, recipe, and combo
  modes, optionally marked as already paid offline).

## Run

```
cd D:\projects\diancai
python server.py
```

The server listens on `0.0.0.0:8080` and prints the LAN address at startup.
Open on the shop computer:

- Customer: `http://127.0.0.1:8080/`
- Admin: `http://127.0.0.1:8080/admin`

On a phone connected to the same Wi-Fi, use the printed LAN address instead,
e.g. `http://192.168.1.20:8080/`. Press `Ctrl+C` to stop the server.

SQLite data lives in `diancai.db`:

- **Fresh start (no existing DB)**: automatically creates tables and seeds
  sample data (5 dishes, 4 cooking styles, 4 condiments, 2 sample recipes and
  2 sample combos).
- **Upgrade from v1 (existing DB)**: automatically runs idempotent migrations
  (adds `dishes.image_path`, creates `recipes` and `recipe_items` tables) while
  preserving all existing dishes, options, and orders.
- **Upgrade from v1 / v2 (existing DB)**: the same idempotent `init_db()`
  also creates the new `combos` and `combo_items` tables and seeds the two
  sample combos on a database that has no combos yet. All existing dishes,
  recipes, and orders are preserved; legacy orders (first- or
  second-version item shapes) remain readable and cancellable with stock
  restore, because every order line stores a per-item `stock_map` snapshot.

Back up `diancai.db` and `static/uploads/` to preserve orders and uploaded
images.

## Change the admin password

Edit `api.py` and change the `ADMIN_PASSWORD` constant:

```python
ADMIN_PASSWORD = "your-new-password"
```

Restart the server. For a slightly stronger setup, change it to a longer random
string and keep it private; the password is only sent between the browser and
your own shop computer.

## Replace the payment codes

`static/pay-wechat.png` and `static/pay-alipay.png` are placeholders. Replace
each file with your real WeChat / Alipay collection QR code (same filename) and
the customer page will show it automatically. No code change needed.

## Deploy

1. Copy the whole `diancai` folder to the shop computer (Python 3.7+ required).
2. Run `python server.py`.
3. On the shop router, point the QR code at `http://<shop-LAN-IP>:8080/`.
4. Keep `diancai.db` and `static/uploads/` backed up; protect physical access to
   the shop computer.

Notes:

- The service binds to all interfaces so phones on the LAN can reach it. Do not
  expose port 8080 directly to the public internet without a reverse proxy and
  HTTPS. For remote access, use a VPN or an authenticated tunnel.
- No personal information or secrets are stored in source code. The admin
  password is the only configurable secret and is kept in `api.py`.

## Module layout

- `server.py` — HTTP entry point, routing, payload limits and static file serving.
- `api.py` — request handlers and business logic (validation, image uploads,
  recipes, combos, stock, orders).
- `db.py` — SQLite schema, automatic v1→v2 migration, seed data and atomic
  stock helpers.
- `db.py` additionally holds the `combos` / `combo_items` schema and the
  combo-mode item logic (pricing, stock demand, display) shared by all three
  ordering modes.
- `static/` — customer page, admin page, shared CSS and JS.
- `static/uploads/` — uploaded dish/recipe reference images (created at runtime,
  git-ignored).
- `diancai.db` — generated at runtime (git-ignored).
