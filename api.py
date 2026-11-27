import argparse
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from processor import DB_PATH, init_db


class ApiHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)

        # Головна сторінка вебпанелі
        if url.path == "/":
            html = Path("dashboard.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        # Зведені дані для панелі (стани 3 місць + останні події + команди)
        if url.path == "/api/overview":
            with closing(sqlite3.connect(DB_PATH)) as db:
                db.row_factory = sqlite3.Row
                desks = [
                    dict(r)
                    for r in db.execute(
                        "SELECT sensor_id, occupied, last_active_at, updated_at FROM desk_states ORDER BY sensor_id"
                    ).fetchall()
                ]
                events = [
                    dict(r)
                    for r in db.execute(
                        """
                        SELECT event_id, device_id, sensor_id, observed_at, received_at, metric, value, unit, source
                        FROM events ORDER BY rowid DESC LIMIT 12
                        """
                    ).fetchall()
                ]
                commands = [
                    dict(r)
                    for r in db.execute(
                        """
                        SELECT command_id, device_id, sensor_id, action, status, issued_at, expires_at, ack_at
                        FROM commands ORDER BY rowid DESC LIMIT 10
                        """
                    ).fetchall()
                ]
            return self.reply_json(200, {"desks": desks, "events": events, "commands": commands})

        # Стандартні маршрути /api/devices/{device_id}/latest та /events
        parts = url.path.strip("/").split("/")
        if len(parts) != 4 or parts[:2] != ["api", "devices"] or parts[3] not in ("latest", "events"):
            return self.reply_json(404, {"error": "route not found"})

        device_id = parts[2]
        if not device_id or len(device_id) > 64:
            return self.reply_json(400, {"error": "invalid device_id"})

        try:
            limit = int(parse_qs(url.query).get("limit", ["30"])[0])
        except ValueError:
            return self.reply_json(400, {"error": "invalid limit"})

        if not 1 <= limit <= 100:
            return self.reply_json(400, {"error": "limit must be 1..100"})

        size = 1 if parts[3] == "latest" else limit
        with closing(sqlite3.connect(DB_PATH)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """
                SELECT event_id, device_id, sensor_id, observed_at, received_at, metric, value, unit, source
                FROM events
                WHERE device_id = ?
                ORDER BY rowid DESC
                LIMIT ?
                """,
                (device_id, size),
            ).fetchall()

        items = [dict(r) for r in rows]
        if parts[3] == "latest":
            return self.reply_json(200, items[0] if items else None)
        return self.reply_json(200, items)

    def reply_json(self, status: int, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    init_db()
    print(f"WEB DASHBOARD & API -> http://127.0.0.1:{args.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), ApiHandler).serve_forever()


if __name__ == "__main__":
    main()