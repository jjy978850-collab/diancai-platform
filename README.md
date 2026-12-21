# Scan-to-Order Platform (扫码点菜)

A minimal, self-hosted QR-code ordering system for a small restaurant. Customers
scan a code, open the webpage on their phone, choose ingredients (free mode),
preset recipes, or preset combos, place an order, and pay offline. The owner
manages everything from a single admin page.

Both pages share one warm food-app style: tomato-red accent, white rounded cards,
large price text, dish photos, and a fixed bottom cart bar on the customer page.
No external fonts, images, or JavaScript libraries are loaded (offline-safe, pure CSS).

Scope: under 30 items, under 10 orders/day, one owner, local deployment on a shop
computer. Built with the **Python standard library only** (`http.server` + `sqlite3`)
— no third-party packages, no build step.

## Features

### Customer page (`/`)

- **Three ordering modes** (top tabs: 自由组合 / 菜谱 / 套餐):
  - **Free mode (自由模式)**: select individual **ingredients** (排骨, 西兰花,
    鱼块, etc.), combine them, choose a cooking style and condiments → one order
    item. Unit price = Σ(ingredient prices) + cooking surcharge + condiment surcharges.
  - **Recipe mode (菜谱模式)**: owner-preset recipe with fixed ingredient
    combination and fixed cooking style. Customers only choose condiments.
    Unit price = recipe price + condiment surcharges.
  - **Combo mode (套餐模式)**: owner-preset combo bundles several ingredients at
    one price. Customers pick the combo and add condiments.
- **Dish categories (v5)**: category filter buttons at the top of the free-mode
  ingredient list; dishes are grouped by category when viewing all.
- **Business hours (v5)**: if the shop is closed (toggled off) or outside the
  configured daily hours, a red banner displays and ordering is disabled. Customers
  can still browse the menu.
- **Mixed basket**: freely mix all three item kinds with live total in the fixed
  bottom cart bar.
- Checkout requires name and phone; table number, pickup time and notes are optional.
  Placing an order decrements ingredient stock atomically.
- On success: order number + total shown, with payment code placeholders (replace
  `static/pay-wechat.png` / `static/pay-alipay.png` with real codes).
- **Order lookup & cancel**: look up by order number + phone. Customer may cancel a
  `待付款` order within 5 minutes; stock is restored.
- **Coupons**: owner-issued fixed-amount or percentage discount codes.
- **Table QR codes**: URL carries the table number; customer is shown which table
  they are ordering for.
- **Special prices (促销)**: optional promotion price shown with strikethrough on
  the regular price.
- **Allergen tags**: free-text allergy/caveat labels on ingredients, recipes and combos.

### Admin page (`/admin`)

Password login (default `admin123`).

- **食材管理 (Ingredient management)**: add/edit/delete ingredients with optional
  reference image (png/jpg/webp ≤5MB), special price, allergen tags, and category.
- **分类管理 (Category management, v5)**: add/edit/delete ingredient categories with
  sort order. Deleting a category unlinks its ingredients (they become "未分类").
- **做法 / 调料 (Cooking styles & condiments)**: add/edit/delete with extra price.
- **菜谱管理 (Recipe management)**: add/edit/delete finished-dish recipes built from
  ingredients; each has a fixed cooking style, price, optional image, special price,
  allergen tags, and active/inactive status.
- **套餐管理 (Combo management)**: owner-preset combos bundled at one price.
- **桌码 (Table QR codes)**: add/delete table numbers; each gets a local QR code
  linking to the customer page with the table number pre-filled.
- **优惠券 (Coupons)**: create fixed-amount or percentage discount codes with optional
  expiry. Disable/re-enable; delete unused ones.
- **订单列表 (Order list)**: auto-polls every 4 s; new-order beep + highlight.
  Kitchen workflow: 待付款 → 已付款 → 待确认 → 制作中 → 已出餐 → 已完成. Admin
  can cancel any non-terminal order (stock restored). Filter by table number.
  - **打印小票 (Receipt printing, v5)**: each order card has a "打印小票" button that
    opens a print-ready 80mm thermal-paper-compatible popup with shop name placeholder,
    table/order/datetime, itemised lines, subtotal, discount, and total payable.
