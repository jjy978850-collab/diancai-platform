# Scan-to-Order Platform (扫码点菜)

A minimal, self-hosted QR-code ordering system for a small restaurant. Customers
scan a code, open the webpage on their phone, build a dish with cooking styles
and condiments, place an order, and pay offline. The owner manages everything
from a single admin page.

First version scope: under 30 dishes, under 10 orders/day, one owner, local
deployment on a shop computer. Built with the **Python standard library only**
(`http.server` + `sqlite3`) — no third-party packages, no build step.

## Features

Customer page (`/`)

- Browse the menu with name, price and stock; sold-out dishes cannot be selected.
- For each dish, freely combine one cooking style and any number of condiments,
  each with its own surcharge (may be ¥0).
- Add multiple combinations to a basket; edit quantities or remove items anytime.
- Live total: `Σ (dish price + cooking surcharge + condiment surcharges) × qty`.
- Checkout requires name and phone; table number, pickup time and notes are optional.
- Placing an order decrements stock atomically (only dishes carry stock). Insufficient
  stock is reported clearly.
- On success the order number and total are shown, with placeholder slots for the
  WeChat / Alipay payment codes. Customers scan and pay offline.
- Look up an order by order number + phone. Within 5 minutes of placing a
  `待付款` order, the customer can cancel it and stock is restored.

Admin page (`/admin`)

- Password login (default `admin123`).
- Add / edit / delete dishes, cooking styles and condiments.
- Order list with status workflow `待付款 → 已付款 → 制作中 → 已完成 / 已取消`.
  Cancelling an order from the admin side also restores stock.
- New-order notification: the admin page polls every 4 seconds, plays a short
  beep and highlights new orders.
- Manually add offline orders (choose a dish combination, optionally mark as
  already paid offline).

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

SQLite data lives in `diancai.db`, created automatically on first run together
with sample data (5 dishes, 4 cooking styles, 4 condiments). Back up this file
to preserve orders.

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
4. Keep `diancai.db` backed up; protect physical access to the shop computer.

Notes:

- The service binds to all interfaces so phones on the LAN can reach it. Do not
  expose port 8080 directly to the public internet without a reverse proxy and
  HTTPS. For remote access, use a VPN or an authenticated tunnel.
- No personal information or secrets are stored in source code. The admin
  password is the only configurable secret and is kept in `api.py`.

## Module layout

- `server.py` — HTTP entry point, routing and static file serving.
- `api.py` — request handlers and business logic (validation, stock, orders).
- `db.py` — SQLite schema, seed data and atomic stock helpers.
- `static/` — customer page, admin page, shared CSS and JS.
- `diancai.db` — generated at runtime (not committed).
