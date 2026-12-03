"""Synthetic Kaiten HTTP only; accepts no real configuration or credentials."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from agent_service.http import HttpClient


class KaitenStand:
    def __init__(self):
        self.comments = []
        self.requests = []
        self.page_size = 2
        self.card = {"id": 12, "board_id": 20, "archived": False,
                     "title": "Synthetic card", "description": "Synthetic context"}
        stand = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.dispatch("GET")

            def do_POST(self):
                self.dispatch("POST")

            def do_PATCH(self):
                self.dispatch("PATCH")

            def dispatch(self, method):
                if self.headers.get("Authorization") != "Bearer synthetic":
                    self.send_error(401)
                    return
                url = urlsplit(self.path)
                query = parse_qs(url.query)
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"null")
                stand.requests.append((method, url.path, query, body))
                headers = {}
                if method == "GET" and url.path == "/api/v1/users/current":
                    data = {"id": 7}
                elif method == "GET" and url.path == "/api/v1/cards/12":
                    data = stand.card
                elif method == "POST" and url.path == "/api/v1/cards/12/comments":
                    data = {"id": len(stand.comments) + 1, "card_id": 12,
                            "author_id": 7, "text": body["text"], "deleted": False}
                    stand.comments.append(data)
                elif method == "PATCH" and url.path.startswith("/api/v1/cards/12/comments/"):
                    native = url.path.rsplit("/", 1)[1]
                    data = next((c for c in stand.comments if str(c["id"]) == native), None)
                    if data is None:
                        self.send_error(404)
                        return
                    data["text"] = body["text"]
                elif method == "GET" and url.path == "/api/v1/cards/12/comments":
                    offset = int(query.get("offset", ["0"])[0])
                    headers["X-Pagination-Limit"] = str(stand.page_size)
                    data = stand.comments[offset:offset + stand.page_size]
                else:
                    self.send_error(404)
                    return
                raw = json.dumps(data).encode()
                self.send_response(201 if method == "POST" else 200)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = HttpClient(f"http://127.0.0.1:{self.server.server_port}", allow_loopback_http=True)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