- **手动加单 (Manual offline orders)**: add orders on behalf of customers (all three
  modes); can be marked as already paid.
- **营业设置 (Business hours, v5)**: toggle the shop open/closed; set daily open/close
  times (HH:MM); configure the low-stock threshold.
- **报表 (Daily report, v5)**: select any date to see total order count, cancelled
  count, paid revenue, completed revenue, and top-5 hot items. Download a UTF-8 BOM
  CSV (`orders_YYYYMMDD.csv`) with Chinese headers for Excel.
- **备份 (Backup & restore, v5)**:
  - Download the current `diancai.db` as a file.
  - Upload a backup file to restore: requires two-step confirmation; the current DB is
    automatically saved as `diancai_backup_YYYYMMDD_HHMMSS.db` before overwriting.
- **Low-stock warning (v5)**: a banner in the admin app header and on the orders tab
  lists ingredients below the configured threshold (default 3). Click an item to jump
  to ingredient management.

## Run

```
cd D:\projects\diancai
python server.py
```

The server listens on `0.0.0.0:8080` and prints the LAN address at startup.

- Customer: `http://127.0.0.1:8080/`
- Admin: `http://127.0.0.1:8080/admin`

On a phone on the same Wi-Fi, use the printed LAN IP instead, e.g.
`http://192.168.1.20:8080/`. Press `Ctrl+C` to stop.

SQLite data lives in `diancai.db`:

- **Fresh start**: tables created, ingredient seeds (排骨, 西兰花, 鱼块, 番茄, 鸡蛋,
  米饭, 土豆, 青椒), two sample recipes (红烧排骨, 酸菜鱼), two combos, sample tables
  1–5, and a starter coupon `NEW10` (¥10 off, valid 30 days).
- **Upgrade from v1–v4**: all migrations are idempotent. `init_db()` adds missing
  columns and tables. The v5 migration (`migrate_v5_seed_data`) detects the original
  v1 finished-dish names (红烧排骨, 清炒西兰花, 酸菜鱼, 番茄蛋汤) in the dishes table,
  creates recipe entries for them, adds ingredient seeds, and removes the finished-dish
  rows if they are no longer referenced by any recipe or combo items.

Back up `diancai.db` and `static/uploads/` regularly.

## Change the admin password

Edit `api.py` and change the `ADMIN_PASSWORD` constant:

```python
ADMIN_PASSWORD = "your-new-password"
```

## Replace the payment codes

`static/pay-wechat.png` and `static/pay-alipay.png` are placeholders. Replace each
file with your real WeChat / Alipay collection QR code (same filename).

## Deploy

1. Copy the `diancai` folder to the shop computer (Python 3.7+ required).
2. Run `python server.py`.
3. Point the QR code on each table at `http://<shop-LAN-IP>:8080/?table=<no>`.
4. Keep `diancai.db` and `static/uploads/` backed up.

The service binds to all interfaces; do not expose port 8080 to the public internet
without a reverse proxy and HTTPS.

## Module layout

- `server.py` — HTTP entry point, routing, payload limits, static file serving.
  Handlers may return `(status, dict)` for JSON or `(status, bytes, content_type)`
  for file downloads.
- `api.py` — All request handlers and business logic (validation, images, recipes,
  combos, orders, shop settings, categories, report, backup).
- `db.py` — SQLite schema, v1→v5 migrations, seed data and atomic stock helpers.
  v5 adds `shop_settings`, `categories`, and `migrate_v5_seed_data()`.
- `static/` — Customer page (`index.html` + `customer.js`) and admin page
  (`admin.html` + `admin.js`), shared CSS (`style.css`).
- `static/uploads/` — Uploaded reference images (created at runtime, git-ignored).
- `diancai.db` — Generated at runtime (git-ignored).
