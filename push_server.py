import json
import os
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from notify import send_push
from jobs.monthly_bank_rates import send_monthly_bank_rates
from apps.postit.app import (
    MANIFEST_JSON,
    append_postit,
    create_postit,
    delete_postit,
    get_image_file,
    get_public_config,
    get_static_file,
    init_postit_db,
    list_postits,
    push_postit_summary,
    update_postit,
)


class PushAPIHandler(BaseHTTPRequestHandler):
    """외부 웹페이지/스크립트에서 호출해 ntfy 푸시를 보낼 수 있는 초경량 HTTP API"""

    def _cors_origin(self) -> str:
        return os.getenv("PUSH_CORS_ORIGIN", "*").strip() or "*"

    def _send_json(self, status: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", self._cors_origin())
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-API-Key")
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self, query: dict) -> bool:
        expected = os.getenv("PUSH_API_KEY", "").strip()
        if not expected:
            return True
        provided = (
            self.headers.get("X-API-Key", "").strip()
            or (query.get("key", [""])[0]).strip()
        )
        return provided == expected

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self._cors_origin())
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-API-Key")
        self.end_headers()

    def _send_bytes(self, status: int, content_type: str, body: bytes, no_cache: bool = False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if no_cache:
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self, max_bytes: int = 65536) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > max_bytes:
            raise ValueError("요청 크기가 너무 큽니다.")
        raw = self.rfile.read(length).decode("utf-8", errors="replace").strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, ValueError):
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        if parsed.path in ("/", "/health"):
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "nas-worker",
                    "started_at": getattr(self.server, "started_at", ""),
                },
            )
            return
        if parsed.path in ("/memo", "/memo/", "/postit", "/postit/"):
            page = get_static_file("postit.html")
            if not page:
                self._send_json(404, {"ok": False, "error": "static_not_found"})
                return
            self._send_bytes(200, page[1], page[0], no_cache=True)
            return
        if parsed.path.startswith("/static/"):
            filename = parsed.path[len("/static/"):]
            asset = get_static_file(filename)
            if not asset:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            self._send_bytes(200, asset[1], asset[0], no_cache=True)
            return
        if parsed.path == "/memo/manifest.json":
            self._send_bytes(200, "application/manifest+json; charset=utf-8", MANIFEST_JSON.encode("utf-8"))
            return
        if parsed.path.startswith("/api/postits/image/"):
            filename = parsed.path[len("/api/postits/image/"):]
            img = get_image_file(filename)
            if not img:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            self._send_bytes(200, img[1], img[0])
            return
        if parsed.path == "/api/config":
            self._send_json(200, {"ok": True, **get_public_config()})
            return
        if parsed.path == "/api/postits":
            cat = query.get("category", ["all"])[0]
            show_done = query.get("done", ["0"])[0] == "1"
            q = query.get("q", [""])[0].strip()
            items = list_postits(category=cat, show_done=show_done, query=q)
            self._send_json(200, {"ok": True, "items": items})
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        if parsed.path == "/api/config":
            self._send_json(200, {"ok": True, **get_public_config()})
            return
        if parsed.path == "/api/postits":
            try:
                data = self._read_json_body(max_bytes=6 * 1024 * 1024)
                rem = data.get("reminder_minutes", 4320)
                rem_minutes = int(rem) if rem is not None else 4320
                item = create_postit(
                    str(data.get("text", "")),
                    image_data=str(data.get("image", "")),
                    reminder_minutes=rem_minutes,
                    manual_time=str(data.get("due_time", "") or ""),
                )
                self._send_json(200, {"ok": True, "item": item})
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
            return

        if parsed.path == "/api/postits/update":
            data = self._read_json_body()
            postit_id = int(data.get("id", 0) or 0)
            ok = update_postit(
                postit_id,
                category=data.get("category"),
                is_done=data.get("is_done"),
            )
            self._send_json(200 if ok else 404, {"ok": ok})
            return

        if parsed.path == "/api/postits/append":
            try:
                data = self._read_json_body()
                postit_id = int(data.get("id", 0) or 0)
                ask_ai = data.get("ask_ai", None)
                if ask_ai is not None:
                    ask_ai = bool(ask_ai)
                item = append_postit(postit_id, str(data.get("text", "")), ask_ai=ask_ai)
                if not item:
                    self._send_json(404, {"ok": False, "error": "not_found"})
                    return
                self._send_json(200, {"ok": True, "item": item})
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
            return

        if parsed.path == "/api/postits/delete":
            data = self._read_json_body()
            postit_id = int(data.get("id", 0) or 0)
            ok, cal_deleted = delete_postit(postit_id)
            self._send_json(200 if ok else 404, {"ok": ok, "calendar_deleted": cal_deleted})
            return

        if parsed.path == "/api/postits/push-summary":
            ok, count = push_postit_summary()
            self._send_json(200 if ok else 502, {"ok": ok, "count": count})
            return

        if parsed.path == "/api/bank-rates":
            data = self._read_json_body()
            notify = bool(data.get("notify", True))
            result = send_monthly_bank_rates(notify=notify)
            self._send_json(200 if result.get("ok") else 502, result)
            return

        if parsed.path == "/restart":
            if not self._check_auth(query):
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            self._send_json(200, {"ok": True, "restarting": True})
            print("[push_api] /restart 요청 수신 → 0.5초 후 프로세스 종료 (Docker 자동 재시작)")
            threading.Timer(0.5, lambda: os._exit(0)).start()
            return

        if parsed.path != "/push":
            self._send_json(404, {"ok": False, "error": "not_found"})
            return

        if not self._check_auth(query):
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 65536:
            self._send_json(413, {"ok": False, "error": "payload_too_large"})
            return

        raw = self.rfile.read(length).decode("utf-8", errors="replace").strip()

        title = "NAS Worker"
        message = ""
        priority = 4
        tags = None

        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    message = str(data.get("message", "")).strip()
                    title = str(data.get("title", title)).strip() or title
                    if "priority" in data:
                        priority = int(data["priority"])
                    if isinstance(data.get("tags"), list):
                        tags = [str(t) for t in data["tags"]]
                else:
                    message = str(data).strip()
            except (json.JSONDecodeError, ValueError):
                message = raw

        if not message:
            self._send_json(400, {"ok": False, "error": "message_required"})
            return

        ok = send_push(message=message, title=title, priority=priority, tags=tags)
        self._send_json(200 if ok else 502, {"ok": ok})

    def log_message(self, format, *args):
        print(f"[push_api] {self.address_string()} - {format % args}")


def start_push_server() -> ThreadingHTTPServer:
    init_postit_db()
    port = int(os.getenv("PUSH_API_PORT", "8765"))
    server = ThreadingHTTPServer(("0.0.0.0", port), PushAPIHandler)
    server.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"[push_api] 공용 푸시 API + 포스트잇 서버 시작됨 (0.0.0.0:{port}/memo)")
    return server
