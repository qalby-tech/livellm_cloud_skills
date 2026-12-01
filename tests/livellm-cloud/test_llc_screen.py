"""A Windows machine's screen server and the port range for port groups with
scripts/llc.py, against a stand-in for LiveLLM's API: screen-server reads the
state with what to do next, screen-server-install posts with no body, a
machine LiveLLM can't get onto asks the user before a restart, node-ports
reads the range as the API answers, and a LiveLLM without the routes says so
plainly.

Run from the repository root:  python3 -m unittest discover -s tests/livellm-cloud
"""

import contextlib
import importlib.util
import io
import json
import sys
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.dont_write_bytecode = True  # keep the skill folder clean
SCRIPT = Path(__file__).resolve().parents[2] / "skills" / "livellm-cloud" / "scripts" / "llc.py"
spec = importlib.util.spec_from_file_location("llc", SCRIPT)
llc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(llc)

NODE_PORTS = {"from": 30000, "to": 32767, "inUse": [{"port": 30001, "resource": "box", "group": "stream"},
                                                   {"port": 30022, "resource": "box"}]}


class FakeAPI:
    """Every call answers `answer` with `status` (a str answer is sent as
    plain text, as a router's 404 page is); records every call."""

    def __init__(self, status=200, answer=None):
        self.calls = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                fake.calls.append((self.command, self.path))
                self.reply()

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                fake.calls.append((self.command, self.path, self.rfile.read(n)))
                self.reply()

            def reply(self):
                body = answer if answer is not None else {"state": "working", "detail": "virtual monitor"}
                if isinstance(body, str):
                    raw, kind = body.encode(), "text/plain; charset=utf-8"
                else:
                    raw, kind = json.dumps(body).encode(), "application/json"
                self.send_response(status)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


class Stand(unittest.TestCase):

    def use(self, **kw):
        fake = FakeAPI(**kw)
        self.addCleanup(fake.server.server_close)
        self.addCleanup(fake.server.shutdown)
        saved = {k: getattr(llc, k) for k in ("API", "API_KEY")}
        self.addCleanup(lambda: [setattr(llc, k, v) for k, v in saved.items()])
        llc.API, llc.API_KEY = fake.url, "llc_test"
        return fake

    def run_llc(self, fn, **kw):
        buf = io.StringIO()
        problem = None
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            try:
                fn(types.SimpleNamespace(**kw))
            except llc.Problem as p:
                problem = p
        text = buf.getvalue()
        return (json.loads(text) if text.strip() else None), problem


class ScreenServer(Stand):

    def test_reads_the_state(self):
        fake = self.use()
        res, problem = self.run_llc(llc.screen_server, id="win")
        self.assertIsNone(problem)
        self.assertEqual(fake.calls, [("GET", "/v1/workloads/win/screen-server")])
        self.assertEqual(res["state"], "working")
        self.assertNotIn("next", res)

    def test_none_names_the_install(self):
        self.use(answer={"state": "none"})
        res, _ = self.run_llc(llc.screen_server, id="win")
        self.assertIn("screen-server-install win --yes", res["next"])

    def test_failed_names_the_retry(self):
        self.use(answer={"state": "failed", "detail": "no administrator", "log": ["x"]})
        res, _ = self.run_llc(llc.screen_server, id="win")
        self.assertIn("tell the user", res["next"])
        self.assertIn("screen-server-install win --yes", res["next"])

    def test_install_posts_nothing(self):
        fake = self.use(status=202, answer={"state": "installing"})
        res, problem = self.run_llc(llc.screen_server_install, id="win", yes=True)
        self.assertIsNone(problem)
        self.assertEqual(fake.calls[0][:2], ("POST", "/v1/workloads/win/screen-server"))
        self.assertEqual(fake.calls[0][2], b"")
        self.assertEqual(res["state"], "installing")
        self.assertIn("screen-server win", res["next"])

    def test_unreachable_asks_the_user_before_a_restart(self):
        self.use(status=409, answer={"error": "Can't reach this machine yet: restart it once.", "code": "machine_unreachable"})
        _, problem = self.run_llc(llc.screen_server, id="win")
        self.assertEqual((problem.code, problem.status), (llc.EXIT_USER, 409))
        self.assertIn("ask the user", problem.next)
        self.assertIn("llc.py restart win --yes", problem.next)
        self.assertNotIn("VPN", problem.next)

    def test_stopped_starts_it_first(self):
        self.use(status=409, answer={"error": "win is stopped.", "code": "machine_stopped"})
        for fn, kw in ((llc.screen_server, {}), (llc.screen_server_install, {"yes": True})):
            _, problem = self.run_llc(fn, id="win", **kw)
            self.assertEqual((problem.code, problem.status), (llc.EXIT_USER, 409))
            self.assertIn("llc.py start win", problem.next)
            self.assertNotIn("retry", problem.next)

    def test_route_missing(self):
        self.use(status=404, answer="404 page not found\n")
        _, problem = self.run_llc(llc.screen_server_install, id="win", yes=True)
        self.assertIn("isn't available on this LiveLLM", problem.message)
        self.assertEqual(problem.status, 404)

    def test_refusal_keeps_the_api_words(self):
        self.use(status=422, answer={"error": "box isn't a Windows machine.", "code": "screen_server_unsupported"})
        _, problem = self.run_llc(llc.screen_server_install, id="box", yes=True)
        self.assertIn("isn't a Windows machine", problem.message)


class NodePorts(Stand):

    def test_reads_the_range_and_the_numbers_in_use(self):
        fake = self.use(answer=NODE_PORTS)
        res, problem = self.run_llc(llc.node_ports)
        self.assertIsNone(problem)
        self.assertEqual(fake.calls, [("GET", "/v1/node-ports")])
        self.assertEqual(res, NODE_PORTS)

    def test_route_missing(self):
        self.use(status=404, answer="404 page not found\n")
        _, problem = self.run_llc(llc.node_ports)
        self.assertEqual((problem.code, problem.status), (llc.EXIT_USER, 404))
        self.assertIn("Dynamic group", problem.next)


if __name__ == "__main__":
    unittest.main()
