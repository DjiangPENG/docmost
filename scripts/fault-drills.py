#!/usr/bin/env python3
"""Fault drill scripts for deployment and write-path resiliency.

Each drill starts isolated local mocks on ephemeral ports, reproduces one
failure mode, and prints diagnostic output so operators can verify detection.
"""

import argparse
import errno
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _serve(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def drill_wrong_upstream():
    target = socket.socket()
    target.bind(("127.0.0.1", 0))
    closed_port = target.getsockname()[1]
    target.close()

    class GatewayHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{closed_port}/", timeout=1)
                status = 200
                body = b"unexpected"
            except Exception as exc:
                status = 502
                body = json.dumps(
                    {
                        "error": "bad_gateway",
                        "upstream": f"127.0.0.1:{closed_port}",
                        "reason": str(exc),
                    }
                ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = _serve(GatewayHandler)
    try:
        url = f"http://127.0.0.1:{server.server_port}/"
        try:
            urllib.request.urlopen(url, timeout=2)
            raise AssertionError("wrong upstream unexpectedly succeeded")
        except urllib.error.HTTPError as exc:
            payload = json.loads(exc.read().decode())
            assert exc.code == 502
            assert payload["error"] == "bad_gateway"
            print(
                "DIAG wrong-upstream: status=502 upstream=%s reason=%s -> "
                "check upstream address/container state"
                % (payload["upstream"], payload["reason"][:80])
            )
    finally:
        server.shutdown()


def drill_fake_200():
    class FakeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<html><body>not really an app</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = _serve(FakeHandler)
    try:
        url = f"http://127.0.0.1:{server.server_port}/"
        with urllib.request.urlopen(url, timeout=2) as resp:
            status = resp.status
            content_type = resp.headers.get("Content-Type", "")
        assert status == 200
        if "text/html" not in content_type:
            print(
                "DIAG fake-200: status=200 content-type=%s -> "
                "rejected by homepage content-type check" % content_type
            )
        else:
            raise AssertionError("fake 200 was not detected")
    finally:
        server.shutdown()


def drill_port_conflict():
    first = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    first.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    first.bind(("127.0.0.1", 0))
    first.listen(1)
    port = first.getsockname()[1]
    second = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        try:
            second.bind(("127.0.0.1", port))
            raise AssertionError("port conflict was not reproduced")
        except OSError as exc:
            assert exc.errno == errno.EADDRINUSE
            print(
                "DIAG port-conflict: port=%d errno=%d (%s) -> "
                "choose a free port or stop the conflicting process"
                % (port, exc.errno, exc.strerror)
            )
    finally:
        second.close()
        first.close()


def drill_async_write():
    store = {"content": "", "visible_at": 0.0}
    lock = threading.Lock()

    class AppHandler(BaseHTTPRequestHandler):
        def _json(self, payload, status=200):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode() or "{}")
            if self.path == "/write":
                with lock:
                    store["content"] = payload.get("content", "")
                    store["visible_at"] = time.monotonic() + 2.0
                self._json({"ok": True})
            elif self.path == "/read":
                with lock:
                    visible = time.monotonic() >= store["visible_at"]
                    content = store["content"] if visible else ""
                self._json({"content": content})
            else:
                self._json({"error": "not found"}, 404)

        def log_message(self, *args):
            pass

    server = _serve(AppHandler)
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        req = urllib.request.Request(
            base + "/write",
            data=json.dumps({"content": "written"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            assert resp.status == 200

        deadline = time.monotonic() + 0.6
        confirmed = False
        while time.monotonic() < deadline:
            read_req = urllib.request.Request(
                base + "/read",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(read_req, timeout=2) as resp:
                if json.loads(resp.read().decode()).get("content") == "written":
                    confirmed = True
                    break
            time.sleep(0.1)
        if not confirmed:
            print(
                "DIAG async-write: write returned success but poll timed out -> "
                "result unconfirmed, verify before retrying"
            )
        else:
            raise AssertionError("async write timeout was not reproduced")
    finally:
        server.shutdown()


DRILLS = {
    "wrong-upstream": drill_wrong_upstream,
    "fake-200": drill_fake_200,
    "port-conflict": drill_port_conflict,
    "async-write": drill_async_write,
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", nargs="?", choices=[*DRILLS, "all"], default="all")
    args = parser.parse_args()
    names = list(DRILLS) if args.scenario == "all" else [args.scenario]
    for name in names:
        DRILLS[name]()
        print(f"PASS drill: {name}")


if __name__ == "__main__":
    sys.exit(main())
