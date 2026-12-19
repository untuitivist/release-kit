import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def make_server(updater, port):
    token = os.environ.get("RELEASE_KIT_TOKEN", "")
    if not token:
        raise ValueError("Set RELEASE_KIT_TOKEN before serving")

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data):
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            if isinstance(data, bytes):
                self.send_header("Content-Type", "text/html; charset=utf-8")
            else:
                self.send_header("Content-Type", "application/json")
                data = json.dumps(data).encode()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/":
                self.reply(200, Path(__file__).with_name("index.html").read_bytes())
            else:
                self.reply(404, {"error": "Unknown route"})

        def do_POST(self):
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth.encode(), ("Bearer " + token).encode()):
                return self.reply(401, {"error": "Invalid access token"})
            try:
                if self.path == "/status":
                    data = updater.status()
                elif self.path == "/check":
                    data = updater.check()
                elif self.path == "/releases":
                    data = updater.releases()
                elif self.path == "/rollback":
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
                    data = updater.run("rollback", tag=body.get("version") if isinstance(body, dict) else None)
                elif self.path in ("/update", "/recover"):
                    data = updater.run(self.path[1:])
                else:
                    return self.reply(404, {"error": "Unknown route"})
            except Exception as exc:
                return self.reply(409, {"error": str(exc)})
            self.reply(200, data)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(updater, port):
    with make_server(updater, port) as server:
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
