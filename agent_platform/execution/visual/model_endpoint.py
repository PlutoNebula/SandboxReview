"""Loopback endpoint copied into a single disposable test environment. No provider credentials."""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).parent


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/sample":
            return self.send_error(404)
        # A real, isolated page. The random content is unknown to both planners.
        body = f"<html><title>Test page</title><body><h1>{sys.argv[1]}</h1></body></html>"
        self.reply(200, body.encode(), "text/html; charset=utf-8")
        # The next model request carries an acknowledgement of the served
        # document, never its marker. The value is not forwarded to a model.
        self.server.sample_after = self.server.seq

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path not in ("/v1/messages", "/v1/chat/completions"):
            return self.send_error(404)
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length <= 2_000_000:
            return self.send_error(413)
        self.server.seq += 1
        seq = self.server.seq
        req = {"seq": seq, "path": path, "payload": json.loads(self.rfile.read(length)),
               "sample_after": self.server.sample_after}
        self.server.sample_after = None
        (ROOT / "part").write_text(json.dumps(req))
        os.replace(ROOT / "part", ROOT / "model_request.json")
        for _ in range(380):
            time.sleep(.1)
            try:
                reply = json.loads((ROOT / "model_reply.json").read_bytes())
                if reply["seq"] == seq:
                    return self.reply(reply["status"], json.dumps(reply["body"]).encode())
            except (OSError, ValueError):
                pass
        self.send_error(504)


server = HTTPServer(("127.0.0.1", 18941), Handler)
server.seq = 0
server.sample_after = None
server.serve_forever()
