# -*- coding: utf-8 -*-
"""Entry point for the scan-to-order platform.

Thin HTTP transport: routes requests to api.py handlers and serves the static
frontend.  Uses only the Python standard library.  Run with: python server.py

Handlers may return:
  (status_code, dict)                     → JSON response
  (status_code, bytes, content_type_str)  → raw bytes response (CSV / file)
"""
import json
import mimetypes
import os
import socket
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import api
import db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
HOST = "0.0.0.0"
PORT = 8080
MAX_BODY_BYTES = 12 * 1024 * 1024  # accommodates 5MB image as base64 JSON

mimetypes.add_type("image/webp", ".webp")

ROUTES = {
    # ---- public ----
    ("GET", "/api/catalog"): api.catalog,
    ("GET", "/api/shop-status"): api.shop_status,
    ("POST", "/api/order"): api.place_order,
    ("GET", "/api/order"): api.query_order,
    ("POST", "/api/order/cancel"): api.cancel_order,
    # ---- admin auth ----
    ("POST", "/api/admin/login"): api.admin_login,
    # ---- admin catalog ----
    ("GET", "/api/admin/catalog"): api.admin_catalog,
    ("POST", "/api/admin/upload"): api.admin_upload_image,
    ("POST", "/api/admin/save"): api.admin_save_item,
    ("POST", "/api/admin/delete"): api.admin_delete_item,
    # ---- admin recipes / combos ----
    ("POST", "/api/admin/recipe/save"): api.admin_save_recipe,
    ("POST", "/api/admin/recipe/delete"): api.admin_delete_recipe,
    ("POST", "/api/admin/combo/save"): api.admin_save_combo,
    ("POST", "/api/admin/combo/delete"): api.admin_delete_combo,
    # ---- admin orders ----
    ("GET", "/api/admin/orders"): api.admin_orders,
    ("POST", "/api/admin/status"): api.admin_set_status,
    ("POST", "/api/admin/add-order"): api.admin_add_order,
    ("POST", "/api/admin/advance"): api.admin_advance_status,
    # ---- admin tables ----
    ("POST", "/api/admin/table/save"): api.admin_table_save,
    ("POST", "/api/admin/table/delete"): api.admin_table_delete,
    ("GET", "/api/admin/tables"): api.admin_tables,
    ("GET", "/api/admin/table-orders"): api.table_orders,
    # ---- admin coupons ----
    ("POST", "/api/admin/coupon/save"): api.admin_coupon_save,
    ("POST", "/api/admin/coupon/delete"): api.admin_coupon_delete,
    # ---- v5: shop settings ----
    ("GET", "/api/admin/shop-status"): api.admin_shop_status,
    ("POST", "/api/admin/shop/save"): api.admin_shop_save,
    # ---- v5: categories ----
    ("POST", "/api/admin/category/save"): api.admin_category_save,
    ("POST", "/api/admin/category/delete"): api.admin_category_delete,
    # ---- v5: low stock ----
    ("GET", "/api/admin/low-stock"): api.admin_low_stock,
    # ---- v5: report ----
    ("GET", "/api/admin/report"): api.admin_report,
    ("GET", "/api/admin/report/csv"): api.admin_report_csv,
    # ---- v5: backup ----
    ("GET", "/api/admin/backup/download"): api.admin_backup_download,
    ("POST", "/api/admin/backup/restore"): api.admin_backup_restore,
}

STATIC_PAGES = {
    "/": "index.html",
    "/admin": "admin.html",
    "/admin/": "admin.html",
}


def _local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "Diancai/5.0"

    def _send_bytes(self, status, raw, content_type, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_json(self, status, data):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _send_404(self):
        self._send_json(404, {"error": "未找到资源"})

    def _handle(self, method):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        params = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))

        body = dict(params)
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > MAX_BODY_BYTES:
                self._send_json(413, {"error": "请求内容过大（图片请控制在 5MB 以内）"})
                return
            raw = self.rfile.read(length) if length else b""
            if raw:
                try:
                    parsed_body = json.loads(raw.decode("utf-8"))
                    if not isinstance(parsed_body, dict):
                        raise ValueError("JSON root must be object")
                    body.update(parsed_body)
                except (ValueError, UnicodeDecodeError):
                    self._send_json(400, {"error": "请求体不是合法 JSON"})
                    return

        handler = ROUTES.get((method, path))
        if handler is not None:
            try:
                result = handler(params, body)
            except api.ApiError as exc:
                result = api._err_handler(params, body, exc)
            except Exception as exc:
                result = (500, {"error": "服务器内部错误: %s" % exc})

            # Support (status, dict) or (status, bytes, content_type)
            if len(result) == 3:
                status, data, content_type = result
                # Build Content-Disposition for file downloads
                extra = {}
                if content_type == "application/octet-stream":
                    fname = "diancai_backup_%s.db" % time.strftime("%Y%m%d_%H%M%S")
                    extra["Content-Disposition"] = "attachment; filename=\"%s\"" % fname
                elif content_type.startswith("text/csv"):
                    date_part = params.get("date") or time.strftime("%Y%m%d")
                    date_part = date_part.replace("-", "")
                    extra["Content-Disposition"] = "attachment; filename=\"orders_%s.csv\"" % date_part
                self._send_bytes(status, data, content_type, extra)
            else:
                status, data = result
                self._send_json(status, data)
            return

        if method == "GET":
            self._serve_static(path)
        else:
            self._send_404()

    def _serve_static(self, path):
        rel = STATIC_PAGES.get(path)
        if rel is None:
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
            else:
                rel = path.lstrip("/")
        if not rel or ".." in rel or "\\" in rel:
            self._send_404()
            return

        full = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not (full == STATIC_DIR or full.startswith(STATIC_DIR + os.sep)):
            self._send_404()
            return
        if not os.path.isfile(full):
            self._send_404()
            return

        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send_bytes(200, f.read(), ctype)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def log_message(self, fmt, *args):
        pass


def main():
    db.init_db()
    api.ensure_upload_dir()
    ip = _local_ip()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print("=" * 48)
    print("  扫码点菜服务已启动 v5 (Python 标准库, 零依赖)")
    print("  顾客端: http://127.0.0.1:%d/" % PORT)
    print("  顾客端(局域网): http://%s:%d/" % (ip, PORT))
    print("  后台端: http://%s:%d/admin" % (ip, PORT))
    print("  默认后台密码: %s" % api.ADMIN_PASSWORD)
    print("  按 Ctrl+C 停止服务")
    print("=" * 48)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
