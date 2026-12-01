"""A machine's public address with scripts/llc.py, against a stand-in for
LiveLLM's API that records every call: create turns it on with --public or
off with --no-public (machines only, one or the other, never against what the
file says) and sends nothing when neither is given; `public ID` shows it and,
with --on or --off and --yes, changes it; a set sends it in the vm block. A
LiveLLM without the setting is refused before anything is written. Turning it
on with no networks named lets everyone in, which the answer says. ls,
connect and whoami show it, and each refusal by its code keeps the API's
words, tells the user and never says to retry.

Run from the repository root:  python3 -m unittest discover -s tests/livellm-cloud
Only the standard library.
"""

import contextlib
import copy
import importlib.util
import io
import json
import sys
import tempfile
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

# The workspace as a LiveLLM with the setting (API 0.97) answers it.
WORKSPACE = {"name": "acme", "publicSwitch": True, "publicDefault": True, "publicAvailable": True, "spec": {
    "workloads": [
        {"id": "web", "type": "vm-ubuntu", "vm": {"public": True, "publicAddress": "203.0.113.34",
                                                  "allowCIDRs": ["198.51.100.0/24"]}},
        {"id": "box", "type": "vm-ubuntu", "vm": {"public": False}},
        {"id": "kept", "type": "vm-ubuntu", "vm": {"public": False, "allowCIDRs": ["198.51.100.7/32"]}},
        {"id": "shut", "type": "vm-ubuntu", "vm": {"public": True}},
        {"id": "site", "type": "pod", "pod": {"image": "nginx"}},
        # a desktop made before the switch: reads true, its 3389 not published
        {"id": "desk", "type": "vm-ubuntu-desktop", "vm": {"public": True, "allowCIDRs": ["198.51.100.0/24"]}},
        # a desktop Public was turned on for: 3389 published
        {"id": "win", "type": "vm-windows", "vm": {"public": True, "allowCIDRs": ["198.51.100.0/24"]}},
        # a desktop with no networks let in: the status can't tell
        {"id": "dark", "type": "vm-ubuntu-desktop", "vm": {"public": True}},
    ]}}
# The same workspace from a LiveLLM without the setting.
OLD = {"name": "acme", "spec": {"workloads": [{"id": "web", "type": "vm-ubuntu", "vm": {}}]}}

STATUS = {"workloads": [
    {"id": "web", "type": "vm-ubuntu", "phase": "Running", "ready": True, "ssh": "",
     "addresses": {"public": {"host": "203.0.113.34", "mode": "dedicated", "ssh": {"port": 22}}}},
    {"id": "box", "type": "vm-ubuntu", "phase": "Running", "ready": True, "addresses": {}},
    {"id": "shut", "type": "vm-ubuntu", "phase": "Running", "ready": True, "addresses": {}},
    {"id": "desk", "type": "vm-ubuntu-desktop", "phase": "Running", "ready": True, "ssh": "",
     "addresses": {"public": {"host": "192.0.2.1", "mode": "shared", "ssh": {"port": 30022}}}},
    {"id": "win", "type": "vm-windows", "phase": "Running", "ready": True, "ssh": "",
     "addresses": {"public": {"host": "192.0.2.1", "mode": "shared", "ssh": {"port": 30023},
                              "rdp": {"port": 30024}}}},
    {"id": "dark", "type": "vm-ubuntu-desktop", "phase": "Running", "ready": True, "addresses": {}},
]}

# Each refusal as the API sends it: code -> (status, its words).
REFUSALS = {
    "public_switch_off": (409, "The public address switch isn't on for this cluster yet."),
    "public_address_none_left": (409, "No public addresses are left here. Try again later."),
    "public_address_cap": (409, "This account has all the public addresses it can hold."),
    "public_ports_taken": (409, "Ports 30100-30126 of group stream are in use elsewhere. Remove the group or try "
                                "again later."),
    "public_address_given": (422, "workload web: The public address is chosen by the platform."),
}


class FakeAPI:
    """Answers GET /v1/workspace with self.workspace, GET /v1/status with
    STATUS, POST …/connect with a machine, anything else 200 {}; records every
    call."""

    def __init__(self):
        self.calls = []
        self.workspace = copy.deepcopy(WORKSPACE)
        self.status = copy.deepcopy(STATUS)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self, body=None):
                fake.calls.append((self.command, self.path, body))
                if self.command == "GET" and self.path == "/v1/workspace":
                    payload = fake.workspace
                elif self.command == "GET" and self.path == "/v1/status":
                    payload = fake.status
                elif self.command == "POST" and self.path.endswith("/connect"):
                    payload = {"type": "vm-ubuntu", "token": "t"}
                else:
                    payload = {}
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def body(self):
                return json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"null")

            def do_POST(self):
                self.answer(self.body())

            def do_PATCH(self):
                self.answer(self.body())

            def do_GET(self):
                self.answer()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


class PublicAddressTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeAPI()
        self.addCleanup(self.fake.server.server_close)
        self.addCleanup(self.fake.server.shutdown)
        saved = {k: getattr(llc, k) for k in ("API", "API_KEY")}
        self.addCleanup(lambda: [setattr(llc, k, v) for k, v in saved.items()])
        llc.API, llc.API_KEY = self.fake.url, "llc_test"
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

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

    def file(self, body):
        path = Path(self.dir.name) / "body.json"
        path.write_text(json.dumps(body))
        return str(path)

    def create(self, body, typ="vm-ubuntu", on=False, off=False):
        return self.run_llc(llc.create, type=typ, json=self.file(body), join=None, engine=None,
                            private_address=None, no_private_network=False, public=on, no_public=off, yes=True)

    def public(self, wid, on=False, off=False, allow=None, yes=True):
        return self.run_llc(llc.public, id=wid, on=on, off=off, allow=allow, yes=yes)

    def sent(self):
        (method, path, body), = self.fake.writes()
        return method, path, body

    # --- create ---

    def test_neither_flag_sends_nothing(self):
        res, problem = self.create({"id": "new"})
        self.assertIsNone(problem)
        self.assertEqual(self.sent(), ("POST", "/v1/workloads/vm-ubuntu", {"id": "new"}))
        self.assertNotIn("public", res)
        # the one read is the private address the machine got, never the public setting
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "GET"]), 1)

    def test_public_is_sent_flat_beside_the_id(self):
        res, problem = self.create({"id": "new", "allowCIDRs": ["198.51.100.0/24"]}, on=True)
        self.assertIsNone(problem)
        self.assertEqual(self.sent()[2], {"id": "new", "allowCIDRs": ["198.51.100.0/24"], "public": True})
        self.assertIs(res["public"], True)
        self.assertNotIn("note", res)
        self.fake.calls.clear()
        res, problem = self.create({"id": "new"}, off=True)
        self.assertIsNone(problem)
        self.assertEqual(self.sent()[2], {"id": "new", "public": False})
        self.assertIs(res["public"], False)

    def test_turning_it_on_with_no_networks_says_everyone_may_connect(self):
        for body, on in (({"id": "new"}, True), ({"id": "new", "public": True}, False),
                         ({"id": "new", "allowCIDRs": []}, True)):
            res, problem = self.create(body, on=on)
            self.assertIsNone(problem, body)
            self.assertEqual(res["allowCIDRs"], ["0.0.0.0/0"], body)
            self.assertIn("everyone", res["note"], body)
            self.assertIn("--allow", res["note"], body)

    def test_the_flags_are_one_or_the_other_and_for_machines_only(self):
        _, problem = self.create({"id": "new"}, on=True, off=True)
        self.assertIn("one or the other", problem.message)
        for typ in ("pod", "desktop", "browser", "storage"):
            _, problem = self.create({"id": "x"}, typ=typ, on=True)
            self.assertIn("is for a machine", problem.message, typ)
        self.assertEqual(self.fake.calls, [])

    def test_a_file_that_says_otherwise_is_refused_not_overridden(self):
        for body, on, off in (({"id": "new", "public": False}, True, False),
                              ({"id": "new", "public": True}, False, True)):
            _, problem = self.create(body, on=on, off=off)
            self.assertEqual(problem.next, "say it once", body)
        self.assertEqual(self.fake.calls, [])
        _, problem = self.create({"id": "new", "public": True}, on=True)
        self.assertIsNone(problem)

    def test_a_public_address_in_the_file_is_refused(self):
        _, problem = self.create({"id": "new", "publicAddress": "203.0.113.9"})
        self.assertIn("LiveLLM's to pick", problem.message)
        self.assertEqual(self.fake.calls, [])

    def test_a_livellm_without_the_setting_is_refused_before_the_create(self):
        self.fake.workspace = OLD
        for body, on, off in (({"id": "new"}, False, True), ({"id": "new", "public": True}, False, False)):
            _, problem = self.create(body, on=on, off=off)
            self.assertIn("no public address setting", problem.message)
            self.assertIn("0.97", problem.next)
        self.assertEqual(self.fake.writes(), [])

    # --- the public command ---

    def test_public_shows_the_setting_without_writing(self):
        res, problem = self.public("web", yes=False)
        self.assertIsNone(problem)
        self.assertEqual(res["public"], True)
        self.assertEqual(res["publicAddress"], "203.0.113.34")
        self.assertEqual(res["allowCIDRs"], ["198.51.100.0/24"])
        self.assertEqual(res["outside"]["mode"], "dedicated")
        self.assertEqual((res["publicSwitch"], res["publicAvailable"]), (True, True))
        self.assertEqual(self.fake.writes(), [])
        res, _ = self.public("box", yes=False)
        self.assertEqual((res["public"], res["allowCIDRs"]), (False, []))
        self.assertNotIn("publicAddress", res)

    def test_a_change_needs_yes(self):
        for kw in ({"on": True}, {"off": True}):
            _, problem = self.public("web" if "off" in kw else "box", yes=False, **kw)
            self.assertIn("needs --yes", problem.message)
            self.assertIn("ask the user", problem.next)
        # turning it on with no networks named warns before anything is written
        _, problem = self.public("box", on=True, yes=False)
        self.assertIn("0.0.0.0/0", problem.next)
        _, problem = self.public("box", on=True, allow="192.0.2.0/24", yes=False)
        self.assertNotIn("0.0.0.0/0", problem.next)
        _, problem = self.public("kept", on=True, yes=False)
        self.assertNotIn("0.0.0.0/0", problem.next)
        self.assertEqual(self.fake.writes(), [])

    def test_on_with_networks_patches_the_vm_block(self):
        res, problem = self.public("box", on=True, allow="198.51.100.0/24, 192.0.2.7/32")
        self.assertIsNone(problem)
        self.assertEqual(self.sent(), ("PATCH", "/v1/workloads/box",
                                       {"vm": {"public": True, "allowCIDRs": ["198.51.100.0/24", "192.0.2.7/32"]}}))
        self.assertEqual(res["allowCIDRs"], ["198.51.100.0/24", "192.0.2.7/32"])
        self.assertNotIn("note", res)

    def test_on_with_no_networks_says_everyone_may_connect(self):
        res, problem = self.public("box", on=True)
        self.assertIsNone(problem)
        self.assertEqual(self.sent()[2], {"vm": {"public": True}})
        self.assertEqual(res["allowCIDRs"], ["0.0.0.0/0"])
        self.assertIn("everyone", res["note"])

    def test_on_keeps_the_networks_kept_while_off(self):
        res, problem = self.public("kept", on=True)
        self.assertIsNone(problem)
        self.assertEqual(self.sent()[2], {"vm": {"public": True}})
        self.assertEqual(res["allowCIDRs"], ["198.51.100.7/32"])
        self.assertNotIn("note", res)

    def test_on_already_writes_nothing_unless_networks_change(self):
        res, problem = self.public("web", on=True)
        self.assertIsNone(problem)
        self.assertEqual(res["already"], "on")
        res, _ = self.public("shut", on=True)
        self.assertIn("no networks are let in", res["note"])
        self.assertEqual(self.fake.writes(), [])
        self.public("web", on=True, allow="192.0.2.0/24")
        self.assertEqual(self.sent()[2], {"vm": {"allowCIDRs": ["192.0.2.0/24"]}})

    def test_off_patches_false_and_keeps_the_networks(self):
        res, problem = self.public("web", off=True)
        self.assertIsNone(problem)
        self.assertEqual(self.sent(), ("PATCH", "/v1/workloads/web", {"vm": {"public": False}}))
        self.assertEqual(res["allowCIDRs"], ["198.51.100.0/24"])
        self.fake.calls.clear()
        res, _ = self.public("box", off=True)
        self.assertEqual(res["already"], "off")
        self.assertEqual(self.fake.writes(), [])

    def test_off_where_the_switch_is_off_is_refused_before_writing(self):
        self.fake.workspace["publicSwitch"] = False
        _, problem = self.public("web", off=True)
        self.assertEqual(problem.code, llc.EXIT_USER)
        self.assertIn("tell the user, and stop", problem.next)
        self.assertEqual(self.fake.writes(), [])

    def test_wrong_flags_and_targets(self):
        cases = ((dict(wid="web", on=True, off=True), "one or the other"),
                 (dict(wid="web", off=True, allow="192.0.2.0/24"), "--allow goes with --on"),
                 (dict(wid="web", allow="192.0.2.0/24"), "--allow goes with --on"),
                 (dict(wid="web", on=True, allow=" , "), "--allow needs networks"),
                 (dict(wid="site", on=True), "isn't a machine"),
                 (dict(wid="nope", on=True), "no resource"))
        for kw, words in cases:
            wid = kw.pop("wid")
            _, problem = self.public(wid, **kw)
            self.assertIn(words, problem.message, kw)
        self.fake.workspace = OLD
        _, problem = self.public("web", on=True)
        self.assertIn("no public address setting", problem.message)
        self.assertEqual(self.fake.writes(), [])

    # --- a set ---

    def test_a_set_sends_public_in_the_vm_block_and_says_when_it_opens_to_everyone(self):
        res, problem = self.run_llc(llc.set_settings, id="box", json=self.file({"vm": {"public": True}}), yes=True)
        self.assertIsNone(problem)
        self.assertEqual(self.sent(), ("PATCH", "/v1/workloads/box", {"vm": {"public": True}}))
        self.assertIn("everyone", res["note"])
        self.fake.calls.clear()
        res, _ = self.run_llc(llc.set_settings, id="box",
                              json=self.file({"vm": {"public": True, "allowCIDRs": ["192.0.2.0/24"]}}), yes=True)
        self.assertNotIn("note", res)
        self.fake.calls.clear()
        res, _ = self.run_llc(llc.set_settings, id="kept", json=self.file({"vm": {"public": True}}), yes=True)
        self.assertNotIn("note", res)

    def test_a_set_without_public_reads_nothing(self):
        _, problem = self.run_llc(llc.set_settings, id="web", json=self.file({"vm": {"cpus": 2}}), yes=True)
        self.assertIsNone(problem)
        self.assertEqual([c for c in self.fake.calls if c[0] == "GET"], [])

    def test_a_set_refuses_public_flat_and_a_public_address(self):
        for body in ({"public": True}, {"publicAddress": "203.0.113.9"}, {"vm": {"publicAddress": "203.0.113.9"}}):
            _, problem = self.run_llc(llc.set_settings, id="web", json=self.file(body), yes=True)
            self.assertIsNotNone(problem, body)
        self.assertEqual(self.fake.calls, [])

    def test_a_set_on_a_livellm_without_the_setting_is_refused(self):
        self.fake.workspace = OLD
        _, problem = self.run_llc(llc.set_settings, id="web", json=self.file({"vm": {"public": False}}), yes=True)
        self.assertIn("no public address setting", problem.message)
        self.assertEqual(self.fake.writes(), [])

    # --- reading it ---

    def test_ls_shows_public_and_the_address(self):
        rows = {r["id"]: r for r in llc.resources("t")}
        self.assertEqual((rows["web"]["public"], rows["web"]["publicAddress"]), (True, "203.0.113.34"))
        self.assertIs(rows["box"]["public"], False)
        self.assertNotIn("publicAddress", rows["box"])
        self.assertNotIn("public", rows["site"])

    def test_ls_shows_a_shared_address_from_the_status(self):
        self.fake.workspace["spec"]["workloads"][0]["vm"].pop("publicAddress")
        rows = {r["id"]: r for r in llc.resources("t")}
        self.assertEqual(rows["web"]["publicAddress"], "203.0.113.34")

    def test_whoami_shows_the_workspaces_setting(self):
        res, _ = self.run_llc(llc.whoami)
        self.assertEqual((res["publicSwitch"], res["publicDefault"], res["publicAvailable"]), (True, True, True))
        self.fake.workspace = OLD
        res, _ = self.run_llc(llc.whoami)
        self.assertNotIn("publicSwitch", res)

    def connect(self, wid):
        return self.run_llc(llc.connect, id=wid, tool=None, screen_width=None, format=None, env=False)

    def test_connect_reads_ssh_and_the_address_from_addresses(self):
        res, problem = self.connect("web")
        self.assertIsNone(problem)
        self.assertEqual(res["ssh"], {"address": "203.0.113.34:22", "host": "203.0.113.34", "port": "22"})
        self.assertEqual(res["publicAddress"], "203.0.113.34")
        self.assertIs(res["public"], True)
        self.assertEqual(res["addresses"]["public"]["mode"], "dedicated")
        self.assertNotIn("outside", res)

    def test_connect_says_why_nothing_outside_connects(self):
        res, _ = self.connect("box")
        self.assertIn("Public: Off", res["outside"])
        res, _ = self.connect("shut")
        self.assertIn("no networks are let in", res["outside"])

    # --- a desktop made before the switch: Remote Desktop ---

    def test_a_desktop_made_before_the_switch_says_remote_desktop_isnt_published(self):
        res, _ = self.public("desk", yes=False)
        self.assertIn("Remote Desktop (3389) isn't published", res["remoteDesktop"])
        self.assertIn("public desk --off --yes, then llc.py public desk --on --yes", res["remoteDesktop"])
        self.assertIn("new numbers", res["remoteDesktop"])
        res, _ = self.public("desk", on=True)
        self.assertEqual(res["already"], "on")
        self.assertIn("isn't published", res["remoteDesktop"])
        res, _ = self.public("desk", on=True, allow="203.0.113.0/24")
        self.assertEqual(self.sent()[2], {"vm": {"allowCIDRs": ["203.0.113.0/24"]}})
        self.assertIn("isn't published", res["remoteDesktop"])
        self.assertIn("never turn it off and on again for this", res["remoteDesktop"])
        res, _ = self.connect("desk")
        self.assertIn("isn't published", res["remoteDesktop"])
        self.assertIn("public desk --off --yes", res["remoteDesktop"])

    def test_a_desktop_with_remote_desktop_published_says_nothing(self):
        for res, _ in (self.public("win", yes=False), self.public("win", on=True), self.connect("win"),
                       self.public("web", yes=False)):
            self.assertNotIn("remoteDesktop", res)

    def test_a_desktop_the_status_cant_tell_says_what_to_look_for(self):
        res, _ = self.public("dark", yes=False)
        self.assertNotIn("remoteDesktop", res)
        res, _ = self.public("dark", on=True, allow="203.0.113.0/24")
        self.assertIn("if llc.py connect dark shows addresses.public with no rdp", res["remoteDesktop"])

    def test_remote_desktop_where_the_switch_is_off_says_so(self):
        self.fake.workspace["publicSwitch"] = False
        res, _ = self.public("desk", yes=False)
        self.assertIn("can't be published here yet", res["remoteDesktop"])
        self.assertNotIn("--off", res["remoteDesktop"])
        res, _ = self.connect("desk")
        self.assertIn("can't be published here yet", res["remoteDesktop"])
        self.assertNotIn("--off", res["remoteDesktop"])

    # --- what turning it off gives up ---

    def test_off_says_its_own_address_is_let_go(self):
        _, problem = self.public("web", off=True, yes=False)
        self.assertIn("203.0.113.34 is let go", problem.next)
        self.assertIn("another account after a day", problem.next)
        res, _ = self.public("web", off=True)
        self.assertIn("203.0.113.34 is let go", res["note"])

    def test_off_on_a_shared_address_says_new_numbers_and_mirrored_groups(self):
        self.fake.workspace["spec"]["workloads"][0]["vm"].pop("publicAddress")
        self.fake.workspace["spec"]["workloads"][0]["vm"]["portGroups"] = [
            {"name": "stream", "mirrored": True, "count": 3, "ports": [{"port": 30100}]}]
        _, problem = self.public("web", off=True, yes=False)
        self.assertIn("new numbers", problem.next)
        self.assertIn("public_ports_taken", problem.next)
        self.assertNotIn("let go", problem.next)
        res, _ = self.public("web", off=True)
        self.assertTrue(res["note"].startswith("Turned on again"))
        self.assertIn("public_ports_taken", res["note"])

    # --- port groups on a dedicated address ---

    def test_connect_gives_a_shifted_group_its_real_numbers_on_a_dedicated_address(self):
        self.fake.workspace["spec"]["workloads"][0]["vm"]["portGroups"] = [
            {"name": "web", "offset": 30000, "ports": [{"port": 8080, "tcp": True}]}]
        res, _ = self.connect("web")
        (group,) = res["portGroups"]
        self.assertEqual(group["offset"], 0)
        self.assertEqual(group["ports"][0]["published"], 8080)
        self.assertEqual(group["ports"][0]["address"], "203.0.113.34:8080")

    def test_connect_keeps_the_offset_on_a_shared_address(self):
        self.fake.workspace["spec"]["workloads"][0]["vm"].pop("publicAddress")
        self.fake.workspace["spec"]["workloads"][0]["vm"]["portGroups"] = [
            {"name": "web", "offset": 30000, "ports": [{"port": 8080, "tcp": True}]}]
        self.fake.status["workloads"][0]["addresses"]["public"].update(
            {"host": "192.0.2.1", "mode": "shared", "ssh": {"port": 30022}})
        res, _ = self.connect("web")
        (group,) = res["portGroups"]
        self.assertEqual(group["ports"][0]["address"], "192.0.2.1:38080")

    # --- refusals ---

    def test_each_refusal_keeps_the_apis_words_and_never_retries(self):
        for code, (status, words) in REFUSALS.items():
            p = llc.http_problem(status, {"error": words, "code": code})
            self.assertEqual((p.status, p.message, p.refusal), (status, words, code), code)
            self.assertNotIn("retry", p.next, code)
            self.assertNotIn("try again", p.next, code)
            if code != "public_address_given":
                self.assertEqual(p.code, llc.EXIT_USER, code)
                self.assertIn("never send it again unchanged", p.next, code)
                self.assertIn("tell the user", p.next, code)

    def test_ports_taken_asks_for_other_numbers_or_a_dynamic_group(self):
        p = llc.http_problem(409, {"error": REFUSALS["public_ports_taken"][1], "code": "public_ports_taken"})
        self.assertIn("other numbers", p.next)
        self.assertIn("Dynamic group", p.next)

    def test_a_code_on_another_status_is_the_generic_answer(self):
        p = llc.http_problem(422, {"error": "x", "code": "public_address_cap"})
        self.assertIn("do not retry unchanged", p.next)


if __name__ == "__main__":
    unittest.main()
