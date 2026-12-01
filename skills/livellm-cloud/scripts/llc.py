#!/usr/bin/env python3
"""Talk to LiveLLM Cloud: sign in, list and create resources, connect to them.

Only the Python standard library. Every command prints JSON on stdout. Errors
print JSON on stderr with a "next" field saying what to do, and set an exit
code: 2 the user must act, 3 not ready yet, 4 busy, 1 anything else.

    llc.py login [--wait] | logout | whoami | ssh-keys | logs <id>
    llc.py ls [--type TYPE]
    llc.py hosts                               (where resources can run: ids, regions, free room)
    llc.py cores                               (dedicated cores: the clock speeds there are, their CPU model, what fits)
    llc.py devices                             (the USB devices a machine can be given: a controller, one device)
    llc.py node-ports                          (the port range for port groups, and this workspace's numbers in use)
    llc.py create TYPE --json FILE --yes
    llc.py create browser --json FILE --engine chrome|camoufox --yes
    llc.py create apps --json FILE --yes       (several apps and their databases, linked)
    llc.py create apps --json FILE --join APP --yes   (add services to an existing app)
    llc.py wait ID [--timeout 600]
    llc.py connect ID [--tool cdp|view|api|computer]
                   [--screen-width PX] [--format png|jpeg] [--env]
    llc.py exec ID "COMMAND" [--session S] [--timeout N]
    llc.py share ID [--control] [--for 1h|24h|7d] | shares ID
    llc.py unshare ID SHARE_ID | release ID
    llc.py build ID [--wait] [--timeout 1800] | builds ID | deploy ID BUILD --yes | progress ID
    llc.py restart ID --yes
    llc.py backups ID | backup ID [--clean] [--name N]
    llc.py restore ID BACKUP --as NEW --password-env VAR [--at TIME]
                   [--host H | --region R] --yes           (a database: into a new one)
    llc.py restore ID BACKUP --yes                         (a machine: in place, stopped)
    llc.py stop ID --yes | start ID | set ID --json CHANGES --yes
    llc.py reach ID                            (who reaches it inside the workspace; ID or a Composable App's name)
    llc.py reach ID (--from a,b | --from '*' | --none | --add X | --remove X) --yes   (not a database)
    llc.py link ID DB [DB...] [--remove] --yes (an app, machine or Desktop App reaches a database or an object storage; no variables)
    llc.py browser-api create NAME (--browsers a,b | --all) [--remote ID=WSS]
                   [--host H | --region R] [--dedicated-cores] --yes
    llc.py browser-api show NAME | (add | remove) NAME BROWSER --yes
    llc.py locales                             (languages and time zones a browser takes)
    llc.py engines                             (browser engines offered: Chrome, Camoufox)
    llc.py proxy show ID | proxy rotate ID [--to NAME] --yes | proxy set ID --json FILE --yes
    llc.py proxy clear ID --yes | proxy remove ID --yes      (clear: go direct; remove: restarts)
    llc.py profile show ID | profile snapshot ID [--name N] --yes
    llc.py profile restore|rm ID --snapshot S [--keep-current] --yes
    llc.py profile export ID --out FILE [--snapshot S] [--password-env VAR] --yes
    llc.py profile import ID --file FILE [--password-env VAR] [--force] --yes
    llc.py profile copy ID --from BROWSER [--snapshot S] --yes
    llc.py cookies ID --json FILE --yes
    llc.py templates | template show T | template save NAME --from ID [--description D]
    llc.py template use T NEW [--secret PATH=VALUE] [--secret-env PATH=VAR] [--json FILE]
                   [--host H | --region R | --automatic] --yes
    llc.py template rm T --yes
    llc.py activity [--actor you|platform|all] [--object ID] [--limit N] [--before EVENT]
    llc.py monitoring [ID] [--range 15m|1h|6h|24h|7d]
    llc.py gpu-driver ID                       (a machine's NVIDIA driver: working, installing, restart-needed, failed…)
    llc.py gpu-driver-install ID --yes         (put the driver program on a machine made before it, or try again)
    llc.py screen-server ID                    (a Windows machine's screen server: working, installing, failed, none)
    llc.py screen-server-install ID --yes      (put the screen server on a Windows machine made before it, or try again)
    llc.py alerts ID                           (a resource's alert settings: which alerts, at what level)
    llc.py alerts-set ID [--down usual|off] [--cpu usual|off|N] [--memory usual|off|N]
                   [--disk usual|off|N] [--gpu usual|off] --yes   (an owner's; N a percent, 50-99)
    llc.py gpu-models [--from HOUR --to HOUR] [--use machine|apps]   (prices an hour, free GPUs)
    llc.py gpus                                (the workspace's GPU rentals)
    llc.py gpu-fit (--model M --use U | --cards M=N,... --use U | --json CLUSTERS)
                   [--host H | --region R] [--start HOUR --end HOUR]          (what fits; rents nothing)
    llc.py gpu-rent (same choice) [--machine M | --apps a,b] --yes            (costs money: ask first)
    llc.py gpu-extend ID --end HOUR --yes | gpu-use ID machine|apps --yes
    llc.py gpu-release ID [--confirm-charge] --yes | gpu-remove-card ID CARD [--confirm-charge] --yes
    llc.py rm ID [--with-databases] [--force] --yes

Sign-in is stored in ~/.config/livellm/credentials.json, readable only by you.
`login` prints a link and returns; run it again once the user has pressed Allow
(a sign-in started and not finished waits in credentials.pending.json).
Set LIVELLM_API_KEY instead for runs with nobody present, and LIVELLM_API_URL
to point at a self-hosted LiveLLM.
"""

import argparse
import base64
import contextlib
import http.client
import io
import json
import os
import random
import select
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = os.environ.get("LIVELLM_API_URL", "https://api.live-llm.com").rstrip("/")
API_KEY = os.environ.get("LIVELLM_API_KEY", "").strip()
CREDENTIALS = Path(os.environ.get("LIVELLM_CREDENTIALS", Path.home() / ".config" / "livellm" / "credentials.json"))
CLIENT_NAME = os.environ.get("LIVELLM_CLIENT_NAME", "").strip()
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
TIMEOUT = 30
LOGIN_WAIT = 60  # seconds a second `login` waits for Allow before it says it is still waiting
POLL_UNIT = 1.0  # one second of the server's poll interval

EXIT_USER, EXIT_NOT_READY, EXIT_BUSY, EXIT_OTHER = 2, 3, 4, 1


class Problem(Exception):
    def __init__(self, message, nxt, code=EXIT_OTHER, status=None, oauth=None):
        super().__init__(message)
        self.message, self.next, self.code, self.status = message, nxt, code, status
        self.oauth = oauth  # the OAuth error code of a sign-in endpoint's refusal
        self.refusal = ""  # the API's code for this refusal (code above is the exit code)
        self.missing = []  # a create from a template: the secrets it still needs
        self.payload = {}  # the API's answer, for a command that words it again with what it knows
        self.retry_after = None  # a 429's Retry-After header, as sent


def out(value):
    json.dump(value, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


RETRY_TRIES = 4  # more sends of a request LiveLLM's request limits refused (429 rate_limited)
RETRY_MAX_WAIT = 60  # seconds: a longer Retry-After is passed on as the refusal at once


def retry_wait(header, attempt):
    """Seconds to wait before attempt (1, 2, ...) after a 429 rate_limited:
    Retry-After's (1, then doubling, when it has none), plus up to a quarter
    more of jitter; None when it is past RETRY_MAX_WAIT."""
    wait = float(2 ** (attempt - 1))
    try:
        wait = float(int(str(header).strip()))
    except (TypeError, ValueError):
        pass
    if wait > RETRY_MAX_WAIT:
        return None
    wait = max(wait, 0.2)
    return wait + random.uniform(0, wait / 4)


def request(method, path, body=None, token=None, form=False, timeout=TIMEOUT):
    """One API call. Returns the decoded body, or raises Problem. Too many
    requests (429 rate_limited) waits as long as Retry-After says and sends it
    again, a few times; any other 429 (a counter) is the refusal at once."""
    for attempt in range(1, RETRY_TRIES + 2):
        try:
            return _request_once(method, path, body, token, form, timeout)
        except Problem as p:
            if p.status != 429 or p.refusal != "rate_limited" or attempt > RETRY_TRIES:
                raise
            wait = retry_wait(p.retry_after, attempt)
            if wait is None:
                raise
            if wait >= 5:
                print(f"LiveLLM: too many requests; trying again in {round(wait)}s", file=sys.stderr)
            SLEEP(wait)


SLEEP = time.sleep  # tests replace it


def _request_once(method, path, body=None, token=None, form=False, timeout=TIMEOUT):
    url = path if path.startswith("http") else API + path
    data, headers = None, {"accept": "application/json"}
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            headers["content-type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["content-type"] = "application/json"
    if token:
        headers["authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
            text = r.read().decode()
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as e:
        try:
            text = e.read().decode(errors="replace")
        finally:
            e.close()
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"error": text.strip()[:200] or e.reason}
        p = http_problem(e.code, payload if isinstance(payload, dict) else {"error": str(payload)})
        p.retry_after = e.headers.get("Retry-After") if e.headers else None
        raise p from None
    except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException, OSError) as e:
        raise unreachable(e) from None


def unreachable(e):
    reason = getattr(e, "reason", e)
    return Problem(f"cannot reach LiveLLM at {API}: {reason}",
                   "check the network, or LIVELLM_API_URL for a self-hosted LiveLLM")


def http_problem(status, payload):
    p = status_problem(status, payload)
    p.oauth = payload.get("error")
    p.refusal = payload.get("code") if isinstance(payload.get("code"), str) else ""
    missing = payload.get("missing")
    p.missing = missing if isinstance(missing, list) else []
    p.payload = payload
    return p


def status_problem(status, payload):
    message = payload.get("error_description") or payload.get("error") or f"HTTP {status}"
    code = payload.get("code") if isinstance(payload.get("code"), str) else ""
    # Refusals known by their code come first: an exact code wins over words
    # in the message (an organization's name, in organization_billing's, is
    # any text its owners chose).
    if status == 403 and code in WHO_ONLY:
        return Problem(message, WHO_ONLY[code], EXIT_USER, status)
    if status == 409 and code == "organization_billing":
        return Problem(message, ORGANIZATION_BILLING_NEXT, EXIT_USER, status)
    if status == 402 and code == "organization_share":
        return Problem(message, ORGANIZATION_SHARE_NEXT, EXIT_USER, status)
    if code in BILLING and status == BILLING_STATUS.get(code, 402):
        return Problem(message, BILLING[code], EXIT_USER, status)
    if code in PRIVATE_ADDRESS and status == PRIVATE_ADDRESS[code][0]:
        _, exit_code, next_step = PRIVATE_ADDRESS[code]
        return Problem(message, next_step, exit_code, status)
    if code in PUBLIC_ADDRESS and status == PUBLIC_ADDRESS[code][0]:
        _, exit_code, next_step = PUBLIC_ADDRESS[code]
        return Problem(message, next_step, exit_code, status)
    gpu = gpu_code_problem(status, code, message)
    if gpu:
        return gpu
    inside = inside_problem(status, code, message)
    if inside:
        return inside
    browser = browser_problem(status, code, message)
    if browser:
        return browser
    storage = object_storage_problem(status, message)
    if storage:
        return storage
    machine = cores_problem(status, code, message, payload)
    if machine:
        return machine
    machine = machine_problem(status, message, code)
    if machine:
        return machine
    if status == 504 and code == "machine_unreachable":
        return Problem(message, UNREACHABLE_NEXT, EXIT_USER, status)
    if status == 429 and code == "rate_limited":
        return Problem(message, "too many requests at once: wait a minute, then run fewer commands at a time", EXIT_BUSY, status)
    if status == 401:
        return Problem(message, "run: llc.py login, give the user the link it prints, and run login again once they press Allow", EXIT_USER, status)
    if status == 402:
        return Problem(message, "the plan is full: show the user their usage and stop; the user turns on pay as you go or "
                       "chooses a bigger plan on the console's Billing page; never delete to make room", EXIT_USER, status)
    if status == 403:
        return Problem(message, "tell the user which permission this needs; they can turn it on for this agent on the console's Agents page "
                       "(for an API key, on the Keys page)", EXIT_USER, status)
    if status == 404:
        return Problem(message, "run: llc.py ls, the id is probably wrong", EXIT_OTHER, status)
    if status == 409 and "location can't change" in message:
        return Problem(message, "its first start never finished, so moving it can't help and retrying won't either: "
                       "ask the user before deleting it and creating it again (a restore can be run again from the same backup)",
                       EXIT_USER, status)
    if status == 409:
        return Problem(message, "if another agent holds the machine, wait until the time the message names or use another; "
                       "otherwise the resource is mid-change: wait a few seconds and retry once", EXIT_BUSY, status)
    if status == 422 and DB_REACH in message:
        return Problem(message, "leave reachableFrom out for a database; link it from what uses it instead: "
                       "llc.py link APP DB --yes, once the user agreed (SKILL.md rule 11)", EXIT_OTHER, status)
    if status == 422:
        return Problem(message, "fix the field the message names; do not retry unchanged", EXIT_OTHER, status)
    if status >= 500:
        return Problem(message, "platform trouble: retry twice with a pause, then tell the user", EXIT_OTHER, status)
    return Problem(message, "check the request", EXIT_OTHER, status)


# What to do about a 403 that says who may do this (a workspace's owners, or
# whoever made it), that the person behind the key or agent left, or that
# LiveLLM support's own key or agent is in a customer's workspace: nothing the
# agent or its permissions can change, so the generic 403 advice would send
# the user to a permission that can't help.
WHO_ONLY = {
    "owners_only": "only the workspace's owners can do this: tell the user, and stop",
    "own_only": "only whoever made it can change it: tell the user, and stop",
    "credential_no_access": "the person who made this key or allowed this agent no longer has access to the workspace: "
                            "tell the user, and stop",
    "support_credentials": "LiveLLM support can't act through a key or an agent in a customer's workspace: tell the user, "
                           "and stop",
}

# A billing refusal, by its code: pay as you go off (on Free, which includes no
# resources, everything is pay as you go) or past its monthly limit, a card
# missing, a payment overdue (all 402), or pay as you go not open to the
# account yet (403). Pay as you go costs the user money, and only a person adds
# a card, pays or raises the limit, on the console's Billing page: the agent
# asks and stops. A payment's own link is never followed.
BILLING = {
    "payg_off": "the plan has no room for this and pay as you go is off (Free includes no resources): show the user their "
                "usage and stop; ask them to turn on pay as you go, or choose a bigger plan, on the console's Billing page; "
                "it costs them money, so they decide; never delete to make room",
    "payg_limit": "this would take pay as you go past the account's monthly limit: show the user their usage and stop; only "
                  "they can raise the limit, on the console's Billing page; never delete to make room",
    "card_required": "pay as you go and paid plans need a card on file: ask the user to add one on the console's Billing page "
                     "(Add a card) and wait until they say it is done; never ask for card details",
    "payment_overdue": "a payment failed, so nothing can be added until it is paid (what runs keeps running): tell the user to "
                       "pay the open invoice on the console's Billing page, and stop; never pay it or open a payment link yourself",
    "payg_not_offered": "pay as you go and paid plans aren't open to this account yet: tell the user, and stop; LiveLLM opens "
                        "them for an account and no permission changes it, so until then only what fits the plan can be added",
}

# Each billing code on its own status: 402, except pay as you go not open (403).
BILLING_STATUS = {"payg_not_offered": 403}

# A 402 organization_share: an organization's workspace is using its share of
# the organization's plan. Only an owner of the organization gives it more,
# under Organization → Billing; the Billing page's pay as you go and plans are
# refused there for anyone (409 organization_billing), so they aren't named.
ORGANIZATION_SHARE_NEXT = ("the plan is full (the workspace is using its share of the organization): show the user their "
                           "usage and stop; an owner of the organization can give the workspace more under Organization → "
                           "Billing; never delete to make room")

# A 409 organization_billing: the plan of an organization's workspace is the
# organization's, changed by its owners in the console.
ORGANIZATION_BILLING_NEXT = ("this workspace's plan is managed by its organization: tell the user an owner changes it in the "
                             "console, and stop")

NETWORK_NEXT = ("letting one resource reach another inside the workspace needs the Network permission: ask the user, "
                "saying what would reach what and why; a person turns on Network for this key on the Keys page, or for this "
                "agent on the Agents page, or adds it to the Allowed list (or links the database) in the console. Never work around "
                "it, a public address included")

# A LiveLLM from before inside access refuses reachableFrom as a field no
# resource has (422): there, everything in a workspace already reaches everything.
NO_INSIDE_NEXT = ("this LiveLLM has no inside access yet: every resource in the workspace already reaches every other, "
                  "so there is nothing to open: tell the user (a set with other changes can go again without reachableFrom)")

# The API's words when reachableFrom is sent for a database (422).
DB_REACH = "a database is reached only by what links it"


def inside_problem(status, code, message):
    """A refusal to let one resource reach another (the Network permission),
    known by its code or, when the answer carries none, by its words; None for
    any other answer."""
    low = message.lower()
    if status == 403 and (code == "network_permission" or "turn on network" in low or "network permission" in low):
        return Problem(message, NETWORK_NEXT, EXIT_USER, status)
    if status == 422 and "unknown field" in low and "reachablefrom" in low:
        return Problem(message, NO_INSIDE_NEXT, EXIT_USER, status)
    return None


# What an object storage's link gives an app, and what a database's does.
S3_LINK_FIELDS = ("endpoint", "host", "port", "region", "bucket", "accessKey", "secretKey")
S3_ONLY_FIELDS = ("endpoint", "region", "bucket", "accesskey", "secretkey")
S3_PRESET = ("AWS_ENDPOINT_URL_S3: endpoint, AWS_ACCESS_KEY_ID: accessKey, AWS_SECRET_ACCESS_KEY: secretKey, "
             "AWS_REGION: region, S3_BUCKET: bucket")
NO_S3_BACKUPS = ("object storage has no backups (3 servers keep it running when a host is lost, they aren't a backup): "
                 "leave backup out, don't back it up "
                 "or restore it, and tell the user if they wanted backups (references/databases.md)")


S3_NEEDS_HOSTS = ("this LiveLLM has fewer than 3 hosts the workspace can use, so it can't run 3 servers: tell the user, and "
                  "make it with 1 server (instances 1, or left out) only if they agree; it can't be moved to 3 later")
S3_SERVERS_FIXED = ("an object storage's servers are fixed when it is made: keep its instances as they are. For the other "
                    "shape, ask the user, then make a new object storage under another name and copy the files over")


def object_storage_problem(status, message):
    """An object storage's refusals (engine s3), and a database's for an
    object storage's link fields, with what to do; None for any other answer.
    Known by the API's words."""
    low = message.lower()
    if status in (400, 409, 422) and "object storage has no backups" in low:
        return Problem(message, NO_S3_BACKUPS, EXIT_OTHER, status)
    # A running object storage's new secret key is stored after the save:
    # when that fails, the server and its apps keep the old key.
    if status == 502 and "new secret key wasn't stored" in low:
        return Problem(message, "the object storage still uses its old secret key: send the same set again with the new one "
                       "(the other changes are already in place); after two failures tell the user", EXIT_OTHER, status)
    # 3 servers (one on each of 3 hosts) and their shape, fixed when made.
    if status in (400, 409, 422):
        if "object storage of 3 servers needs 3 hosts" in low:
            return Problem(message, S3_NEEDS_HOSTS, EXIT_USER, status)
        if "object storage of 3 servers" in low and "can't be pinned to one host" in low:
            return Problem(message, "leave placement out (automatic) or choose a region: its 3 servers run on 3 hosts, "
                           "one on each", EXIT_OTHER, status)
        if "moving an object storage to 3 servers" in low or "can't go back to one server" in low:
            return Problem(message, S3_SERVERS_FIXED, EXIT_USER, status)
    if status != 422:
        return None
    # A LiveLLM from before object storage knows only postgres and redis.
    if "must be postgres or redis" in low and "s3" in low:
        return Problem(message, "this LiveLLM offers no object storage yet: tell the user, and don't make a database in its place "
                       "unless they ask", EXIT_USER, status)
    # A LiveLLM from before 3 servers runs object storage as one.
    if "object storage runs as one server" in low:
        return Problem(message, "this LiveLLM runs object storage as one server only: leave instances out (or 1), and tell "
                       "the user if they wanted 3", EXIT_OTHER, status)
    if "object storage runs version" in low:
        return Problem(message, 'leave version out (or "1"): object storage has one version', EXIT_OTHER, status)
    if "turning on the admin console needs the secret key" in low:
        return Problem(message, "send the secret key in the same set as adminConsole: true, with the access key llc.py ls shows "
                       'as username ({"storage": {"adminConsole": true, "credentials": {"username": ACCESS_KEY, "password": '
                       "SECRET_KEY}}}). One the platform made is known to no one: agree a new one with the user first. The save "
                       "restarts the object storage for a few seconds, even with the current key; after a new key, restart the "
                       "apps linked to it", EXIT_USER, status)
    if "turning on the admin console needs" in low:
        return Problem(message, "send the password in the same set as adminConsole: true "
                       '({"storage": {"adminConsole": true, "credentials": {"username": U, "password": P}}}, U the username '
                       "llc.py ls shows; leave username out when it shows none, as for Redis). One the platform made is known "
                       "to no one: agree a new one with the user first (apps linked to it need a restart to read a new one)",
                       EXIT_USER, status)
    if "an admin console signs in with the object storage's keys" in low:
        return Problem(message, "an object storage made with its apps gets keys nobody sees: leave adminConsole out, or send "
                       "credentials.password (a secret key you generate and show the user once) to have the console",
                       EXIT_OTHER, status)
    if "an object storage has no " in low:
        return Problem(message, "an object storage's link gives " + ", ".join(S3_LINK_FIELDS) + " (for example "
                       + S3_PRESET + "); fix the variables and send again", EXIT_OTHER, status)
    if " database has no " in low and any(f"has no {f}" in low for f in S3_ONLY_FIELDS):
        return Problem(message, "endpoint, region, bucket, accessKey and secretKey are an object storage's: link a "
                       "PostgreSQL database with host, port, database, username, password or url, a Redis one with "
                       "host, port, password or url", EXIT_OTHER, status)
    return None


def cores_word(n):
    """A count of cores as the console words it: "1 core", "6 cores"."""
    return "1 core" if n == 1 else f"{n} cores"


def cores_problem(status, code, message, payload, floor=1):
    """A machine's cores refused, by the API's code: too few dedicated cores
    of one clock speed free (409 core_speed_short, core_speeds_mixed) or a
    speed no server has (422 core_speed_unknown); or no server with room for
    a resource of any kind, a machine, an app, a database or a browser (409
    server_full); or a dedicated count the servers can't take, in pairs where
    their cores have 2 threads (422, known by the API's words, which name the
    counts that fit); or dedicated cores asked for more than one copy (422
    dedicated_one_copy); None for any other answer. The words are the API's own.
    Fewer cores, another count or mixed speeds changes what the user asked
    for, so they choose. The cores that fit are offered as cores_choice says."""
    if status == 409 and code in ("core_speed_short", "core_speeds_mixed"):
        return Problem(message, f"tell the user and ask which they want: {cores_choice(payload, floor)}; then send the "
                       "same create or set again with that change, never unchanged", EXIT_USER, status)
    if status == 422 and code == "core_speed_unknown":
        return Problem(message, "no server here has cores at that speed: llc.py cores lists the speeds there are; ask "
                       "the user for one, or leave coreSpeed out (any one speed)", EXIT_USER, status)
    if status == 409 and code == "server_full":
        return Problem(message, "no server has room for it: tell the user, and stop; a smaller size (fewer cores, "
                       "less memory, fewer copies) or another placement may fit if they want that; never delete to "
                       "make room", EXIT_USER, status)
    if status == 422 and (code == "cores_pairs" or DEDICATED_PAIRS in message.lower()):
        return Problem(message, PAIRS_NEXT, EXIT_USER, status)
    if status == 422 and code == "dedicated_one_copy":
        return Problem(message, ONE_COPY_NEXT, EXIT_USER, status)
    if status == 409 and code == "cores_short":
        return Problem(message, f"tell the user and ask which they want: {cores_short_choice(payload, floor)}; then send "
                       "the same create or set again with that change, never unchanged", EXIT_USER, status)
    return None


# Dedicated cores come in pairs on servers whose cores have 2 threads (in
# groups of as many as a core has): the API judges the count and names the
# ones that fit (422 cores_pairs, its words "Dedicated cores come in pairs on
# these servers: use 8 or 10."). Which one is the user's to choose: it
# changes what they asked for and what it costs.
DEDICATED_PAIRS = "dedicated cores come in "
PAIRS_NEXT = ("the count is the user's: ask which of the counts the message names they want, then send the same "
              "create or set with that count (cpus for a machine, cpu for any other kind); never pick one yourself, "
              "never send it unchanged")
# Dedicated cores work with one copy for now (422 dedicated_one_copy, "Dedicated
# cores work with one copy for now: use 1 copy, or shared cores."): an app of 2
# or more replicas, a database of 3 instances. Fewer copies or shared cores
# changes what the user asked for, so they choose.
ONE_COPY_NEXT = ("tell the user and ask which they want: 1 copy (replicas 1 for an app, instances 1 for a database) "
                 "with dedicated cores, or shared cores (\"dedicatedCores\": false) with the copies; then send the same "
                 "create or set with that change, never unchanged")


def cores_choice(payload, floor=1):
    """What the user chooses between after too few dedicated cores of one
    speed (409 core_speed_short, core_speeds_mixed): the cores that fit,
    offered only when there are some and at least the machine's floor
    (core_floor: a create, a set or a template that knows the kind gives it),
    never 0 and never fewer than the machine runs on; the cores asked for at
    mixed speeds; else another coreSpeed."""
    fit, asked = payload.get("fit"), payload.get("cores")
    fit = fit if isinstance(fit, int) and fit >= max(floor, 1) else 0
    count = cores_word(asked) if isinstance(asked, int) and asked > 0 else "the same cores"
    mixed = f'{count} at mixed speeds ("mixedSpeeds": true)'
    if fit:
        return f'{cores_word(fit)} of one speed ("cpus": {fit}), or {mixed}'
    return f"{mixed}, or another coreSpeed (llc.py cores lists what fits)"


def cores_short_choice(payload, floor=1):
    """What the user chooses between after too few whole cores free to
    dedicate on any server (409 cores_short, a resource of any kind): the
    dedicated cores that fit (cpus for a machine, cpu for any other kind),
    offered only when there are some and at least the machine's floor, never
    0; or shared cores. Mixed speeds don't help here: it is the count."""
    fit = payload.get("fit")
    fit = fit if isinstance(fit, int) and fit >= max(floor, 1) else 0
    shared = 'shared cores ("dedicatedCores": false)'
    if fit:
        return f'{cores_word(fit)} dedicated ("cpus": {fit} for a machine, "cpu": "{fit}" for any other kind), or {shared}'
    return f"{shared}, or to wait until dedicated cores are free"


# The fewest cores a machine runs on, by kind, as the API holds them (a
# size under it is refused): a desktop machine and Windows 11 (the edition a
# vm-windows gets when it names none) 2; a server and Windows Server 1, the
# least any machine has.
DESKTOP_CORE_FLOOR = 2


def core_floor(typ, vm):
    """The fewest cores a machine of type typ, with its settings vm (a create's
    flat body, a set's stored vm block), runs on; an unknown kind gets the
    most any machine needs, so nothing below a floor is ever offered."""
    if typ is None:
        return DESKTOP_CORE_FLOOR
    edition = (vm.get("windowsEdition") if isinstance(vm, dict) else None) or "desktop"
    if typ == "vm-ubuntu-desktop" or (typ == "vm-windows" and edition != "server"):
        return DESKTOP_CORE_FLOOR
    return 1


def with_core_floor(p, floor):
    """A cores refusal (409 core_speed_short, core_speeds_mixed) worded again
    with the machine's floor: fewer cores than it runs on are not offered.
    Any other problem is returned as it is."""
    if p.refusal in ("core_speed_short", "core_speeds_mixed", "cores_short") and floor > 1:
        again = cores_problem(p.status, p.refusal, p.message, p.payload, floor)
        if again:
            p.next = again.next
    return p


# The refusals of a machine's cores, which name the machine (cores_short
# names a resource of any kind).
CORES_CODES = ("core_speed_short", "core_speeds_mixed", "core_speed_unknown", "cores_short")


def for_another_machine(p, machine):
    """A cores refusal (CORES_CODES) that names another machine than the one
    a create or a set sent (machine; the API names it trimmed) worded again:
    cpus, mixedSpeeds or coreSpeed in what was sent would change that one,
    not the machine named, so none is offered (as the console and the CLI).
    True when it was; any other problem is left as it is."""
    named = p.payload.get("workload") if p.refusal in CORES_CODES else None
    named = named.strip() if isinstance(named, str) else ""
    sent = machine.strip() if isinstance(machine, str) else ""
    if not named or not sent or named == sent:
        return False
    other = "another resource" if p.refusal == "cores_short" else "another machine"
    p.next = (f"this is about {named}, {other}, not {sent}: no change to what you sent helps; tell the user, "
              "and stop; never send it again unchanged")
    return True


def template_cores(p, t, new_id):
    """A create from the machine template t refused for the new machine's
    cores (CORES_CODES) worded again: a create from a template takes no
    cpus, coreSpeed or mixedSpeeds, so the user's choice goes into the
    machine created directly from the template's settings, or, fewer cores
    or another coreSpeed, into a new template (a template never keeps mixed
    speeds). The cores that fit are offered no fewer than the template's
    kind runs on (core_floor). Any other problem, and a refusal that names
    another machine (for_another_machine), is left as it is."""
    kind = t.get("kind") if isinstance(t.get("kind"), str) else ""
    if not kind.startswith("vm-") or p.refusal not in CORES_CODES or for_another_machine(p, new_id):
        return p
    config = t.get("config") if isinstance(t.get("config"), dict) else {}
    new_id = new_id.strip() if isinstance(new_id, str) else new_id
    instead = ("a create from a template takes no cpus, coreSpeed or mixedSpeeds, so create the machine directly: "
               f'llc.py template show {t.get("id")} has its settings; send its "vm" settings flat, with "id": "{new_id}", '
               f'"credentials" and that change, as llc.py create {kind} --json FILE --yes; or, for fewer cores or another '
               "coreSpeed in the template itself (a template never keeps mixed speeds), save a new one from a machine "
               "that has them (llc.py template save) and remove this one once the user agrees; never send the same "
               "template use unchanged")
    if p.refusal == "core_speed_unknown":
        p.next = ("no server here has cores at that speed: llc.py cores lists the speeds there are; ask the user for "
                  "one, or none (any one speed, coreSpeed left out); " + instead)
    elif p.refusal == "cores_short":
        choice = cores_short_choice(p.payload, core_floor(kind, config.get("vm")))
        p.next = f"tell the user and ask which they want: {choice}; " + instead
    else:
        choice = cores_choice(p.payload, core_floor(kind, config.get("vm")))
        p.next = f"tell the user and ask which they want: {choice}; " + instead
    return p


# A machine's devices and port groups are refused in the API's words, with no
# code: a device this workspace isn't offered (403), one another machine has
# or no server has (409); a port group the platform can't publish (409, 422),
# past the most ports a machine publishes (422), or a LiveLLM without port
# groups (503).
DEVICE_NOT_OFFERED = "isn't offered to this workspace"
DEVICE_TAKEN = ("is in use by another machine", "no node of this cluster has one")
GROUP_UNPLACED = ("no free place on this cluster for group", "free ports in a row are left on this cluster",
                  "would be published at", "can't grow", "is held by something else now", "the cluster publishes ports in")
PORT_CAP = "a machine publishes at most"
# A Static group's named numbers: outside the cluster's port range (422), or
# held by something else (409); the same 409 code says "taken just now by
# another save", which goes once more as it was.
GROUP_OUTSIDE = "group_ports_outside_range"
GROUP_TAKEN = "group_ports_taken"
NO_PORT_GROUPS = "port groups aren't available on this install"


# A command or the terminal can't get onto a running machine over its network
# (504 machine_unreachable): the machine's own VPN or firewall likely routes or
# drops LiveLLM's access, which only the user can change inside it, so the same
# command again can't help. Its screen never goes through the machine's network.
UNREACHABLE_NEXT = ("LiveLLM can't reach this machine over its network: tell the user what the message says, offer "
                    "them its screen (llc.py share ID --control), which still works, and don't run the command again "
                    "until they say they changed the machine's VPN or firewall")


# A machine's private address refused, by its code: (status, exit, next). The
# address is asked when the machine is made and fixed for its life after, so
# no refusal is retried unchanged; one a deleted machine still holds is freed
# within a minute, the one case where the same create can go again.
PRIVATE_ADDRESS = {
    "private_network_not_offered": (422, EXIT_USER, (
        "this LiveLLM gives no private address here (or none to Windows machines): tell the user, and make the "
        "machine without one (privateAddress and privateNetwork left out) only if they agree")),
    "private_address_invalid": (422, EXIT_OTHER, (
        "a private address is one IPv4 address such as 172.16.0.12, and never goes with privateNetwork false (or "
        "--no-private-network): fix it, or leave it out for the next free one")),
    "private_address_outside": (422, EXIT_USER, (
        "that address isn't in the workspace's private range (llc.py whoami shows privateNetwork.range): ask the user "
        "for one inside it, or leave privateAddress out for the next free one")),
    "private_address_reserved": (422, EXIT_USER, (
        "the range's first ten addresses and its last are the network's own: ask the user for another, or leave "
        "privateAddress out for the next free one")),
    "private_address_taken": (409, EXIT_USER, (
        "another machine of the workspace has that address (llc.py ls shows each machine's privateAddress): ask the "
        "user for another, or leave privateAddress out for the next free one; never send it again unchanged")),
    "private_address_releasing": (409, EXIT_BUSY, (
        "a machine deleted just now still holds that address while it is freed: wait a minute and send the same "
        "create once more")),
    "private_address_fixed": (422, EXIT_USER, (
        "a machine's private address, and whether it has one, are set when it is made and never change: leave "
        "privateAddress and privateNetwork out of the change; another address means a new machine, only if the user "
        "asks for one")),
    "private_range_full": (409, EXIT_USER, (
        "the workspace's private range has no free address left: tell the user, and stop; make the machine without "
        "one (--no-private-network) only if they agree, and never delete a machine to free one")),
}

# A machine's public address refused, by its code: (status, exit, next). An
# address is shared with every workspace, and the switch is the cluster's, so
# no refusal is sent again unchanged and the agent never frees one itself.
PUBLIC_ADDRESS = {
    "public_switch_off": (409, EXIT_USER, (
        "this LiveLLM doesn't turn a machine's public address off yet: tell the user, and stop; never send it again "
        "unchanged. To keep outside networks out meanwhile, leave its allowCIDRs empty")),
    "public_address_none_left": (409, EXIT_USER, (
        "no public address is free here now, and nothing was changed: tell the user, and stop; never send it again "
        "unchanged (llc.py whoami shows publicAvailable)")),
    "public_address_cap": (409, EXIT_USER, (
        "the account holds every public address it may: tell the user, and stop; never send it again unchanged, and "
        "never turn another machine's off to free one unless the user asks")),
    "public_ports_taken": (409, EXIT_USER, (
        "a mirrored port group's numbers were taken while the public address was off: tell the user, and ask for "
        "other numbers (llc.py node-ports) or a Dynamic group (count, no ports); never send it again unchanged")),
    "public_address_given": (422, EXIT_OTHER, (
        "public addresses and public port numbers are LiveLLM's to pick: leave publicAddress (a machine's or an "
        "app's) and publicPort out of the file")),
}

# A GPU refusal, by its code and status: from the GPU commands, and from a
# create, set or start of a machine, an app or a Desktop App that names a
# rented GPU in its `gpu`. Each code is the API's own; the advice never retries
# a rental blindly, since renting costs the user money.
GPU_CODES = {
    "gpu_none_free": (409, EXIT_USER, (
        "no free GPU of that model for those hours: llc.py gpu-models (with --from and --to for later hours) or "
        "llc.py gpu-fit shows what is free; ask the user for another model, other hours or fewer GPUs; never send it "
        "again unchanged")),
    "gpu_in_use": (409, EXIT_USER, (
        "something uses the GPU (the message, and usedBy, name it): ask the user before taking it off; stop that "
        "machine or those apps, or set their gpu to \"\", then try again")),
    "gpu_change_too_soon": (409, EXIT_BUSY, (
        "a GPU's use changes at most once an hour: wait until the time the message names (at), then try again once")),
    "gpu_unavailable": (409, EXIT_BUSY, (
        "the GPU's server isn't answering: wait a few minutes and try once more, then tell the user")),
    "gpu_ended": (409, EXIT_USER, (
        "that rental has ended (llc.py gpus shows it): tell the user; rent again only if they ask, after saying the "
        "price")),
    "billing_pending": (409, EXIT_USER, (
        "the organization isn't paid for yet: tell the user an owner pays for it in the console, and stop")),
    "update_open": (409, EXIT_BUSY, "LiveLLM is being updated: wait a few minutes and try once more"),
    "gpu_clusters_off": (422, EXIT_USER, (
        "only one GPU per cluster here: tell the user; ask for one GPU, or several clusters of one GPU each, only if "
        "they agree")),
    "gpu_per_card": (422, EXIT_USER, (
        "two GPUs of one model for one machine need a server that can tell them apart, and none here can: ask the "
        "user for one GPU of that model, or GPUs for apps")),
    "gpu_span": (422, EXIT_OTHER, (
        "use whole UTC hours such as 2026-11-20T14:00:00Z: at least 1 hour, at most 30 days, starting within 90 days "
        "(an extension: a later whole hour); fix it, never retry unchanged")),
    "gpu_booking_cap": (422, EXIT_USER, (
        "the account has 168 booked hours ahead already: tell the user; a booking that ends frees its hours")),
    "gpu_model": (422, EXIT_OTHER, "no such GPU model here: llc.py gpu-models lists them; fix --model or --cards"),
    "gpu_wrong_use": (422, EXIT_OTHER, (
        "a GPU rented for machines goes on one machine (its gpu), one rented for apps on apps and Desktop Apps; a "
        "booking's use changes only once it runs, and a use it has already is no change; llc.py gpus shows "
        "each rental's use")),
    "gpu_location": (422, EXIT_OTHER, (
        "no such server or region for this workspace: llc.py gpu-fit lists the ones it may use; fix --host or --region")),
    "gpu_too_many": (422, EXIT_OTHER, "at most 8 clusters of at most 8 GPUs each: ask for fewer"),
    "gpu_unknown": (422, EXIT_OTHER, "no such GPU rental (or GPU in it): llc.py gpus lists them; fix the id"),
    "gpu_last_card": (422, EXIT_USER, (
        "a cluster keeps at least one GPU: to stop all of them, release the rental (llc.py gpu-release) once the "
        "user agrees")),
    "gpu_pods": (422, EXIT_OTHER, "too many copies of the app for one GPU: fewer replicas, as the message says"),
    "gpu_server": (422, EXIT_OTHER, (
        "a machine with a GPU stays on its GPU's server: leave placement out of the change, or ask the user")),
}


def gpu_code_problem(status, code, message):
    """A GPU refusal known by its code, worded for what it means; None for any
    other answer. gpu_not_ready means three things, told by its words."""
    if code == "gpu_not_ready" and status == 409:
        low = message.lower()
        if "isn't working" in low:
            return Problem(message, "one GPU of the cluster isn't working, so its machine waits: tell the user; take it "
                           "off (llc.py gpu-remove-card ID CARD --yes, CARD from llc.py gpus) only if they agree, and the "
                           "machine runs on the rest", EXIT_USER, status)
        if "offered" in low:
            return Problem(message, "GPUs aren't offered on this LiveLLM: leave gpu out, and tell the user",
                           EXIT_USER, status)
        return Problem(message, "the GPU is getting ready (llc.py gpus shows its phase): wait a minute and try again",
                       EXIT_NOT_READY, status)
    if code == "gpu_not_a_device" and status == 422:
        return Problem(message, "a machine's GPU is its gpu field, never a device: take it out of devices, then give "
                       "the machine one of the workspace's GPUs with gpu (llc.py gpus lists them; where GPUs are "
                       "rented and none fits, ask the user before llc.py gpu-rent)", EXIT_USER, status)
    if code == "gpu_not_offered" and status in (403, 409):
        return Problem(message, "this GPU can't be rented here (a model with no price yet, or a workspace GPUs can't "
                       "be rented for): tell the user, and stop; llc.py gpu-models shows the models with a price",
                       EXIT_USER, status)
    if code in GPU_CODES and status == GPU_CODES[code][0]:
        _, exit_code, next_step = GPU_CODES[code]
        return Problem(message, next_step, exit_code, status)
    return None


# The fields a machine's private address is asked with: on a create only.
PRIVATE_FIELDS = ("privateNetwork", "privateAddress")
MACHINE_TYPES = ("vm-ubuntu", "vm-ubuntu-desktop", "vm-windows")


def machine_problem(status, message, code=""):
    """A machine's devices or port groups refused, known by the API's words
    or code, with what to do; None for any other answer. A device or a
    published port is shared with every workspace, so the agent never frees
    one: the user decides."""
    low = message.lower()
    if status == 409 and "taken just now by another save" in low:
        return Problem(message, "another save took that number at the same moment: retry once, the same change as "
                       "it was", EXIT_BUSY, status)
    if status == 422 and code == GROUP_OUTSIDE:
        return Problem(message, "a Static group's ports must be inside the port range the message names (llc.py "
                       "node-ports): tell the user, and ask for other numbers, or a Dynamic group (count, no ports)",
                       EXIT_USER, status)
    if status == 409 and code == GROUP_TAKEN:
        return Problem(message, "those numbers are in use: tell the user, and ask for other numbers (llc.py node-ports "
                       "lists this workspace's own), or a Dynamic group (count, no ports); never send it again "
                       "unchanged", EXIT_USER, status)
    if status == 403 and DEVICE_NOT_OFFERED in low:
        return Problem(message, "this device isn't offered to this workspace, and no permission changes that: tell the "
                       "user, and stop; llc.py devices lists the ones a machine here can have", EXIT_USER, status)
    if status == 409 and any(w in low for w in DEVICE_TAKEN):
        return Problem(message, "the device is taken: tell the user, and stop; llc.py devices shows how many are free and "
                       "which of this workspace's machines have one; never take it off another machine", EXIT_USER, status)
    if status in (409, 422) and any(w in low for w in GROUP_UNPLACED):
        return Problem(message, "the ports of this group can't be published as asked: tell the user what the message says, "
                       "and stop; a group removed and added again is published at new numbers, so only with their "
                       "agreement; never send it again unchanged", EXIT_USER, status)
    if status == 422 and PORT_CAP in low:
        return Problem(message, "a machine publishes no more ports than that, SSH and its groups included: ask the user "
                       "which to leave out", EXIT_USER, status)
    if status == 503 and NO_PORT_GROUPS in low:
        return Problem(message, "this LiveLLM can't publish port groups: leave portGroups out, and tell the user",
                       EXIT_USER, status)
    return None


def browser_problem(status, code, message):
    """A browser's proxy or profile refusal, with what to do about it; None
    for any other answer. A refusal is known by its code, or by the same word
    in the message when the answer carries no code."""
    low = message.lower()

    def said(token):
        return code == token or token in low

    if status == 403 and "profiles hold sign-ins" in low:
        return Problem(message, "this workspace keeps profiles to its own people: an export, an import or a copy by an agent or an "
                       "API key is refused unless the person behind it is one of the workspace's people, and no permission changes that: "
                       "tell the user, and stop",
                       EXIT_USER, status)
    if status == 409 and ("profiles are still starting" in low or "proxies are still starting" in low):
        return Problem(message, "the browser's helper is still starting: wait half a minute and run the same command again; "
                       "no restart is needed", EXIT_NOT_READY, status)
    if status == 409 and (said("needs_restart") or "restart this browser" in low):
        return Problem(message, "this browser needs one restart first: ask the user, then llc.py restart ID --yes "
                       "(its tabs close; the profile and its sign-ins are kept)", EXIT_USER, status)
    if status == 409 and (said("profile_newer") or "import anyway" in low) and "camoufox" in low:
        return Problem(message, "the profile comes from a newer Camoufox: ask the user, and only if they agree run the same import with --force",
                       EXIT_USER, status)
    if status == 409 and (said("profile_newer") or "import anyway" in low):
        return Problem(message, "the profile comes from a newer Chrome: ask the user, and only if they agree run the same import with --force",
                       EXIT_USER, status)
    if status == 409 and said("snapshot_key_changed"):
        return Problem(message, "this snapshot can't be restored any more, and retrying won't help: pick another one from llc.py profile show ID",
                       EXIT_OTHER, status)
    if status == 409 and (said("too_many_snapshots") or "most snapshots" in low):
        return Problem(message, "the browser keeps no more snapshots: show the user llc.py profile show ID and ask which one "
                       "to delete (llc.py profile rm ID --snapshot S --yes); never pick one yourself", EXIT_USER, status)
    if status == 409 and (said("nothing_to_rotate") or "nothing to rotate to" in low):
        return Problem(message, "one proxy without a change-IP address can't rotate: add a second proxy or its change-IP address (ask the user)",
                       EXIT_OTHER, status)
    if status == 429 and (said("change_ip_too_soon") or "too soon" in low):
        return Problem(message, "the mobile proxy's shortest time between IP changes hasn't passed: wait that long, then rotate again",
                       EXIT_BUSY, status)
    if status == 422 and (said("wrong_password") or "password doesn't open" in low
                          or said("password_required") or "password protected" in low):
        return Problem(message, "ask the user for this file's password, put it in an environment variable and pass --password-env VAR "
                       "(never on the command line); never guess one", EXIT_USER, status)
    # A browser's engine (Chrome or Camoufox): set when it is made, profiles
    # only between browsers of one engine. A Browser API has no engine: it
    # holds browsers of both.
    if status == 422 and (said("engine_unavailable") or "doesn't offer camoufox" in low):
        return Problem(message, "this LiveLLM makes no Camoufox browsers (llc.py engines lists what it offers): tell the user, "
                       "and make a Chrome browser only if they agree", EXIT_USER, status)
    # Known by the code or by naming a browser: a database's "engine can't
    # change" is a different refusal and keeps the plain answer.
    if status == 422 and (said("engine_fixed") or "browser's engine can't change" in low):
        return Problem(message, "a browser's engine is set when it is made: leave engine out of the change. For the other engine, "
                       "ask the user, then make a new browser and add this one's cookies to it (llc.py cookies)", EXIT_OTHER, status)
    if status == 422 and (said("extensions_unsupported") or "take no extensions" in low):
        return Problem(message, "Camoufox browsers take no extensions (an ad blocker is built in): leave extensions out, "
                       "or use a Chrome browser", EXIT_OTHER, status)
    # A profile copied from a browser of the other engine.
    if status == 422 and said("engine_mismatch"):
        return Problem(message, "a profile copies only between browsers of one engine: add the sign-ins as cookies instead "
                       "(llc.py cookies ID --json FILE --yes); llc.py ls names a Camoufox browser's engine, the rest are Chrome",
                       EXIT_OTHER, status)
    if status == 422 and (said("profile_engine") or "profiles move only between browsers of one engine" in low):
        return Problem(message, "profiles move only between browsers of one engine: add the sign-ins as cookies instead "
                       "(llc.py cookies ID --json FILE --yes); a cookie the browser can't take is counted in dropped",
                       EXIT_OTHER, status)
    # Worded by the browser's engine, so a Camoufox file into a Chrome browser
    # is refused this way too. A LiveLLM from before engines names neither
    # and keeps the plain answer.
    if status == 422 and (said("not_livellm_profile") or "only profiles exported from livellm" in low) \
            and ("camoufox" in low or "chrome" in low):
        engine = "Camoufox" if "camoufox" in low else "Chrome"
        return Problem(message, f"only files exported from a LiveLLM {engine} browser import into this one: for sign-ins from "
                       "another browser, or a browser of the other engine, add its cookies instead "
                       "(llc.py cookies ID --json FILE --yes)", EXIT_OTHER, status)
    if status == 507:
        return Problem(message, "the browser's storage is full: ask the user to grow it (llc.py set) or to pick a snapshot to delete",
                       EXIT_USER, status)
    if status == 413:
        return Problem(message, "the file is larger than LiveLLM takes: tell the user", EXIT_USER, status)
    return None


# --- sign-in -----------------------------------------------------------------


def read_credentials():
    try:
        return json.loads(CREDENTIALS.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def write_credentials(data):
    CREDENTIALS.parent.mkdir(parents=True, exist_ok=True)
    CREDENTIALS.touch(mode=0o600, exist_ok=True)
    os.chmod(CREDENTIALS, 0o600)
    CREDENTIALS.write_text(json.dumps(data, indent=2))


def client_name():
    if CLIENT_NAME:
        return CLIENT_NAME
    host = os.uname().nodename if hasattr(os, "uname") else "this computer"
    return f"An agent on {host}"


def token():
    """A usable access token: the API key if set, else the sign-in, renewed."""
    if API_KEY:
        return API_KEY
    creds = read_credentials().get(API, {})
    if not creds:
        raise Problem("not signed in", "run: llc.py login, give the user the link it prints, and run login again once they press Allow", EXIT_USER)
    if creds.get("expires_at", 0) - 60 > time.time():
        return creds["access_token"]
    if not creds.get("refresh_token"):
        raise Problem("sign-in expired", "run: llc.py login again", EXIT_USER)
    try:
        fresh = request("POST", "/v1/oauth/token",
                        {"grant_type": "refresh_token", "refresh_token": creds["refresh_token"]}, form=True)
    except Problem:
        raise Problem("sign-in expired or ended", "run: llc.py login, give the user the link it prints, and run login again once they press Allow", EXIT_USER) from None
    return save_tokens(fresh)["access_token"]


def save_tokens(payload):
    creds = read_credentials()
    entry = {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token", ""),
        "expires_at": time.time() + int(payload.get("expires_in", 3600)),
        "scope": payload.get("scope", ""),
        "workspace": payload.get("workspace", ""),
    }
    creds[API] = entry
    write_credentials(creds)
    return entry


def pending_path():
    """Next to the credentials: a sign-in started and not finished yet."""
    return CREDENTIALS.with_name(CREDENTIALS.stem + ".pending" + CREDENTIALS.suffix)


def read_pending():
    try:
        entry = json.loads(pending_path().read_text()).get(API)
    except (OSError, json.JSONDecodeError, AttributeError):
        return None
    return entry if isinstance(entry, dict) and entry.get("device_code") else None


def write_pending(entry):
    """Keep entry as this LiveLLM's pending sign-in, or forget it (None)."""
    path = pending_path()
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, json.JSONDecodeError):
        data = {}
    if entry is None:
        data.pop(API, None)
    else:
        data[API] = entry
    if not data:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    # The device code is a credential until it is used.
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    os.chmod(path, 0o600)
    path.write_text(json.dumps(data, indent=2))


def start_login(access):
    start = request("POST", "/v1/oauth/device/code",
                    {"client_name": client_name(), "scope": access}, form=True)
    entry = {
        "device_code": start["device_code"],
        "user_code": start["user_code"],
        "link": start["verification_uri_complete"],
        "interval": int(start.get("interval", 5)),
        "expires_at": int(time.time() + int(start.get("expires_in", 600))),
        "access": access,
    }
    write_pending(entry)
    return entry


def link_answer(pending, note=None):
    answer = {
        "signedIn": False,
        "link": pending["link"],
        "code": pending["user_code"],
        "expiresAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(pending["expires_at"])),
        "next": "give the user the link; once they press Allow, run: llc.py login",
    }
    if note:
        answer["note"] = note
    return answer


def poll_login(pending, until):
    """Ask about the pending sign-in until it is allowed or until runs out.

    Returns (tokens, None) once allowed, (None, reason) when the link can't be
    finished any more (it expired, was denied or was already used), and
    (None, None) while it is still waiting.
    """
    pending["interval"] = max(int(pending.get("interval") or 5), 1)
    polled = float(pending.get("polled_at") or 0)
    # The server asks for a pause between polls, the last run's included.
    nxt = polled + pending["interval"] * POLL_UNIT if polled else time.time()
    while True:
        delay = nxt - time.time()
        if delay > 0:
            if time.time() + delay > until:
                return None, None
            time.sleep(delay)
        try:
            return request("POST", "/v1/oauth/token",
                           {"grant_type": DEVICE_GRANT, "device_code": pending["device_code"]}, form=True), None
        except Problem as p:
            pending["polled_at"] = time.time()
            if p.oauth == "authorization_pending":
                pass
            elif p.oauth == "slow_down" or p.status == 429:
                pending["interval"] += 5
            elif p.oauth in ("expired_token", "access_denied", "invalid_grant"):
                return None, p.message
            else:
                raise
        write_pending(pending)
        nxt = time.time() + pending["interval"] * POLL_UNIT


def finish_login(tokens):
    entry = save_tokens(tokens)
    write_pending(None)
    out({"signedIn": True, "workspace": entry["workspace"], "access": entry["scope"]})


def login(args):
    """Two calls: the first prints the link and returns, the next finishes it."""
    if API_KEY:
        out({"signedIn": True, "with": "LIVELLM_API_KEY"})
        return
    pending = read_pending()
    # Without --access, login again finishes the pending sign-in whatever
    # access it asked for (the CLI shares this file); only an explicit,
    # different --access starts over.
    if args.access is None:
        args.access = (pending or {}).get("access") or "create"
    if pending and (float(pending.get("expires_at") or 0) <= time.time() or pending.get("access") != args.access):
        pending = None
    fresh = pending is None
    if fresh:
        pending = start_login(args.access)

    if args.wait:
        while True:
            sys.stderr.write(f"\nAsk the user to open {pending['link']} and click Allow"
                             f" (code {pending['user_code']}).\n\n")
            tokens, gone = poll_login(pending, float(pending["expires_at"]))
            if tokens:
                finish_login(tokens)
                return
            if gone and not fresh:
                pending, fresh = start_login(args.access), True
                continue
            write_pending(None)
            if gone:
                raise Problem(gone, "ask the user to open the link again, then run: llc.py login", EXIT_USER)
            raise Problem("the sign-in link expired", "run: llc.py login again and give the user the new link", EXIT_USER)

    if fresh:
        out(link_answer(pending))
        return
    tokens, gone = poll_login(pending, min(time.time() + LOGIN_WAIT, float(pending["expires_at"])))
    if tokens:
        finish_login(tokens)
        return
    if gone:
        out(link_answer(start_login(args.access),
                        f"the last link can't be used any more ({gone}); give the user this new one"))
        return
    raise Problem(f"still waiting: the user hasn't pressed Allow at {pending['link']} yet",
                  "still waiting — once the user has pressed Allow, run: llc.py login again", EXIT_NOT_READY)


def logout(_args):
    creds = read_credentials()
    entry = creds.pop(API, None)
    if entry and entry.get("refresh_token"):
        try:
            request("POST", "/v1/oauth/revoke", {"token": entry["refresh_token"]}, form=True)
        except Problem:
            pass
    write_credentials(creds)
    out({"signedOut": True})


# --- workspace ---------------------------------------------------------------


def whoami(_args):
    tok = token()
    workspace = request("GET", "/v1/workspace", token=tok)
    usage = {}
    try:
        usage = request("GET", "/v1/billing", token=tok)
    except Problem:
        pass
    out({
        "workspace": workspace.get("name"),
        "plan": workspace.get("plan"),
        "signedInWith": "api key" if API_KEY else "sign-in",
        "access": read_credentials().get(API, {}).get("scope", "full" if API_KEY else ""),
        "usage": usage.get("usage", usage) if isinstance(usage, dict) else {},
        # the range its machines' private addresses come from, and its gateway; left out where there is none
        **({"privateNetwork": workspace["privateNetwork"]} if workspace.get("privateNetwork") else {}),
        # machines' public addresses: whether one may be turned off here, what a new machine gets when its file
        # says nothing, and whether one can be turned on now; left out by a LiveLLM without the setting
        **{k: workspace[k] for k in PUBLIC_WORKSPACE if isinstance(workspace.get(k), bool)},
    })


def resources(tok):
    spec = request("GET", "/v1/workspace", token=tok).get("spec", {})
    status = {w["id"]: w for w in request("GET", "/v1/status", token=tok).get("workloads", [])}
    for w in spec.get("workloads", []):
        live = status.get(w["id"], {})
        yield {
            "id": w["id"],
            "type": w["type"],
            "state": live.get("phase", "unknown"),
            "ready": live.get("ready", False),
            "createdBy": (w.get("createdBy") or {}).get("name", "a person"),
            "endpoints": live.get("endpoints", []),
            "ssh": live.get("ssh", ""),
            # the database links of an app, a machine or a Desktop App as its settings hold them,
            # and the apps a database serves
            **({"databases": link_list(w)} if link_list(w) else {}),
            **({"usedBy": live["usedBy"]} if live.get("usedBy") else {}),
            # a running resource's cores as the API says them: its server's CPU model, shared or dedicated, and
            # for dedicated cores only the clock they got or mixed speeds with the words for it (shared: no clock)
            **({"cores": live["cores"]} if live.get("cores") else {}),
            # a Camoufox browser says so; a Chrome one carries no engine (a Browser API has none)
            **({"engine": "camoufox"} if (w.get("browser") or {}).get("engine") == "camoufox" else {}),
            # a database's engine: postgres (when its settings name none), redis, or s3 (object storage)
            **({"engine": (w.get("storage") or {}).get("engine") or "postgres"} if w.get("type") == "storage" else {}),
            # who else in the workspace may reach it, as its settings hold it
            **({"reachableFrom": w["reachableFrom"]} if "reachableFrom" in w else {}),
            # a machine's fixed private address, reached from the workspace's machines its reachableFrom lets in
            **({"privateAddress": private_address(w)} if private_address(w) else {}),
            # a machine's public address: on or off, and the address it answers on from outside
            **public_fields(w, live),
            # a database's login name, an object storage's access key (a password or secret key is never shown)
            **({"username": w["storage"]["credentials"]["username"]}
               if ((w.get("storage") or {}).get("credentials") or {}).get("username") else {}),
        }


def private_address(w):
    """A machine's private address as the workspace answers it, or ""."""
    vm = w.get("vm") if isinstance(w, dict) and str(w.get("type", "")).startswith("vm-") else None
    if not isinstance(vm, dict):
        return ""
    addr = vm.get("privateAddress") or (vm.get("network") or {}).get("address")
    return addr if isinstance(addr, str) else ""


def ls(args):
    items = [r for r in resources(token()) if not args.type or r["type"] == args.type]
    out({"resources": items})


ENGINE_TYPES = ("browser",)  # the types made with an engine


def with_engine(body, typ, engine):
    """The create body with --engine in it. Chrome is what a browser is when
    nothing says otherwise, so only camoufox is sent; a file that already
    names the other engine is refused rather than overridden."""
    if not engine:
        return body
    if typ not in ENGINE_TYPES:
        raise Problem(f"--engine is for a browser, not {typ}", "leave out --engine", EXIT_OTHER)
    said = body.get("engine") if isinstance(body, dict) else None
    if said and said != engine:
        raise Problem(f"the file says engine {said!r} and --engine says {engine!r}", "say it once", EXIT_OTHER)
    if engine == "camoufox":
        body = {**body, "engine": "camoufox"}
    return body


def stored_engine(wid, tok):
    """The engine a browser was made with, as LiveLLM keeps it: "camoufox",
    or "chrome" when it keeps none."""
    for w in request("GET", "/v1/workspace", token=tok).get("spec", {}).get("workloads", []):
        if w.get("id") == wid:
            return (w.get("browser") or {}).get("engine") or "chrome"
    return None


def with_private(body, typ, address, off):
    """The create body with --private-address or --no-private-network in it.
    Neither flag sends nothing (the machine gets an address wherever LiveLLM
    offers one); a file that already says otherwise is refused rather than
    overridden."""
    if not address and not off:
        return body
    flag = "--private-address" if address else "--no-private-network"
    if typ not in MACHINE_TYPES:
        raise Problem(f"{flag} is for a machine, not {typ}", f"leave out {flag}", EXIT_OTHER)
    if address and off:
        raise Problem("--private-address and --no-private-network are one or the other",
                      "leave --private-address out for the next free address, or pass --no-private-network for none",
                      EXIT_OTHER)
    if not isinstance(body, dict):
        raise Problem("the file should hold one machine's settings, a JSON object", "fix the file", EXIT_OTHER)
    said_net, said_addr = body.get("privateNetwork"), body.get("privateAddress")
    if off:
        if said_addr or said_net is True:
            raise Problem("the file asks for a private address and --no-private-network says none", "say it once",
                          EXIT_OTHER)
        return {**body, "privateNetwork": False}
    if said_net is False or (said_addr and said_addr != address):
        raise Problem(f"the file says {'privateNetwork false' if said_net is False else repr(said_addr)} "
                      f"and --private-address says {address!r}", "say it once", EXIT_OTHER)
    return {**body, "privateAddress": address}


def private_made(wid, body, tok):
    """The private address a new machine got, read back once; a LiveLLM that
    takes the create but gives no private address when one was asked says so
    instead of letting the machine pass for having it."""
    try:
        ws = request("GET", "/v1/workspace", token=tok)
    except Problem:
        return ""
    w = next((x for x in (ws.get("spec") or {}).get("workloads", []) if x.get("id") == wid), None)
    got = private_address(w or {})
    if not got and (body.get("privateAddress") or body.get("privateNetwork") is True) and not ws.get("privateNetwork"):
        raise Problem(f"this LiveLLM made {wid} without a private address: it offers none yet",
                      f"tell the user; {wid} exists and is yours, so delete it (llc.py rm {wid} --yes) only if they "
                      "want it gone", EXIT_USER)
    return got


# --- a machine's public address ----------------------------------------------

# What the workspace answers about machines' public addresses (LiveLLM API
# 0.97 and newer); a LiveLLM without the setting answers none of them.
PUBLIC_WORKSPACE = ("publicSwitch", "publicDefault", "publicAvailable")
OPEN_TO_ALL = ["0.0.0.0/0"]
# Why a machine has no address outside the workspace, when its settings say.
OFF_NOTE = ("Public: Off, so nothing outside the workspace connects; llc.py exec {wid} and its screen still work. To "
            "turn it on, with the user's agreement: llc.py public {wid} --on --allow NETWORKS --yes")
CLOSED_NOTE = ("no networks are let in (allowCIDRs is empty), so nothing outside the workspace connects; llc.py exec "
               "{wid} and its screen still work. To let some in, with the user's agreement: llc.py public {wid} --on "
               "--allow NETWORKS --yes")


def open_note(wid):
    return (f"Public is on with no networks named, so everyone may connect (allowCIDRs 0.0.0.0/0). Unless the user "
            f"asked for that, ask which networks may connect and set them: llc.py public {wid} --on --allow "
            "203.0.113.0/24 --yes")


# Machines whose desktop Remote Desktop serves: their 3389 is published from
# outside only when Public was turned on for them (stored true), never for one
# made before the switch that merely reads true.
DESKTOP_MACHINES = ("vm-ubuntu-desktop", "vm-windows")


def off_loss(vm):
    """What turning a machine's Public off gives up, for the user to hear
    before agreeing: its own address where it has one, else its port
    numbers; and a mirrored group's numbers."""
    vm = vm if isinstance(vm, dict) else {}
    if vm.get("publicAddress"):
        text = (f"its own address {vm['publicAddress']} is let go and may go to another account after a day; "
                "turned on again it may get another address, or none if none is free (public_address_none_left)")
    else:
        text = "turned on again, its ports get new numbers"
    if any(isinstance(g, dict) and g.get("mirrored") for g in vm.get("portGroups") or []):
        text += ("; a mirrored port group's numbers may be taken meanwhile, and turning it on is then refused "
                 "(public_ports_taken)")
    return text


def rdp_note(w, live, switch, unsure=False):
    """Why a desktop machine's Remote Desktop isn't published from outside
    although Public reads on: it was made before the switch, and only turning
    Public on (off, then on) publishes 3389. None when it is published, or
    when the status can't tell (unsure: say what to look for instead)."""
    if not isinstance(w, dict) or w.get("type") not in DESKTOP_MACHINES:
        return None
    vm = w.get("vm") if isinstance(w.get("vm"), dict) else {}
    if vm.get("public") is False:
        return None
    outside = (((live or {}).get("addresses") or {}).get("public") or {})
    if outside.get("rdp"):
        return None
    if not outside and not unsure:
        return None
    wid = w.get("id")
    if switch is False:
        fix = "it can't be published here yet: tell the user"
    elif switch is None:
        fix = (f"where llc.py whoami shows publicSwitch true, publish it with the user's agreement: llc.py public {wid} "
               f"--off --yes, then llc.py public {wid} --on --yes; tell them first that {off_loss(vm)}; else tell the "
               "user it can't be published here yet")
    else:
        fix = (f"to publish it, with the user's agreement: llc.py public {wid} --off --yes, then llc.py public {wid} "
               f"--on --yes; tell them first that {off_loss(vm)}")
    why = ("if Public was turned on in the last few minutes, its port may not be given yet: look again in a minute, "
           "and never turn it off and on again for this; else the machine was made before Public could be set")
    if outside:
        return f"Remote Desktop (3389) isn't published from outside. {why[0].upper() + why[1:]}; {fix}"
    return (f"if llc.py connect {wid} shows addresses.public with no rdp, Remote Desktop (3389) isn't published from "
            f"outside: {why}; {fix}")


def public_known(ws):
    return isinstance(ws, dict) and "publicSwitch" in ws


def public_unknown():
    return Problem("this LiveLLM has no public address setting yet",
                   "leave public out, and tell the user; it needs LiveLLM API 0.97 or newer", EXIT_USER)


def public_fields(w, live=None):
    """A machine's public address as ls and connect show it: public (on or
    off, when LiveLLM answers it) and publicAddress (its own address, else
    the one its status says it answers on from outside)."""
    if not isinstance(w, dict) or w.get("type") not in MACHINE_TYPES:
        return {}
    vm = w.get("vm") if isinstance(w.get("vm"), dict) else {}
    got = {}
    if isinstance(vm.get("public"), bool):
        got["public"] = vm["public"]
    outside = (((live or {}).get("addresses") or {}).get("public") or {})
    addr = vm.get("publicAddress") or outside.get("host")
    if isinstance(addr, str) and addr:
        got["publicAddress"] = addr
    return got


def turns_public_on_open(stored_vm, vm):
    """True when a change to a machine turns its public address on (it is
    off now) with no networks named in the change or kept: LiveLLM then lets
    everyone in (0.0.0.0/0)."""
    if not isinstance(vm, dict) or vm.get("public") is not True:
        return False
    stored_vm = stored_vm if isinstance(stored_vm, dict) else {}
    if stored_vm.get("public") is not False:
        return False  # on already: a machine stored without a value reads as on
    cidrs = vm["allowCIDRs"] if "allowCIDRs" in vm else stored_vm.get("allowCIDRs")
    return not cidrs


def with_public(body, typ, on, off):
    """The create body with --public or --no-public in it, sent flat beside
    the id. Neither flag sends nothing (the machine gets the workspace's
    default); a file that already says otherwise is refused rather than
    overridden."""
    if not on and not off:
        return body
    flag = "--public" if on else "--no-public"
    if typ not in MACHINE_TYPES:
        raise Problem(f"{flag} is for a machine, not {typ}", f"leave out {flag}", EXIT_OTHER)
    if on and off:
        raise Problem("--public and --no-public are one or the other", "pass one of them, or neither for the "
                      "workspace's default", EXIT_OTHER)
    if not isinstance(body, dict):
        raise Problem("the file should hold one machine's settings, a JSON object", "fix the file", EXIT_OTHER)
    said = body.get("public")
    if said is not None and said != bool(on):
        raise Problem(f"the file says public {json.dumps(said)} and {flag} says {json.dumps(bool(on))}", "say it once",
                      EXIT_OTHER)
    return {**body, "public": bool(on)}


def check_create_public(body, typ, tok):
    """A machine's create that names public: refused before sending where
    LiveLLM has no such setting (it would make the machine as it always
    does). publicAddress is LiveLLM's to pick, never the file's."""
    if typ not in MACHINE_TYPES or not isinstance(body, dict):
        return
    if "publicAddress" in body:
        raise Problem("a machine's public address is LiveLLM's to pick", "leave publicAddress out of the file",
                      EXIT_OTHER)
    if "public" in body and not public_known(request("GET", "/v1/workspace", token=tok)):
        raise public_unknown()


def create(args):
    body = json.loads(Path(args.json).read_text())
    body = with_engine(body, args.type, getattr(args, "engine", None))
    body = with_private(body, args.type, getattr(args, "private_address", None),
                        getattr(args, "no_private_network", False))
    body = with_public(body, args.type, getattr(args, "public", False), getattr(args, "no_public", False))
    reminder = None if args.type == "apps" else check_settings_proxy(body, args.json)
    check_body_reach(body, args.json, typ=args.type)
    check_body_links(body, args.type, args.json)
    if args.type == "apps":
        # several apps at once, all or nothing: a list of app settings, or
        # {"apps": [...], "databases": [...]} with the databases to make with them
        apps = body if isinstance(body, list) else body.get("apps") or []
        dbs = [] if isinstance(body, list) else body.get("databases") or []
        # --join (or "join" in the file): add them to an app already there;
        # they take its stack, and an app on its own gets one named after itself
        join = getattr(args, "join", None) or (None if isinstance(body, list) else body.get("join"))
        if not apps:
            raise Problem("the file should hold a list of apps, or {\"apps\": [...], \"databases\": [...]}", "fix the file", EXIT_OTHER)
        made = request("POST", "/v1/workloads", {"apps": apps, **({"databases": dbs} if dbs else {}), **({"join": join} if join else {})},
                       token=token())
        ids = made.get("created", [])
        answer = {"created": ids, "next": f"llc.py wait {ids[-1] if ids else '<id>'} then llc.py connect the app with a public port"}
        if made.get("databases"):
            answer["databases"] = made["databases"]
        out(answer)
        return
    tok = token()
    check_create_public(body, args.type, tok)
    try:
        request("POST", f"/v1/workloads/{urllib.parse.quote(args.type)}", body, token=tok)
    except Problem as p:
        if for_another_machine(p, body.get("id") if isinstance(body, dict) else None):
            raise
        raise with_core_floor(p, core_floor(args.type, body)) from None
    answer = {"created": body.get("id"), "type": args.type,
              "next": f"llc.py wait {body.get('id')} then llc.py connect {body.get('id')}"}
    if args.type in ENGINE_TYPES and isinstance(body, dict) and body.get("engine") == "camoufox":
        camoufox_made(body.get("id"), tok)
        answer["engine"] = "camoufox"
    if args.type in MACHINE_TYPES and isinstance(body, dict) and body.get("privateNetwork") is not False:
        got = private_made(body.get("id"), body, tok)
        if got:
            answer["privateAddress"] = got
    if args.type in MACHINE_TYPES and isinstance(body, dict) and isinstance(body.get("public"), bool):
        answer["public"] = body["public"]
        if body["public"] and not body.get("allowCIDRs"):
            answer["allowCIDRs"] = OPEN_TO_ALL
            answer["note"] = open_note(body.get("id"))
    if reminder:
        answer["delete"] = reminder
    out(answer)


def camoufox_made(wid, tok):
    """A LiveLLM that knows no engines takes the create and makes Chrome: say
    so instead of letting a Chrome browser pass for Camoufox."""
    got = stored_engine(wid, tok)
    if got is not None and got != "camoufox":
        raise Problem(f"this LiveLLM made {wid} with {got}, not Camoufox: it offers no engines yet",
                      f"tell the user; {wid} exists and is yours, so delete it (llc.py rm {wid} --yes) only if they want it gone",
                      EXIT_USER)


def wait(args):
    tok, deadline = token(), time.time() + args.timeout
    while time.time() < deadline:
        for r in resources(tok):
            if r["id"] != args.id:
                continue
            if r["ready"]:
                out({"id": r["id"], "state": r["state"], "ready": True})
                return
            break
        else:
            raise Problem(f"no resource {args.id}", "run: llc.py ls", EXIT_OTHER)
        time.sleep(5)
    events = request("GET", "/v1/status", token=tok).get("events", [])[:5]
    raise Problem(f"{args.id} is still not ready", "tell the user what the events say; do not guess", EXIT_NOT_READY)


def logs(args):
    """Recent log lines from a resource, with how its containers are doing."""
    info = request("GET", f"/v1/workloads/{urllib.parse.quote(args.id)}/observe?tailLines={int(args.lines)}", token=token())
    out({
        "id": args.id,
        "pods": [{
            "name": p.get("name"),
            "phase": p.get("phase"),
            "ready": p.get("ready"),
            "containers": [{
                "name": c.get("name"),
                "state": c.get("state"),
                "restarts": c.get("restartCount"),
                "cpu": c.get("cpu"),
                "memory": c.get("memory"),
                "logs": [f"{l.get('ts','')} {l.get('body','')}".strip() for l in (c.get("recentLogs") or [])],
            } for c in (p.get("containers") or [])],
        } for p in (info.get("pods") or [])],
    })


def ssh_keys(_args):
    """The workspace's SSH keys. Only the user can change them, in the console."""
    out(request("GET", "/v1/ssh-keys", token=token()))


# What `hosts` keeps of each host: where it is, how much room it has, and
# whether it takes new resources (a location is accepted only on a host that
# is ready and schedulable, in one of the workspace's host groups).
HOST_FIELDS = ("id", "region", "zone", "nodeGroup", "cpuFree", "memFreeGi", "gpuType", "gpuFree",
               "ready", "schedulable")


def hosts_view(answer):
    """The host list trimmed to what choosing a location needs; a field the
    platform leaves out stays out, and so does an empty host group (general)."""
    return {"hosts": [{k: h[k] for k in HOST_FIELDS if k in h and not (k == "nodeGroup" and not h[k])}
                      for h in (answer or {}).get("hosts") or [] if isinstance(h, dict)]}


def hosts(_args):
    """Where resources can run: each host's id, region and free room."""
    out(hosts_view(request("GET", "/v1/fleet/hosts", token=token())))


def cores(_args):
    """Dedicated cores: the clock speeds a machine may ask for (coreSpeed),
    the CPU model of the servers with each (model) and how many of each fit
    on one server (whole cores), as the platform answers. showSpeed false:
    the servers run at one speed, and there is none to choose."""
    try:
        answer = request("GET", "/v1/machine-cores", token=token())
    except Problem as p:
        if p.status != 404:
            raise
        raise Problem("this LiveLLM has no dedicated cores yet", "leave dedicatedCores, coreSpeed and mixedSpeeds out, "
                      "and tell the user if they wanted them", EXIT_USER, 404) from None
    out(answer)


def devices(_args):
    """The cluster's USB devices (a controller, one device) a machine of this
    workspace may be given ("devices"): how many the cluster has, how many are
    free, and this workspace's machines that have one, as the platform
    answers."""
    try:
        answer = request("GET", "/v1/machine-devices", token=token())
    except Problem as p:
        if p.status != 404:
            raise
        raise Problem("this LiveLLM gives machines no devices yet", "leave devices out, and tell the user if they "
                      "wanted one", EXIT_USER, 404) from None
    out(answer)


def node_ports(_args):
    """The port range a port group's numbers come from, and the numbers in it
    this workspace holds (with the machine and group). Other workspaces'
    numbers are never listed, so a number missing here may still be taken."""
    try:
        answer = request("GET", "/v1/node-ports", token=token())
    except Problem as p:
        if p.status != 404:
            raise
        raise Problem("this LiveLLM doesn't show its port range yet", "use a Dynamic group (count, no ports), and tell "
                      "the user if they wanted exact numbers", EXIT_USER, 404) from None
    out(answer)


def group_addresses(vm, host, dedicated=False):
    """Where a machine's port groups are reached from outside: each port at
    its number plus its group's offset, on the host of the machine's own
    address ("" while it has none). On a dedicated address (the machine's
    own) every group answers at its real numbers, offset 0. A group whose
    ports the platform hasn't given yet (a Dynamic one being made) is listed
    with none."""
    groups = []
    for g in (vm or {}).get("portGroups") or []:
        if not isinstance(g, dict):
            continue
        off = g.get("offset") if isinstance(g.get("offset"), int) and not dedicated else 0
        ports = []
        for p in g.get("ports") or []:
            n = p.get("port") if isinstance(p, dict) else None
            if not isinstance(n, int) or not n:
                continue
            # a mirrored group's protocols are the group's (a Static group's
            # ports name none of their own)
            src = g if g.get("mirrored") and not (p.get("tcp") or p.get("udp")) else p
            udp = bool(src.get("udp"))
            e = {"port": n, "published": n + off, "tcp": bool(src.get("tcp")) or not udp, "udp": udp}
            if host:
                e["address"] = f"[{host}]:{n + off}" if ":" in host else f"{host}:{n + off}"
            ports.append(e)
        entry = {"name": g.get("name"), "offset": off, "ports": ports}
        if g.get("mirrored"):
            # what a set sends back to keep the group's numbers: its count
            # (and its protocols, as saved)
            entry["mirrored"] = True
            if isinstance(g.get("count"), int):
                entry["count"] = g["count"]
            for k in ("tcp", "udp"):
                if g.get(k):
                    entry[k] = True
        if g.get("allowCIDRs"):
            entry["allowCIDRs"] = g["allowCIDRs"]
        groups.append(entry)
    return groups


def placement(host, region):
    """Where a new resource runs: pinned to a host, any host of a region, or
    None for automatic (LiveLLM picks the host). A flag given with no value is
    refused rather than quietly meaning automatic."""
    if host is not None and region is not None:
        raise Problem("--host and --region are one or the other",
                      "pass --host to pin one host, or --region for any host in it", EXIT_OTHER)
    for flag, value in (("--host", host), ("--region", region)):
        if value is not None and not value.strip():
            raise Problem(f"{flag} needs a value", "llc.py hosts lists ids and regions; leave it out for automatic", EXIT_OTHER)
    host, region = (host or "").strip(), (region or "").strip()
    if host:
        return {"strategy": "host", "host": host}
    if region:
        return {"strategy": "region", "region": region}
    return None


def connect(args):
    tok = token()
    body = {"tool": args.tool} if args.tool else {}
    screen = {k: v for k, v in (("width", args.screen_width), ("format", args.format)) if v}
    if screen:
        body["screen"] = screen
    info = request("POST", f"/v1/workloads/{urllib.parse.quote(args.id)}/connect", body, token=tok)
    if str(info.get("type", "")).startswith("vm-"):
        # A machine is reached over SSH; its address lives in the status.
        live = {}
        for w in request("GET", "/v1/status", token=tok).get("workloads", []):
            if w.get("id") != args.id:
                continue
            live = w
            outside = ((w.get("addresses") or {}).get("public") or {})
            ssh = w.get("ssh")
            if not ssh and outside.get("host") and (outside.get("ssh") or {}).get("port"):
                h = outside["host"]
                ssh = f"{'[' + h + ']' if ':' in h else h}:{outside['ssh']['port']}"
            if ssh:
                host, _, port = ssh.rpartition(":")
                info["ssh"] = {"address": ssh, "host": host, "port": port}
            if w.get("addresses"):
                info["addresses"] = w["addresses"]
            if w.get("expiresAt"):
                info["stopsAt"] = w["expiresAt"]
            break
        # Its port groups are published on the same host, each port at its
        # number plus the group's offset; on its own (dedicated) address at
        # their real numbers.
        try:
            ws_now = request("GET", "/v1/workspace", token=tok)
        except Problem:
            ws_now = {}
        spec_w = next((x for x in (ws_now.get("spec") or {}).get("workloads", []) if x.get("id") == args.id), None)
        spec_vm = (spec_w or {}).get("vm") if isinstance((spec_w or {}).get("vm"), dict) else {}
        outside = ((live.get("addresses") or {}).get("public") or {})
        dedicated = outside.get("mode") == "dedicated" or bool(spec_vm.get("publicAddress"))
        host = (outside.get("host") or spec_vm.get("publicAddress") or "") if dedicated else \
            (info.get("ssh") or {}).get("host", "")
        groups = group_addresses(spec_vm, host.strip("[]"), dedicated=dedicated)
        if groups:
            info["portGroups"] = groups
        # its fixed private address, for the workspace's machines its reachableFrom lets in (every port)
        if private_address(spec_w or {}):
            info["privateAddress"] = private_address(spec_w)
        # its public address, and why nothing outside connects when its settings say so
        info.update(public_fields(spec_w, live))
        vm = (spec_w or {}).get("vm") if isinstance((spec_w or {}).get("vm"), dict) else {}
        rdp = rdp_note(spec_w, live, ws_now.get("publicSwitch"))
        if rdp:
            info["remoteDesktop"] = rdp
        if spec_w and not info.get("ssh"):
            if vm.get("public") is False:
                info["outside"] = OFF_NOTE.format(wid=args.id)
            elif isinstance(vm.get("public"), bool) and not vm.get("allowCIDRs"):
                info["outside"] = CLOSED_NOTE.format(wid=args.id)
    raw = [u for u in info.get("urls") or [] if u.get("raw") and not u.get("address")]
    if raw:
        # A raw TCP/UDP port's host:port lives in the status, like a machine's.
        for w in request("GET", "/v1/status", token=tok).get("workloads", []):
            if w.get("id") != args.id:
                continue
            addrs = {e.get("name"): e for e in w.get("endpoints") or [] if e.get("addr")}
            for u in raw:
                e = addrs.get(u.get("port"))
                if e:
                    u["address"] = e["addr"]
                    u["protocol"] = "udp" if e.get("udp") else "tcp"
            break
    if args.env:
        for key, value in [("LIVELLM_CDP_URL", (info.get("cdp") or {}).get("url")),
                           # a Camoufox browser: its Playwright address, and the Playwright it takes
                           ("LIVELLM_PLAYWRIGHT_URL", (info.get("playwright") or {}).get("url")),
                           ("LIVELLM_PLAYWRIGHT_VERSION", (info.get("playwright") or {}).get("version")),
                           ("LIVELLM_COMPUTER_URL", (info.get("computer") or {}).get("url")),
                           ("LIVELLM_CONNECT_TOKEN", info.get("token")),
                           ("LIVELLM_SSH_ADDRESS", (info.get("ssh") or {}).get("address"))]:
            if value:
                print(f"export {key}={json.dumps(value)}")
        return
    out(info)


EXEC_POLL = 55  # seconds one exec call waits for its command (the API's most)
EXEC_SLACK = 120  # seconds past a command's time limit exec keeps looking at it


def run_command(args):
    """One command on a machine or a Desktop App: bash, or PowerShell on Windows.

    Waits until it ends. A command still going when a call answers keeps going
    on the machine; this looks at its run again, until it ends or its time
    limit (the platform stops it then, exit code 124) has long passed."""
    base = f"/v1/workloads/{urllib.parse.quote(args.id)}/exec"
    body = {"command": args.command, "timeout": args.timeout, "wait": EXEC_POLL}
    if args.session:
        body["session"] = args.session
    # Each call waits up to EXEC_POLL for the command; getting onto the machine comes on top.
    answer = request("POST", base, body, token=token(), timeout=EXEC_POLL + 35)
    deadline = time.monotonic() + args.timeout + EXEC_SLACK
    while answer.get("done") is False:  # an answer without done is from before runs: the end
        run = answer.get("runId")
        if not run:
            raise Problem("LiveLLM answered a command still going without its run id", "run the command again")
        if time.monotonic() > deadline:
            out(answer)
            raise Problem(f"{args.id} is still running after its time limit", "it was left as it is; check the machine", EXIT_BUSY)
        answer = look_again(f"{base}/{urllib.parse.quote(run)}?wait={EXEC_POLL}")
    out(answer)


def look_again(path, tries=3):
    """A read that may be repeated: tried again when the network, not LiveLLM, failed it."""
    for attempt in range(tries):
        try:
            return request("GET", path, token=token(), timeout=EXEC_POLL + 35)
        except Problem as p:
            if p.status is not None or attempt == tries - 1:
                raise
            time.sleep(2 * (attempt + 1) * POLL_UNIT)


def share(args):
    """A link that opens the screen in any browser. Its address is shown only now."""
    body = {"mode": "control" if args.control else "view", "for": args.duration}
    out(request("POST", f"/v1/workloads/{urllib.parse.quote(args.id)}/shares", body, token=token()))


def simple(method, path, ok):
    def run(args):
        request(method, path(args), token=token())
        out(ok(args))
    return run


# The resource types that honour "stopped": machines, desktops and apps. A
# browser or a database keeps running whatever the flag says.
STOPPABLE = {"vm-ubuntu", "vm-ubuntu-desktop", "vm-windows", "desktop", "pod"}


def workload_path(wid):
    return f"/v1/workloads/{urllib.parse.quote(wid)}"


def patch_workload(wid, changes, tok):
    """Change only the fields sent (a JSON merge patch; null removes one)."""
    return request("PATCH", workload_path(wid), changes, token=tok)


def set_stopped(stop):
    """Stop or start a resource. It is read only to refuse what can't stop and
    to skip a change that changes nothing; the write patches "stopped" alone,
    so a change someone made meanwhile is kept."""
    def run(args):
        tok = token()
        spec = request("GET", "/v1/workspace", token=tok).get("spec", {})
        w = next((x for x in spec.get("workloads", []) if x.get("id") == args.id), None)
        if w is None:
            raise Problem(f"no resource {args.id}", "run: llc.py ls, the id is probably wrong", EXIT_OTHER)
        if w.get("type") not in STOPPABLE:
            raise Problem(f"{args.id} can't be stopped or started: only machines and apps can",
                          f"llc.py rm {args.id} deletes it", EXIT_OTHER)
        if bool(w.get("stopped")) == stop:
            out({"id": args.id, "already": "stopped" if stop else "running"})
            return
        patch_workload(args.id, {"stopped": stop}, tok)
        if stop:
            out({"stopping": args.id, "next": f"its disks are kept; llc.py start {args.id} runs it again"})
        else:
            out({"starting": args.id, "next": f"llc.py wait {args.id}"})
    return run


def set_settings(args):
    """Change some settings: the file holds only what changes."""
    changes = json.loads(Path(args.json).read_text())
    if not isinstance(changes, dict) or not changes:
        raise Problem("the file should hold a JSON object with the settings that change", "fix the file", EXIT_OTHER)
    if isinstance(changes.get("vm"), dict) and "timeZone" in changes["vm"]:
        raise Problem("a machine's time zone is set when it is made, and a set doesn't change it",
                      "leave timeZone out of the set; to change it, ask the user, then change it on the machine itself "
                      "(Linux: llc.py exec ID \"sudo timedatectl set-timezone ZONE\")", EXIT_OTHER)
    # under "vm", or flat as a create file holds them
    if any(k in changes for k in PRIVATE_FIELDS) or (
            isinstance(changes.get("vm"), dict) and any(k in changes["vm"] for k in PRIVATE_FIELDS)):
        raise Problem("a machine's private address, and whether it has one, are set when it is made and a set doesn't "
                      "change them", "leave privateAddress and privateNetwork out of the set; another address means a "
                      "new machine, only if the user asks for one", EXIT_OTHER)
    vm_changes = changes["vm"] if isinstance(changes.get("vm"), dict) else {}
    if "public" in changes or "publicAddress" in changes:
        raise Problem("in a set, public goes in the resource's own block, never at the top",
                      f'a machine: {{"vm": {{"public": true}}}}, or run: llc.py public {args.id} --on (or --off) --yes',
                      EXIT_OTHER)
    if "publicAddress" in vm_changes:
        raise Problem("a machine's public address is LiveLLM's to pick", "leave publicAddress out of the set",
                      EXIT_OTHER)
    reminder = check_settings_proxy(changes, args.json)
    check_body_reach(changes, args.json, patch=True)
    check_patch_links(changes, args.json)
    tok = token()
    note = public_set_note(args.id, vm_changes, tok) if "public" in vm_changes else None
    if changes.get("reachableFrom") not in (None, []):
        # a database takes none: known by the file's own storage block, or
        # else by the workspace (read only when a setting is sent)
        is_db = "storage" in changes or any(
            x.get("id") == args.id and x.get("type") == "storage" for x in workspace_workloads(tok))
        if is_db:
            raise db_reach_problem(args.id, args.json)
    try:
        patch_workload(args.id, changes, tok)
    except Problem as p:
        # another machine's refusal: nothing to read for this one's floor
        if for_another_machine(p, args.id):
            raise
        if p.refusal in ("core_speed_short", "core_speeds_mixed", "cores_short"):
            # the machine's kind and edition (fixed when made), read only now
            try:
                w = next((x for x in workspace_workloads(tok) if x.get("id") == args.id), None)
            except Problem:
                w = None
            raise with_core_floor(p, core_floor(w.get("type"), w.get("vm")) if w else core_floor(None, None)) from None
        raise
    out({"changed": args.id, **({"delete": reminder} if reminder else {}),
         **({"allowCIDRs": OPEN_TO_ALL, "note": note} if note else {})})


def public_set_note(wid, vm_changes, tok):
    """A set that names public: refused before sending where LiveLLM has no
    such setting; the note to give when it turns the public address on with
    no networks named (everyone may then connect)."""
    ws = request("GET", "/v1/workspace", token=tok)
    if not public_known(ws):
        raise public_unknown()
    w = next((x for x in (ws.get("spec") or {}).get("workloads", []) if x.get("id") == wid), None)
    if w is None or w.get("type") not in MACHINE_TYPES:
        return None  # no such machine: the API answers for it
    return open_note(wid) if turns_public_on_open(w.get("vm"), vm_changes) else None


def split_cidrs(text):
    return [c.strip() for c in (text or "").split(",") if c.strip()]


def public(args):
    """A machine's public address: on or off, its address and the networks
    let in; with --on or --off, change it (only with the user's agreement).
    Off keeps the allowed networks for when it is turned on again."""
    tok = token()
    ws = request("GET", "/v1/workspace", token=tok)
    w = next((x for x in (ws.get("spec") or {}).get("workloads", []) if x.get("id") == args.id), None)
    if w is None:
        raise Problem(f"no resource {args.id}", "run: llc.py ls, the id is probably wrong", EXIT_OTHER)
    if w.get("type") not in MACHINE_TYPES:
        raise Problem(f"{args.id} isn't a machine: only machines have this setting",
                      "an app's ports have their own access (references/apps.md)", EXIT_OTHER)
    if not public_known(ws):
        raise public_unknown()
    on, off = getattr(args, "on", False), getattr(args, "off", False)
    allow = split_cidrs(getattr(args, "allow", None))
    if on and off:
        raise Problem("--on and --off are one or the other", "pass one of them, or neither to see the setting",
                      EXIT_OTHER)
    if getattr(args, "allow", None) is not None and not on:
        raise Problem("--allow goes with --on", f'to change the networks alone: llc.py set {args.id} with '
                      '{"vm": {"allowCIDRs": ["203.0.113.0/24"]}}', EXIT_OTHER)
    if getattr(args, "allow", None) is not None and not allow:
        raise Problem("--allow needs networks, comma-separated (203.0.113.0/24)",
                      "0.0.0.0/0 lets everyone in: only when the user asked for that", EXIT_OTHER)
    vm = w.get("vm") if isinstance(w.get("vm"), dict) else {}
    is_on = vm.get("public") is not False
    if not on and not off:
        live = next((x for x in request("GET", "/v1/status", token=tok).get("workloads", [])
                     if x.get("id") == args.id), {})
        view = {"id": args.id, "public": is_on, "allowCIDRs": vm.get("allowCIDRs") or [],
                **{k: ws[k] for k in PUBLIC_WORKSPACE if isinstance(ws.get(k), bool)}}
        view.update({k: v for k, v in public_fields(w, live).items() if k == "publicAddress"})
        if (live.get("addresses") or {}).get("public"):
            view["outside"] = live["addresses"]["public"]
        rdp = rdp_note(w, live, ws.get("publicSwitch"))
        if rdp:
            view["remoteDesktop"] = rdp
        out(view)
        return
    if not args.yes:
        nxt = ("it decides what outside networks may connect to the machine: ask the user and wait for their "
               "agreement, then pass --yes")
        if on and not allow and turns_public_on_open(vm, {"public": True}):
            nxt += ("; with no networks named everyone may connect (0.0.0.0/0), so ask which networks to name with "
                    "--allow")
        if off and is_on:
            nxt += f"; tell them too that {off_loss(vm)}"
        raise Problem("changing a machine's public address needs --yes", nxt, EXIT_OTHER)
    if off:
        if not is_on:
            out({"id": args.id, "public": False, "already": "off"})
            return
        if ws.get("publicSwitch") is False:
            raise Problem("this LiveLLM doesn't turn a machine's public address off yet",
                          PUBLIC_ADDRESS["public_switch_off"][2], EXIT_USER)
        patch_workload(args.id, {"vm": {"public": False}}, tok)
        out({"id": args.id, "public": False, "allowCIDRs": vm.get("allowCIDRs") or [],
             "note": off_loss(vm)[0].upper() + off_loss(vm)[1:],
             "next": f"nothing outside the workspace connects now; llc.py exec {args.id} and its screen still work"})
        return
    changes = {} if is_on else {"public": True}
    if allow:
        changes["allowCIDRs"] = allow
    # a desktop on already: its Remote Desktop may still be unpublished (made before the switch)
    rdp = None
    if is_on and w.get("type") in DESKTOP_MACHINES:
        live = next((x for x in request("GET", "/v1/status", token=tok).get("workloads", [])
                     if x.get("id") == args.id), {})
        rdp = rdp_note(w, live, ws.get("publicSwitch"), unsure=True)
    if not changes or (allow and allow == vm.get("allowCIDRs") and is_on):
        kept = vm.get("allowCIDRs") or []
        out({"id": args.id, "public": True, "already": "on", "allowCIDRs": kept,
             **({} if kept else {"note": CLOSED_NOTE.format(wid=args.id)}),
             **({"remoteDesktop": rdp} if rdp else {})})
        return
    patch_workload(args.id, {"vm": changes}, tok)
    answer = {"id": args.id, "public": True, "allowCIDRs": allow or vm.get("allowCIDRs") or [],
              "next": f"llc.py connect {args.id} shows its addresses once they answer",
              **({"remoteDesktop": rdp} if rdp else {})}
    if turns_public_on_open(vm, changes):
        answer["allowCIDRs"] = OPEN_TO_ALL
        answer["note"] = open_note(args.id)
    out(answer)


# --- inside the workspace: who may reach a resource -------------------------

WHOLE = "*"  # reachableFrom ["*"]: every resource in the workspace, also ones made later


def check_reach(value, where):
    """Refuse a reachableFrom the API would refuse for its shape: a list of
    resource ids, or ["*"] alone. Names are left to the API (422 for one that
    isn't in the workspace)."""
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise Problem(f"{where}: reachableFrom should be a list of resource ids, or [\"*\"] for the whole workspace",
                      "fix the file; [] means nothing reaches it", EXIT_OTHER)
    if WHOLE in value and len(value) > 1:
        raise Problem(f'{where}: reachableFrom: "*" (the whole workspace) goes alone',
                      'send ["*"], or only the resources that may reach it', EXIT_OTHER)
    twice = sorted({x for x in value if value.count(x) > 1})
    if twice:
        raise Problem(f"{where}: reachableFrom lists {', '.join(twice)} twice", "name each resource once", EXIT_OTHER)


def db_reach_problem(db, where=None):
    """A database has no reachableFrom: what links it reaches it, nothing else.
    The API's own words (422), checked before anything is sent."""
    return Problem(f"{where + ': ' if where else ''}reachableFrom: {DB_REACH}: add {db} to the databases of the app, "
                   "machine or Desktop App that uses it",
                   f"leave reachableFrom out; once the user agreed (SKILL.md rule 11), link it: llc.py link APP {db} --yes",
                   EXIT_OTHER)


def check_body_reach(body, where, patch=False, typ=None):
    """A create or set file keeps its reachableFrom as written (every entry of
    a create apps file too); only its shape is checked here. In a set, null
    closes the resource like []. A database (a create storage file, or the
    databases of a create apps file) takes none: [] or null pass, as the API
    drops them, and anything else is refused with the API's words."""
    entries = []  # (entry, is a database)
    if isinstance(body, list):
        entries = [(e, False) for e in body]
    elif isinstance(body, dict):
        entries = [(body, typ == "storage")] + [
            (e, k == "databases") for k in ("apps", "databases") if isinstance(body.get(k), list) for e in body[k]]
    for e, is_db in entries:
        if isinstance(e, dict) and "reachableFrom" in e:
            if is_db:
                if e["reachableFrom"] not in (None, []):
                    raise db_reach_problem(e.get("id", "the database"), where)
                continue
            if patch and e["reachableFrom"] is None:
                continue
            check_reach(e["reachableFrom"], f"{where} ({e.get('id', 'the resource')})")


# The types that may link databases, and where their settings keep the links.
LINK_BLOCK = {"pod": "pod", "desktop": "desktop"}  # and every vm-* type: "vm"
MAX_LINKS = 8


def link_block(t):
    """Where a type keeps its database links ("pod", "vm" or "desktop"), or
    None for a type that links none."""
    t = t or ""
    return "vm" if t.startswith("vm-") else LINK_BLOCK.get(t)


def link_list(w):
    """A resource's database links as its settings hold them."""
    block = link_block(w.get("type"))
    links = ((w.get(block) or {}).get("databases") if block else None) or []
    return [d for d in links if isinstance(d, dict)]


def machine_kind(t):
    return "a Desktop App" if t == "desktop" else "a machine"


def check_body_links(body, typ, where):
    """A machine or a Desktop App links a database to reach it, never for
    variables: a link of theirs carrying env is refused with the API's words."""
    if not isinstance(body, dict) or link_block(typ) not in ("vm", "desktop"):
        return
    links = body.get("databases")
    if links is None:
        return
    if not isinstance(links, list):
        raise Problem(f"{where}: databases should be a list of {{\"id\": \"<database>\"}}", "fix the file", EXIT_OTHER)
    for d in links:
        if isinstance(d, dict) and d.get("env"):
            raise Problem(f"{where}: databases ({d.get('id')}): {machine_kind(typ)} gets no variables from a link: "
                          "it only lets it reach the database",
                          'send {"id": "<database>"} alone', EXIT_OTHER)


def check_patch_links(changes, where):
    """The same refusal for a set file: its vm or desktop block is a machine's
    or a Desktop App's, so a link there carrying env is refused before sending."""
    if not isinstance(changes, dict):
        return
    for block, typ in (("vm", "vm-"), ("desktop", "desktop")):
        if isinstance(changes.get(block), dict):
            check_body_links(changes[block], typ, f"{where} ({block})")


def split_names(text):
    return [x.strip() for x in (text or "").split(",") if x.strip()]


def stack_of(w):
    if w.get("type") != "pod":
        return ""
    return ((w.get("pod") or {}).get("stack") or "").strip()


def reach_group(workloads, target):
    """The ids that count as one resource with target: its Composable App's
    services, or target alone."""
    stack = stack_of(target)
    if not stack:
        return {target.get("id")}
    return {x.get("id") for x in workloads if stack_of(x) == stack}


def find_reach_target(workloads, name):
    """A resource by its id, or a Composable App by its name (its first
    service stands for the whole app)."""
    w = next((x for x in workloads if x.get("id") == name), None)
    if w is None:
        w = next((x for x in workloads if stack_of(x) == name), None)
    if w is None:
        raise Problem(f"no resource {name}", "run: llc.py ls, the id (or the Composable App's name) is probably wrong", EXIT_OTHER)
    return w


def implicit_callers(spec_workloads, target):
    """Who reaches a resource whatever its setting, read from the settings: the
    other services of its own Composable App; the apps that link it or wait for
    it (or for any service of its Composable App), each with its whole
    Composable App (a service that doesn't link it itself names the one that
    does in "via"); the machines and Desktop Apps that link it (a database);
    a Browser API that drives it, with what reaches that Browser API in
    "through"."""
    group = reach_group(spec_workloads, target)
    tid = target.get("id")

    def link_why(x):
        if any(d.get("id") in group for d in link_list(x)):
            return "links it"
        if x.get("type") == "pod" and any(d in group for d in (x.get("pod") or {}).get("dependsOn") or []):
            return "waits for it"
        return ""

    by_stack = {}  # a linking Composable App: its first service that links
    for x in spec_workloads:
        s = stack_of(x)
        if x.get("type") == "pod" and x.get("id") not in group and s and s not in by_stack:
            why = link_why(x)
            if why:
                by_stack[s] = (x.get("id"), why)
    found = []
    for x in spec_workloads:
        xid = x.get("id")
        if xid in group:
            if xid != tid:
                found.append({"id": xid, "why": "same app"})
            continue
        if x.get("type") == "pod":
            why, via, s = link_why(x), None, stack_of(x)
            if not why and s in by_stack:
                via, why = by_stack[s]
            if not why:
                continue
            e = {"id": xid, "why": why}
            if s:
                e["app"] = s
            if via:
                e["via"] = via
            found.append(e)
        elif link_block(x.get("type")) in ("vm", "desktop"):
            if link_why(x):
                found.append({"id": xid, "why": "links it"})
        elif x.get("type") == BROWSER_API and target.get("type") == "browser":
            c = x.get("controller") or {}
            if c.get("autodiscover") or tid in (c.get("browsers") or []):
                found.append({"id": xid, "why": "drives it", "through": x.get("reachableFrom")})
    return found


def inside_addresses(res, w):
    """The names a resource answers on inside the workspace (res is
    <workspace>-<id>), by type, as the platform names them."""
    t = w.get("type") or ""

    def hp(host, port, **kw):
        return {"host": host, "port": port, **kw}

    if t == "pod":
        pod = w.get("pod") or {}
        host = (pod.get("hostname") or w.get("id")) if stack_of(w) else None
        found = []
        for p in pod.get("ports") or []:
            n = (p or {}).get("port")
            if not n:
                continue
            raw = not p.get("internal") and (p.get("udp") or p.get("tcp"))
            e = hp(f"{res}-raw" if raw else res, n)
            if raw and p.get("udp"):
                e["protocol"] = "udp"
            if p.get("name"):
                e["name"] = p["name"]
            if host:
                e["inStack"] = f"{host}:{n}"
            found.append(e)
        return found
    if t.startswith("vm-"):
        # <res>-host, with no port, is the machine itself on every port, TCP and UDP
        found = [hp(res, 22, name="ssh"), {"host": f"{res}-host"}]
        for p in (w.get("vm") or {}).get("ports") or []:
            n = (p or {}).get("port")
            if not n:
                continue
            if p.get("internal"):
                host = f"{res}-internal"
            elif p.get("udp") or p.get("tcp"):
                host = res
            else:
                host = f"{res}-http"
            e = hp(host, n)
            if p.get("name"):
                e["name"] = p["name"]
            if p.get("udp") and not p.get("internal"):
                e["protocol"] = "udp"
            found.append(e)
        if t in ("vm-windows", "vm-ubuntu-desktop"):
            found.append(hp(f"{res}-rdp", 3389, name="rdp"))
        # its private address: every port, from the workspace's machines with one that may reach it
        if private_address(w):
            found.append({"host": private_address(w), "private": True})
        return found
    if t == "storage":
        engine = (w.get("storage") or {}).get("engine")
        if engine == "redis":
            return [hp(res, 6379)]
        if engine == "s3":
            # an object storage answers S3 on 9000 (its console only from outside)
            return [hp(res, 9000)]
        return [hp(f"{res}-rw", 5432)]
    if t == "browser":
        return [hp(res, 9222), hp(res, 9000)]
    if t == BROWSER_API:
        return [hp(res, 8000)]
    if t == "desktop":
        return [hp(f"{res}-0.{res}", 5900)]
    return []


DB_NOTE = ("a database is reached only by what links it (alsoFrom); to let an app, a machine or a Desktop App "
           "reach it, link it once the user agreed: llc.py link APP DB --yes")

UNSET_NOTE = ("not set: made before this setting existed. Until the platform gave it a value this meant the whole "
              "workspace; after that, nothing. Set it with --from or --none")


def reach(args):
    """Who may reach a resource from inside the workspace; with --from, --none,
    --add or --remove, change it (only what the user agreed to). It reads the
    workspace only: connect would hold a machine or hand out a token."""
    tok = token()
    ws = request("GET", "/v1/workspace", token=tok)
    workloads = (ws.get("spec") or {}).get("workloads", [])
    w = find_reach_target(workloads, args.id)
    wid = w.get("id")
    current = w.get("reachableFrom")  # None: set before this setting existed
    adds, removes = split_names(args.add), split_names(args.remove)
    whole_list = args.source is not None or args.none
    if args.source is not None and args.none:
        raise Problem("--from and --none are one or the other", "--none means nothing reaches it", EXIT_OTHER)
    if whole_list and (adds or removes):
        raise Problem("--from and --none set the whole list; --add and --remove change one entry",
                      "use one way or the other", EXIT_OTHER)
    if not whole_list and not adds and not removes:
        out(reach_view(w, workloads, current, ws.get("name")))
        return
    if w.get("type") == "storage":
        raise db_reach_problem(wid)
    if not args.yes:
        raise Problem("changing who reaches a resource needs --yes",
                      "who may reach a resource is the user's call: ask the user and wait for their agreement "
                      "(SKILL.md rule 11), then pass --yes", EXIT_OTHER)
    if args.none:
        new = []
    elif args.source is not None:
        new = split_names(args.source)
        if not new:
            raise Problem("--from needs resource ids, or '*' for the whole workspace", "--none means nothing reaches it", EXIT_OTHER)
    else:
        # Read again just before writing, so a change made since the first
        # read is kept (a change landing between this read and the write is
        # still lost: the API takes the whole list).
        fresh = next((x for x in workspace_workloads(tok) if x.get("id") == wid), None)
        if fresh is None:
            raise Problem(f"no resource {args.id}", "it was deleted meanwhile; run: llc.py ls", EXIT_OTHER)
        current = fresh.get("reachableFrom")
        if current is None:
            raise Problem(f"{args.id} has no setting yet, so there is nothing to add to or take from",
                          "set the whole list: --from with the resources that may reach it, or --none", EXIT_OTHER)
        base = list(current)
        if base == [WHOLE]:
            if removes:
                raise Problem(f"{args.id} lets the whole workspace in, so there is nothing to take out",
                              "pass --from with the resources that should keep reaching it, or --none", EXIT_OTHER)
            out({"id": args.id, "reachableFrom": [WHOLE], "already": "the whole workspace reaches it"})
            return
        new = [x for x in base if x not in removes] + [a for a in adds if a not in base]
    check_reach(new, args.id)
    if current is not None and new == current:
        out({"id": args.id, "reachableFrom": current, "already": "nothing changes"})
        return
    patch_workload(wid, {"reachableFrom": new}, tok)
    answer = {"id": args.id, "reachableFrom": new, "before": current}
    stack = stack_of(w)
    if stack:
        answer["note"] = f"every service of the Composable App {stack} takes it"
    out(answer)


def reach_view(w, workloads, current, workspace):
    """The setting, who else reaches the resource and its inside addresses,
    read from the workspace's settings (never from connect, which holds a
    machine or hands out a token)."""
    view = {"id": w.get("id"), "type": w.get("type")}
    stack = stack_of(w)
    if stack:
        view["app"] = stack
    also = implicit_callers(workloads, w)
    if w.get("type") == "storage":
        # no setting: what links it reaches it, nothing else
        view["note"] = DB_NOTE
        current = None
    else:
        view["reachableFrom"] = current
        if current is None:
            view["note"] = UNSET_NOTE
    view["alsoFrom"] = also
    if (current or also) and workspace:
        view["addresses"] = inside_addresses(f"{workspace}-{w.get('id')}", w)
    return view


def link(args):
    """Link databases to an app, a machine or a Desktop App so that it reaches
    them, with no variables (reach only: nothing restarts), or take links out
    with --remove. Adding keeps the links with variables as they are; taking
    out a link with variables takes those variables from the app, which
    restarts it (said in the note, as the CLI does)."""
    tok = token()
    workloads = workspace_workloads(tok)
    w = next((x for x in workloads if x.get("id") == args.id), None)
    if w is None:
        services = sorted(x.get("id") for x in workloads if stack_of(x) == args.id)
        if services:
            raise Problem(f"{args.id} is a Composable App: a link goes on one of its services ({', '.join(services)})",
                          "name the service that uses the database; the whole app reaches it", EXIT_OTHER)
        raise Problem(f"no resource {args.id}", "run: llc.py ls, the id is probably wrong", EXIT_OTHER)
    block = link_block(w.get("type"))
    if block is None:
        raise Problem(f"{args.id} is a {w.get('type')}: only an app, a machine or a Desktop App links a database",
                      "link the database from what uses it", EXIT_OTHER)
    names = list(dict.fromkeys(d.strip() for d in args.databases if d.strip()))
    if not names:
        raise Problem("name the databases to link", "llc.py link ID DB [DB...] --yes", EXIT_OTHER)
    by_id = {x.get("id"): x for x in workloads}
    for d in names:
        x = by_id.get(d)
        if x is None and not args.remove:
            raise Problem(f"no database {d}", "run: llc.py ls --type storage, the id is probably wrong", EXIT_OTHER)
        if x is not None and x.get("type") != "storage":
            raise Problem(f"{d} is a {x.get('type')}, not a database: only databases are linked",
                          f"to let {args.id} reach it, ask the user, then: llc.py reach {d} --add {args.id} --yes",
                          EXIT_OTHER)
    if not args.yes:
        raise Problem("changing what a resource links needs --yes",
                      "a link lets the resource reach the database, and taking one out cuts it off (and takes its "
                      "variables away, if it has any, which restarts the app): ask the user and "
                      "wait for their agreement (SKILL.md rule 11), then pass --yes", EXIT_OTHER)
    current = link_list(w)
    linked = [d.get("id") for d in current]
    with_env = []
    if args.remove:
        with_env = [d.get("id") for d in current if d.get("env") and d.get("id") in names]
        new = [d for d in current if d.get("id") not in names]
        missing = [d for d in names if d not in linked]
    else:
        new = current + [{"id": d} for d in names if d not in linked]
        missing = [d for d in names if d in linked]
    if new == current:
        out({"id": args.id, "databases": current,
             "already": "none of them is linked" if args.remove else "every one is linked already"})
        return
    if len(new) > MAX_LINKS:
        raise Problem(f"{args.id} would link {len(new)} databases: at most {MAX_LINKS}",
                      "take a link out first, with the user's agreement", EXIT_OTHER)
    patch_workload(args.id, {block: {"databases": new or None}}, tok)
    answer = {"id": args.id, "databases": new, "before": current}
    if missing:
        answer["notLinked" if args.remove else "alreadyLinked"] = missing
    if args.remove:
        removed = [d for d in names if d in linked]
        answer["removed"] = removed
        after = [dict(x, **{block: dict(x.get(block) or {}, databases=new or None)}) if x is w else x
                 for x in workloads]
        notes, still = [], []
        for d in with_env:
            notes.append(f"{d}'s variables leave {args.id}: it restarts")
        for d in removed:
            if by_id.get(d) is None:
                continue
            why = next((c for c in implicit_callers(after, by_id[d]) if c.get("id") == args.id), None)
            if why:
                if why.get("via"):
                    how = f"{why['via']} of {why['app']} {why['why']}, and the whole app with it"
                elif why["why"] == "waits for it":
                    how = "it waits for it (dependsOn)"
                else:
                    how = f"it {why['why']}"
                still.append(d)
                notes.append(f"{args.id} still reaches {d}: {how}")
        gone = [d for d in removed if d not in still]
        if gone:
            notes.append(f"{args.id} no longer reaches {', '.join(gone)}" + ("" if with_env else "; nothing restarts"))
        if still:
            answer["stillReaches"] = still
        answer["note"] = "; ".join(notes)
    else:
        whole = f", with its whole Composable App {stack_of(w)}" if stack_of(w) else ""
        answer["note"] = f"reach only: {args.id} reaches them{whole}; no variables are added and nothing restarts"
    out(answer)


# A Browser API is one address over several browsers; its type is "controller".
BROWSER_API = "controller"


def member_path(api, browser):
    return f"{workload_path(api)}/browsers/{urllib.parse.quote(browser)}"


def browser_api_body(name, browsers, every, remotes, place=None, dedicated=False):
    names = [b.strip() for b in (browsers or "").split(",") if b.strip()]
    if every and names:
        raise Problem("--all already means every browser in the workspace", "leave out --browsers", EXIT_OTHER)
    ext = []
    for r in remotes or []:
        rid, _, ws = r.partition("=")
        if not rid or not ws.startswith(("ws://", "wss://")):
            raise Problem(f"--remote takes ID=wss://address, got {r!r}", "fix --remote", EXIT_OTHER)
        ext.append({"id": rid, "wsUrl": ws})
    if not every and not names and not ext:
        raise Problem("a Browser API needs browsers",
                      "pass --browsers a,b, or --all for every browser in the workspace", EXIT_OTHER)
    body = {"id": name, "autodiscover": bool(every)}
    if names:
        body["browsers"] = names
    if ext:
        body["externalBrowsers"] = ext
    if place:
        body["placement"] = place
    if dedicated:
        body["dedicatedCores"] = True
    return body


def browser_api(args):
    host, region = getattr(args, "host", None), getattr(args, "region", None)
    if args.action != "create" and (host is not None or region is not None):
        raise Problem("--host and --region are for create",
                      f"to move it: llc.py set {args.name} --json FILE --yes, the file holding {{\"controller\": {{\"placement\": ...}}}}", EXIT_OTHER)
    dedicated = bool(getattr(args, "dedicated_cores", False))
    if args.action != "create" and dedicated:
        raise Problem("--dedicated-cores is for create",
                      f"to change it: llc.py set {args.name} --json FILE --yes, the file holding {{\"controller\": {{\"dedicatedCores\": true}}}} "
                      "(it restarts the Browser API: ask the user first)", EXIT_OTHER)
    tok = token()
    if args.action == "create":
        if not args.yes:
            raise Problem("creating needs --yes",
                          "only create a Browser API the user asked for; the browsers you put in it are reached by "
                          "whatever reaches it, so ask the user and wait for their agreement (SKILL.md rule 11), "
                          "then pass --yes", EXIT_OTHER)
        body = browser_api_body(args.name, args.browsers, args.all, args.remote, placement(host, region), dedicated)
        request("POST", f"/v1/workloads/{BROWSER_API}", body, token=tok)
        out({"created": args.name, "type": BROWSER_API,
             "next": f"llc.py wait {args.name} then llc.py connect {args.name} --tool api"})
        return
    if args.action in ("add", "remove"):
        if not args.browser:
            raise Problem("which browser?", f"llc.py browser-api {args.action} {args.name} BROWSER", EXIT_OTHER)
        if args.action == "add":
            if not args.yes:
                raise Problem("putting a browser in needs --yes",
                              "whatever reaches the Browser API then drives the browser: ask the user and wait for "
                              "their agreement (SKILL.md rule 11), then pass --yes", EXIT_OTHER)
            request("PUT", member_path(args.name, args.browser), {}, token=tok)
            out({"added": args.browser, "to": args.name})
        else:
            if not args.yes:
                raise Problem("taking a browser out needs --yes",
                              "its open sessions end; ask the user first, then pass --yes", EXIT_OTHER)
            request("DELETE", member_path(args.name, args.browser), token=tok)
            out({"tookOut": args.browser, "of": args.name})
        return
    # show: the browsers it drives, and how each is doing
    spec = request("GET", "/v1/workspace", token=tok).get("spec", {})
    w = next((x for x in spec.get("workloads", []) if x.get("id") == args.name), None)
    if w is None or w.get("type") != BROWSER_API:
        raise Problem(f"no Browser API {args.name}", f"llc.py ls --type {BROWSER_API}", EXIT_OTHER)
    c = w.get("controller") or {}
    live = next((x for x in request("GET", "/v1/status", token=tok).get("workloads", []) if x.get("id") == args.name), {})
    out({
        "id": args.name,
        "drives": "every browser in the workspace" if c.get("autodiscover") else "only these",
        "browsers": c.get("browsers") or [],
        "remoteBrowsers": [e.get("id") for e in c.get("externalBrowsers") or []],
        "state": live.get("phase", "unknown"),
        "ready": live.get("ready", False),
        "answering": live.get("browsers", []),
    })


# --- browsers: language, proxies, profiles ----------------------------------

ROTATE_TIMEOUT = 160  # a rotation with a mobile change-IP call takes up to two minutes
PROFILE_TIMEOUT = 660  # taking or restoring a snapshot: up to ten minutes
ARCHIVE_TIMEOUT = 3660  # an export, an import or a copy: up to an hour
CHUNK = 1 << 20
# Fields of a proxy that are written and never shown again.
PROXY_SECRETS = ("username", "password", "changeIpUrl")


def proxy_path(wid):
    return f"{workload_path(wid)}/proxy"


def profile_path(wid):
    return f"{workload_path(wid)}/profile"


def secret_env(var, what):
    """The value of an environment variable the user filled, or None when no
    variable was named. Secrets never go on the command line."""
    if var is None:
        return None
    value = os.environ.get(var, "")
    if not value:
        raise Problem(f"{var} is empty or not set", f"ask the user for {what} and put it in {var}; never on the command line", EXIT_USER)
    return value


def read_json_file(path, what):
    try:
        return json.loads(Path(path).read_text())
    except OSError as e:
        raise Problem(f"can't read {path}: {e.strerror}", f"write {what} to the file first", EXIT_OTHER) from None
    except json.JSONDecodeError as e:
        raise Problem(f"{path} is not JSON: {e.msg} at line {e.lineno}", "fix the file", EXIT_OTHER) from None


def check_proxy_block(block, where="the proxy settings"):
    """Refuse a proxy block that would put a login where settings are shown;
    True when it carries a login or a change-IP address (the file holding it
    should be deleted once sent)."""
    if not isinstance(block, dict):
        raise Problem(f"{where} should be a JSON object: {{\"upstreams\": [...], \"rotation\": {{...}}}}", "fix the file", EXIT_OTHER)
    ups = block.get("upstreams")
    if ups is not None and not isinstance(ups, list):
        raise Problem(f"{where}: upstreams should be a list", "fix the file", EXIT_OTHER)
    secret = False
    for i, u in enumerate(ups or []):
        if not isinstance(u, dict):
            raise Problem(f"{where}: upstreams[{i}] should be an object", "fix the file", EXIT_OTHER)
        if "@" in str(u.get("server") or ""):
            raise Problem(f"{where}: upstreams[{i}].server has a login in the address",
                          "put the login in \"username\" and \"password\" and keep the address as scheme://host:port", EXIT_OTHER)
        if ("username" in u) != ("password" in u):
            raise Problem(f"{where}: upstreams[{i}] needs username and password together",
                          "send both, or neither to keep the stored login", EXIT_OTHER)
        secret = secret or any(u.get(k) for k in PROXY_SECRETS)
    return secret


def settings_proxy(body):
    """The proxy block inside a create or set file, if any: top level or
    under "browser"."""
    if not isinstance(body, dict):
        return None
    inner = body.get("browser")
    if isinstance(inner, dict) and "proxy" in inner:
        return inner["proxy"]
    return body.get("proxy")


def check_settings_proxy(body, path):
    """A create or set file: check its proxy block like proxy set does; the
    reminder to delete the file when it holds a proxy's login or a
    database's password (an object storage's secret key), else None."""
    block = settings_proxy(body)
    if block is not None and not (isinstance(block, dict) and block.get("remove") is True):
        if check_proxy_block(block, f"the proxy settings in {path}"):
            return f"delete {path}: it holds the proxy's login, which LiveLLM keeps and never shows again"
    if settings_storage_password(body):
        return f"delete {path}: it holds a password or secret key, which LiveLLM keeps and never shows again"
    return None


def settings_storage_password(body):
    """Whether a create or set file holds a database's password or an object
    storage's secret key: credentials.password at the top (create storage)
    or under "storage" (set)."""
    if not isinstance(body, dict):
        return False
    for block in (body, body.get("storage")):
        creds = block.get("credentials") if isinstance(block, dict) else None
        if isinstance(creds, dict) and creds.get("password"):
            return True
    return False


def proxy_body(path):
    """The proxy settings to send: the file holds the whole block, or
    {"proxy": {...}}. A login written into the address is refused here, so it
    never reaches settings that are shown."""
    body = read_json_file(path, "the proxy settings")
    if isinstance(body, dict) and set(body) == {"proxy"}:
        body = body["proxy"]
    return body, check_proxy_block(body)


def proxy(args):
    tok = token()
    if args.action == "show":
        out(request("GET", proxy_path(args.id), token=tok))
        return
    if not args.yes:
        why = ("it drops open connections and changes the exit for everyone on the browser, a person in the live view included"
               if args.action == "rotate" else "it changes how the browser goes out")
        raise Problem(f"proxy {args.action} needs --yes",
                      f"{why}: ask the user and wait for their agreement (SKILL.md rule 10), then pass --yes", EXIT_OTHER)
    if args.action == "rotate":
        body = {"to": args.to} if args.to else {}
        out(request("POST", f"{proxy_path(args.id)}/rotate", body, token=tok, timeout=ROTATE_TIMEOUT))
        return
    if args.action == "set":
        if not args.json:
            raise Problem("proxy set needs --json FILE", "write the proxy settings to a file (references/proxies.md)", EXIT_OTHER)
        body, secret = proxy_body(args.json)
        answer = request("PUT", proxy_path(args.id), body, token=tok, timeout=ROTATE_TIMEOUT) or {}
        if secret:
            answer = {**answer, "next": f"delete {args.json}: it holds the proxy's login, which LiveLLM keeps and never shows again"}
        out(answer)
        return
    if args.action == "clear":
        out(request("DELETE", proxy_path(args.id), token=tok) or
            {"direct": args.id, "note": "the browser goes out directly now; its proxy list is empty and it did not restart"})
        return
    # remove: the proxy settings go altogether, and the browser restarts
    out(request("DELETE", proxy_path(args.id) + "?remove=true", token=tok) or
        {"removed": "proxy", "of": args.id, "next": f"it restarts: llc.py wait {args.id}"})


def open_stream(method, path, tok, data=None, headers=None, timeout=ARCHIVE_TIMEOUT):
    """An API call whose answer (or body) is a file: returns the open answer
    for the caller to read and close, or raises Problem."""
    url = API + path
    h = {"authorization": "Bearer " + tok, **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context())
    except urllib.error.HTTPError as e:
        try:
            text = e.read().decode(errors="replace")
        finally:
            e.close()
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"error": text.strip()[:200] or e.reason}
        raise http_problem(e.code, payload if isinstance(payload, dict) else {"error": str(payload)}) from None
    except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException, OSError) as e:
        raise unreachable(e) from None


def export_profile(args, tok):
    if not args.out:
        raise Problem("export needs --out FILE", "name the file the profile is saved to", EXIT_OTHER)
    target = Path(args.out)
    if target.exists():
        raise Problem(f"{target} already exists", "pick a new file name; an export never overwrites one", EXIT_OTHER)
    body = {}
    if args.snapshot:
        body["snapshot"] = args.snapshot
    password = secret_env(args.password_env, "the password that protects the file")
    if password:
        body["password"] = password
    part = target.with_name(target.name + ".part")
    # The file is made before the export is asked for (an export of the profile
    # as it is now closes the browser's tabs), and only by this run. It holds
    # the browser's sign-ins: only this user may read it.
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Problem(f"{part} already exists: another export to {target} is running, or one broke off",
                      f"if no other export is running, delete {part} and run this again; or pick another --out", EXIT_OTHER) from None
    except OSError as e:
        raise Problem(f"can't write {part}: {e.strerror}", "pick a folder you can write to for --out", EXIT_OTHER) from None
    size, saved = 0, False
    try:
        with os.fdopen(fd, "wb") as f:
            resp = open_stream("POST", f"{profile_path(args.id)}/export", tok, json.dumps(body).encode(),
                               {"content-type": "application/json", "accept": "application/octet-stream"})
            with resp:
                try:
                    while True:
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        size += len(chunk)
                except (http.client.HTTPException, ConnectionError, TimeoutError) as e:
                    raise Problem(f"the export broke off after {size} bytes: {e}", "run the export again", EXIT_OTHER) from None
                if resp.length:  # the answer said how long it is, and less came
                    raise Problem(f"the export broke off after {size} bytes", "run the export again", EXIT_OTHER)
        saved = keep_as(part, target)
    finally:
        if not saved:
            try:
                part.unlink()
            except OSError:
                pass
    answer = {"exported": args.id, "file": str(target), "bytes": size, "encrypted": bool(password)}
    answer["note"] = ("the file holds the browser's sign-ins; give it only to the user" if password else
                      "the file holds the browser's sign-ins unencrypted; give it only to the user and delete your copy")
    out(answer)


def keep_as(part, target):
    """Give the finished file its name without replacing a file of that name
    that appeared meanwhile. True once it has it."""
    try:
        os.link(part, target)
    except FileExistsError:
        raise Problem(f"{target} appeared while the profile was being saved; the export is kept as {part}",
                      f"rename {part} to a new name; neither file was overwritten", EXIT_OTHER) from None
    except OSError:
        # No hard links here: claim the name, then put the file in its place.
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            raise Problem(f"{target} appeared while the profile was being saved; the export is kept as {part}",
                          f"rename {part} to a new name; neither file was overwritten", EXIT_OTHER) from None
        os.replace(part, target)
        return True
    try:
        part.unlink()
    except OSError:
        pass
    return True


class _Answer(io.RawIOBase):
    """What the server already sent, then the rest of it from the socket."""

    def __init__(self, sent, sock):
        self.sent, self.sock = bytearray(sent), sock

    def readable(self):
        return True

    def readinto(self, b):
        if self.sent:
            n = min(len(b), len(self.sent))
            b[:n] = self.sent[:n]
            del self.sent[:n]
            return n
        try:
            return self.sock.recv_into(b)
        except ConnectionResetError:
            return 0  # the server closed once it had answered


class _Answered:
    """Stands in for the socket so http.client reads an answer whose start
    was already taken off it."""

    def __init__(self, sent, sock):
        self.sent, self.sock = sent, sock

    def makefile(self, *_args, **_kw):
        return io.BufferedReader(_Answer(self.sent, self.sock))


def connection(url, timeout):
    """An http.client connection for url, through the proxy urllib would use.
    Returns it with the request target and any proxy header."""
    parts = urllib.parse.urlsplit(url)
    target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    ctx = ssl.create_default_context()
    proxy = urllib.request.getproxies().get(parts.scheme)
    if proxy and urllib.request.proxy_bypass(parts.hostname or ""):
        proxy = None
    if not proxy:
        if parts.scheme == "https":
            return http.client.HTTPSConnection(parts.hostname, parts.port, timeout=timeout, context=ctx), target, {}
        return http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout), target, {}
    pp = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
    auth = {}
    if pp.username is not None:
        login = urllib.parse.unquote(pp.username) + ":" + urllib.parse.unquote(pp.password or "")
        auth = {"Proxy-Authorization": "Basic " + base64.b64encode(login.encode()).decode()}
    if parts.scheme == "https":
        conn = http.client.HTTPSConnection(pp.hostname, pp.port or 80, timeout=timeout, context=ctx)
        conn.set_tunnel(parts.hostname, parts.port, headers=auth)
        return conn, target, {}
    return http.client.HTTPConnection(pp.hostname, pp.port or 80, timeout=timeout), url, auth


def answer_waiting(sock):
    """What the server sent while the file was still going out: bytes of its
    answer, b"" when nothing of an answer has come (TLS housekeeping), None
    when it closed."""
    saved = sock.gettimeout()
    sock.settimeout(0)
    try:
        data = sock.recv(1 << 16)
        return data if data else None
    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError, InterruptedError):
        return b""
    except ConnectionResetError:
        return None
    finally:
        sock.settimeout(saved)


SEND = 1 << 16


def upload(path, tok, f, headers, timeout=ARCHIVE_TIMEOUT):
    """POST a file and return the decoded answer, or raise Problem. The
    server may answer before the whole file is sent (a refusal, a file it
    won't take): that answer is read and reported, not taken for a network
    fault."""
    conn, target, extra = connection(API + path, timeout)
    try:
        try:
            conn.putrequest("POST", target, skip_accept_encoding=True)
            for k, v in {**extra, "authorization": "Bearer " + tok, **headers}.items():
                conn.putheader(k, v)
            conn.endheaders()
        except (OSError, http.client.HTTPException) as e:
            raise unreachable(e) from None
        sock, sent, cut = conn.sock, None, None
        deadline = time.monotonic() + timeout
        try:
            while True:
                pending = isinstance(sock, ssl.SSLSocket) and sock.pending()
                readable, writable, _ = select.select([sock], [sock], [], 0 if pending else max(0.0, deadline - time.monotonic()))
                if pending or readable:
                    sent = answer_waiting(sock)
                    if sent != b"":
                        break  # an answer came early, or the server closed
                    sent = None
                    if not writable:
                        continue
                if not writable:
                    if time.monotonic() >= deadline:
                        raise unreachable(TimeoutError("timed out sending the file"))
                    continue
                chunk = f.read(SEND)
                if not chunk:
                    break
                sock.sendall(chunk)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError) as e:
            cut = e  # the server stopped taking the file; its answer may be waiting
        try:
            if sent is not None or cut is not None:
                resp = http.client.HTTPResponse(_Answered(sent or b"", sock), method="POST")
                resp.begin()
            else:
                resp = conn.getresponse()
            status, reason = resp.status, resp.reason
            text = resp.read().decode(errors="replace")
        except (OSError, http.client.HTTPException) as e:
            raise unreachable(cut or e) from None
    finally:
        conn.close()
    try:
        payload = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError:
        payload = {"error": text.strip()[:200] or reason} if status >= 400 else {}
    if not isinstance(payload, dict):
        payload = {"error": str(payload)} if status >= 400 else {}
    if status >= 400:
        raise http_problem(status, payload)
    return payload


def import_profile(args, tok):
    if not args.file:
        raise Problem("import needs --file FILE", "name the profile file exported from a LiveLLM browser", EXIT_OTHER)
    src = Path(args.file)
    try:
        size = src.stat().st_size
        f = src.open("rb")
    except OSError as e:
        raise Problem(f"can't read {src}: {e.strerror}", "check the file name", EXIT_OTHER) from None
    headers = {"content-type": "application/octet-stream", "content-length": str(size), "accept": "application/json"}
    password = secret_env(args.password_env, "the file's password")
    if password:
        headers["x-profile-password"] = password
    path = f"{profile_path(args.id)}/import" + ("?force=1" if args.force else "")
    with f, may_place_profile():
        answer = upload(path, tok, f, headers)
    out(answer or {"imported": str(src), "into": args.id, "note": "its tabs closed while the profile was put in place"})


@contextlib.contextmanager
def may_place_profile():
    """Import and copy put a profile in a browser: a plain 403 is the right to
    change that browser (a copy also reads the one it copies from). A refusal
    no permission lifts, and a billing one, keeps its own answer."""
    try:
        yield
    except Problem as p:
        if (p.status == 403 and p.refusal not in WHO_ONLY and p.refusal != "payg_not_offered"
                and "profile" not in p.message.lower()):
            p.next = ("putting a profile in a browser needs Manage, or Create on a browser this agent made (a copy also needs "
                      "Connect on the browser it copies from): tell the user; a person changes what this agent may do on the "
                      "console's Agents page (for an API key, on the Keys page)")
        raise


def profile(args):
    tok = token()
    if args.action == "show":
        out(request("GET", profile_path(args.id), token=tok))
        return
    if not args.yes:
        why = {"snapshot": "its tabs close for a few seconds",
               "restore": "it replaces the browser's profile and its tabs close for a few seconds",
               "rm": "a snapshot can't be brought back",
               "export": "the file holds the browser's sign-ins",
               "import": "it replaces the browser's profile",
               "copy": "it replaces this browser's profile with the other's"}[args.action]
        rule = " (SKILL.md rule 10)" if args.action in ("export", "import", "copy") else ""
        raise Problem(f"profile {args.action} needs --yes", f"{why}: ask the user and wait for their agreement{rule}, then pass --yes",
                      EXIT_OTHER)
    if args.action in ("restore", "rm") and not args.snapshot:
        raise Problem("which snapshot?", f"llc.py profile show {args.id} lists them; pass --snapshot ID", EXIT_OTHER)
    snap = f"{profile_path(args.id)}/snapshots"
    if args.action == "snapshot":
        body = {"name": args.name} if args.name else {}
        out(request("POST", snap, body, token=tok, timeout=PROFILE_TIMEOUT))
    elif args.action == "restore":
        out(request("POST", f"{snap}/{urllib.parse.quote(args.snapshot)}/restore", {"keepCurrent": bool(args.keep_current)},
                    token=tok, timeout=PROFILE_TIMEOUT))
    elif args.action == "rm":
        request("DELETE", f"{snap}/{urllib.parse.quote(args.snapshot)}", token=tok)
        out({"deleted": args.snapshot, "of": args.id})
    elif args.action == "export":
        export_profile(args, tok)
    elif args.action == "import":
        import_profile(args, tok)
    else:  # copy
        if not args.source:
            raise Problem("copy needs --from BROWSER", "name the browser whose profile to copy", EXIT_OTHER)
        body = {"from": args.source}
        if args.snapshot:
            body["snapshot"] = args.snapshot
        with may_place_profile():
            answer = request("POST", f"{profile_path(args.id)}/copy", body, token=tok, timeout=ARCHIVE_TIMEOUT)
        out(answer or {"copied": args.source, "into": args.id})


def cookies(args):
    """Add cookies to a running browser. The values are never printed."""
    if not args.yes:
        raise Problem("cookies needs --yes", "cookies are sign-ins: add only the ones the user gave you, ask the user and wait for "
                      "their agreement (SKILL.md rule 10), then pass --yes", EXIT_OTHER)
    items = read_json_file(args.json, "the cookies")
    if isinstance(items, dict) and isinstance(items.get("cookies"), list):
        items = items["cookies"]
    if not isinstance(items, list) or not items:
        raise Problem("the file should hold a JSON list of cookies: [{\"name\", \"value\", \"domain\", \"path\"}, ...]",
                      "fix the file", EXIT_OTHER)
    answer = request("POST", f"{workload_path(args.id)}/cookies", items, token=token())
    result = {"added": len(items), "to": args.id, **({k: v for k, v in answer.items() if k != "cookies"} if isinstance(answer, dict) else {})}
    if isinstance(result.get("dropped"), int) and result["dropped"] > 0:
        # a Camoufox browser leaves out what Firefox refuses (a SameSite=None
        # cookie without Secure, for one); the values are still never printed
        result["note"] = f"{result['dropped']} of the cookies were not taken: the browser refuses them as they are"
    out(result)


def engines(_args):
    """The browser engines this LiveLLM offers: Chrome, and Camoufox where it is offered.
    Asked with the sign-in or key when there is one; without one, or with one
    the list won't take, the public list."""
    path = "/v1/browsers/engines"
    try:
        tok = token()
    except Problem:
        tok = None  # not signed in: the public list
    try:
        try:
            answer = request("GET", path, token=tok)
        except Problem as p:
            if not tok or p.status not in (401, 403):
                raise
            answer = request("GET", path)  # a sign-in this list won't take: the public list
    except Problem as p:
        if p.status != 404:
            raise
        # a LiveLLM from before engines: its browsers are all Chrome
        answer = {"engines": [{"id": "chrome", "name": "Chrome", "protocol": "cdp", "default": True}],
                  "note": "this LiveLLM offers only Chrome browsers"}
    out(answer)


def locales(_args):
    """The languages a browser can take, and the time zone names."""
    out(request("GET", "/v1/browsers/locales"))


def backups_path(wid):
    return f"{workload_path(wid)}/backups"


def take_backup(args):
    """Back up a machine or a database now. A machine's is live unless --clean
    (the machine must be stopped); a database's is a full copy."""
    body = {}
    if args.clean:
        body["mode"] = "clean"
    if args.name:
        body["name"] = args.name
    res = request("POST", backups_path(args.id), body, token=token())
    out(res or {"backingUp": args.id, "next": f"llc.py backups {args.id}"})


def restore_body(new_id, at, password, place=None):
    """What a database's restore sends: the new database's id and password,
    a moment when it restores to a minute rather than to the end of the
    backup, and where the new database runs (automatic when left out, never
    copied from the original)."""
    body = {"id": new_id, "credentials": {"password": password}}
    if at:
        body["pointInTime"] = at
    if place:
        body["placement"] = place
    return body


def restore(args):
    """A database restores into a NEW database and keeps running as it is; a
    machine goes back in place and has to be stopped first."""
    host, region = getattr(args, "host", None), getattr(args, "region", None)
    place = placement(host, region)  # refuses both before anything is sent
    tok = token()
    spec = request("GET", "/v1/workspace", token=tok).get("spec", {})
    w = next((x for x in spec.get("workloads", []) if x.get("id") == args.id), None)
    if w is None:
        raise Problem(f"no resource {args.id}", "run: llc.py ls, the id is probably wrong", EXIT_OTHER)
    kind = w.get("type", "")
    path = f"{backups_path(args.id)}/{urllib.parse.quote(args.backup)}/restore"
    if kind.startswith("vm-"):
        if args.as_id or args.at or args.password_env or place:
            raise Problem("a machine restores in place", "drop --as, --at, --password-env, --host and --region", EXIT_OTHER)
        res = request("POST", path, token=tok)
        out(res or {"restoring": args.backup, "to": args.id, "next": f"llc.py start {args.id} once it is done"})
        return
    if kind != "storage":
        raise Problem(f"{args.id} has no backups", "only machines and databases have backups", EXIT_OTHER)
    if (w.get("storage") or {}).get("engine") == "s3":
        raise Problem(f"{args.id} is an object storage: it has no backups yet",
                      NO_S3_BACKUPS, EXIT_OTHER)
    if not args.as_id:
        raise Problem(f"a database restores into a new one; {args.id} keeps running as it is",
                      f"pass --as NEW-ID, e.g. --as {args.id}-restored", EXIT_OTHER)
    password = os.environ.get(args.password_env or "", "")
    if not password:
        raise Problem("the new database needs a password",
                      "generate one, put it in an environment variable and pass --password-env VAR", EXIT_OTHER)
    res = request("POST", path, restore_body(args.as_id, args.at, password, place), token=tok) or {}
    res.setdefault("id", args.as_id)
    res["next"] = f"llc.py wait {args.as_id}"
    out(res)


def build(args):
    """Build an app from its repository; with --wait, follow that build until
    it is live or has failed."""
    tok = token()
    started = request("POST", f"{workload_path(args.id)}/build", {}, token=tok) or {}
    if not args.wait:
        out({"building": args.id, "buildId": started.get("buildId", ""),
             "next": f"llc.py progress {args.id}, or build {args.id} --wait"})
        return
    want, deadline = started.get("buildId", ""), time.time() + args.timeout
    while True:
        p = request("GET", f"{workload_path(args.id)}/build-progress", token=tok)
        ours = not want or not p.get("buildId") or p.get("buildId") == want
        if ours and p.get("failed"):
            tail = [l.get("body", "") for l in (p.get("logs") or [])][-20:]
            raise Problem(f"the build failed: {p.get('message', '')}\n" + "\n".join(tail),
                          "read the log lines, fix the repository, then build again", EXIT_OTHER, 422)
        if ours and p.get("done"):
            out({"id": args.id, "live": True, "buildId": p.get("buildId"), "commit": p.get("commit")})
            return
        if ours and p.get("stage") == "none":
            raise Problem(f"{args.id} isn't built from a repository", "only an app with a Git source builds", EXIT_OTHER)
        if time.time() > deadline:
            raise Problem(f"the build isn't live yet ({p.get('stage')}: {p.get('message', '')})",
                          f"llc.py progress {args.id} later; don't start another build", EXIT_NOT_READY)
        time.sleep(BUILD_POLL)


BUILD_POLL = 10


def find_template(ref, tok):
    items = request("GET", "/v1/templates", token=tok).get("templates") or []
    for t in items:
        if t.get("id") == ref:
            return t
    named = [t for t in items if t.get("name") == ref]
    if len(named) == 1:
        return named[0]
    if not named:
        raise Problem(f"no template {ref}", "llc.py templates lists them", EXIT_OTHER)
    raise Problem(f"{len(named)} templates are called {ref}", "use the id from llc.py templates", EXIT_OTHER)


# What a create from a template takes besides the new id: the secrets the
# template left out, and where everything it makes runs. Anything else would
# be dropped without a word.
TEMPLATE_BODY_KEYS = {"secretEnv", "imagePassword", "gitToken", "portPasswords", "credentials", "services", "placement"}


def stack_services(t, with_secret=None):
    """The names of a Composable App template's services (those with the secret env name)."""
    names = []
    for sv in ((t.get("config") or {}).get("stack") or {}).get("services") or []:
        env = [e.get("name") for e in ((sv.get("pod") or {}).get("secretEnv") or [])]
        if sv.get("name") and (with_secret is None or with_secret in env):
            names.append(sv["name"])
    return names


def set_path(body, parts, value, path):
    m = body
    for i, k in enumerate(parts):
        if not k:
            raise Problem(f"--secret {path}: an empty name in the path", "fix the path", EXIT_OTHER)
        if i == len(parts) - 1:
            m[k] = value
            return
        if k in m and not isinstance(m[k], dict):
            raise Problem(f"--secret {path}: {'.'.join(parts[:i + 1])} already holds a value", "fix the path", EXIT_OTHER)
        m = m.setdefault(k, {})


def secret_path(path):
    """A --secret path split at its dots, a port password's username kept
    whole: a username may hold dots (alice.smith, a@b.com); service, port and
    secret env names never do."""
    parts = path.split(".")
    if parts[0] == "portPasswords":
        return path.split(".", 2)
    if parts[0] == "services" and len(parts) > 2 and parts[2] == "portPasswords":
        return path.split(".", 4)
    return parts


def put_secret(body, t, path, value):
    """One --secret into the create body. A path is what a refusal lists as
    missing (secretEnv.API_KEY, imagePassword, credentials.password,
    portPasswords.http.alice, services.web.secretEnv.API_KEY); a bare name is a
    secret env value. In a Composable App's template a secret belongs to a
    service: without services.<name> it goes to each service that has that
    secret env name, or to the only service there is."""
    parts = secret_path(path)
    if len(parts) == 1 and path in TEMPLATE_BODY_KEYS and path not in ("imagePassword", "gitToken"):
        raise Problem(f"--secret {path}: say what in it, e.g. {path}.NAME=…", "fix the path", EXIT_OTHER)
    if len(parts) == 1 and path not in TEMPLATE_BODY_KEYS:
        parts = ["secretEnv", path]
    if t.get("kind") != "stack":
        if parts[0] == "services":
            raise Problem(f"--secret {path}: {t.get('name')} isn't a Composable App's template", "leave out services.<name>", EXIT_OTHER)
        set_path(body, parts, value, path)
        return
    if parts[0] == "services":
        set_path(body, parts, value, path)
        return
    if parts[0] == "secretEnv" and len(parts) == 2:
        svcs = stack_services(t, parts[1])
        if not svcs:
            raise Problem(f"--secret {path}: no service of the template {t.get('name')} has a secret {parts[1]}",
                          f"llc.py template show {t.get('id')} lists what each service needs", EXIT_OTHER)
    else:
        svcs = stack_services(t)
        if len(svcs) != 1:
            raise Problem(f"--secret {path}: say which service it is for",
                          f"services.<name>.{path}=…, the services being {', '.join(svcs)}", EXIT_OTHER)
    for svc in svcs:
        set_path(body, ["services", svc] + parts, value, path)


def secret_flags(missing):
    """The flags that give the secrets a template still needs, each value from a variable."""
    flags = []
    for m in missing:
        name = m[len("secretEnv."):] if m.startswith("secretEnv.") and m.count(".") == 1 else m
        flags.append(f"--secret-env {name}=VAR")
    return " ".join(flags)


def template_create_body(t, new_id, secrets, secret_envs, json_file, place=None):
    """What a create from a template sends: the new id, the secrets it left
    out, and `place` (where everything it makes runs) when given. Without a
    location the template's own is kept; {"strategy": "auto"} makes them
    automatic."""
    body = {}
    if json_file:
        body = json.loads(Path(json_file).read_text())
        if not isinstance(body, dict):
            raise Problem("the file should hold a JSON object with the secrets", "fix the file", EXIT_OTHER)
        for k in body:
            if k not in TEMPLATE_BODY_KEYS:
                raise Problem(f"{json_file}: {k!r} can't be given here — a create from a template takes only the secrets it needs "
                              "(secretEnv, imagePassword, gitToken, portPasswords, credentials, services) and where it runs (placement)",
                              f"create it, then change settings with llc.py set {new_id} --json FILE --yes", EXIT_OTHER)
            if k == "placement":
                if not isinstance(body[k], dict) or not body[k].get("strategy"):
                    raise Problem(f"{json_file}: placement states its strategy here",
                                  'use {"strategy": "region", "region": R}, {"strategy": "host", "host": H} '
                                  'or {"strategy": "auto"}', EXIT_OTHER)
                if place:
                    raise Problem(f"{json_file}: placement is in the file", "leave out --host, --region and --automatic", EXIT_OTHER)
                continue
            if (t.get("kind") == "stack") != (k == "services"):
                raise Problem(f"{json_file}: {k!r} doesn't fit a template of kind {t.get('kind')}",
                              "a Composable App's secrets go under services.<name>; any other template's at the top", EXIT_OTHER)
    given = []
    for s in secrets or []:
        path, eq, value = s.partition("=")
        if not eq or not path:
            raise Problem(f"--secret takes PATH=VALUE, got {path!r}", "fix the flag", EXIT_OTHER)
        given.append((path, value))
    for s in secret_envs or []:
        path, eq, var = s.partition("=")
        if not eq or not path or not var:
            raise Problem(f"--secret-env takes PATH=VAR (the variable holding the value), got {s!r}", "fix the flag", EXIT_OTHER)
        if not os.environ.get(var):
            raise Problem(f"--secret-env {path}: the variable {var} is empty or unset", f"set {var} first", EXIT_OTHER)
        given.append((path, os.environ[var]))
    for path, value in given:
        put_secret(body, t, path, value)
    if place:
        body["placement"] = place
    body["name" if t.get("kind") == "stack" else "id"] = new_id
    return body


def template_placement(args):
    """Where a create from a template puts what it makes: --host, --region,
    --automatic ({"strategy": "auto"}: it must be sent, or the template's own
    location is kept), or None to keep the template's."""
    place = placement(getattr(args, "host", None), getattr(args, "region", None))
    if getattr(args, "automatic", False):
        if place:
            raise Problem("--automatic, --host or --region: one of them", "pick one", EXIT_OTHER)
        return {"strategy": "auto"}
    return place


def template(args):
    # a location is for use only, and refused before anything is sent
    if args.action != "use" and (getattr(args, "host", None) is not None or getattr(args, "region", None) is not None
                                 or getattr(args, "automatic", False)):
        raise Problem("--host, --region and --automatic are for use", f"llc.py template use {args.ref} NEW-ID --region R --yes", EXIT_OTHER)
    place = template_placement(args) if args.action == "use" else None
    tok = token()
    if args.action == "save":
        if not args.source:
            raise Problem("save which resource?", f"llc.py template save {args.ref} --from ID", EXIT_OTHER)
        # LiveLLM reads the resource's settings, never a secret: an app of a
        # Composable App saves the whole app, with its databases and links
        body = {"name": args.ref, "from": args.source}
        if args.description:
            body["description"] = args.description
        out(request("POST", "/v1/templates", body, token=tok))
        return
    t = find_template(args.ref, tok)
    if args.action == "show":
        out(t)
        return
    if args.action == "rm":
        if not args.yes:
            raise Problem("deleting a template needs --yes", "ask the user first", EXIT_OTHER)
        request("DELETE", f"/v1/templates/{urllib.parse.quote(t['id'])}", token=tok)
        out({"deleted": t["id"], "name": t.get("name")})
        return
    # use: a new resource from the template, with the secrets it left out
    if not args.new_id or not args.yes:
        raise Problem("a new resource needs its id and --yes",
                      f"llc.py template use {args.ref} NEW-ID [--secret-env NAME=VAR] --yes, once the user asked for it", EXIT_OTHER)
    body = template_create_body(t, args.new_id, args.secret, args.secret_env, args.json, place)
    try:
        made = request("POST", f"/v1/templates/{urllib.parse.quote(t['id'])}/create", body, token=tok)
    except Problem as p:
        if p.missing:
            p.next = ("put each value in an environment variable (generate a password, ask the user for a key) and run it "
                      "again with " + secret_flags(p.missing))
        template_cores(p, t, args.new_id)
        raise
    created = made.get("created") or [args.new_id]
    answer = {"created": created if t.get("kind") == "stack" else args.new_id, "type": t["kind"], "template": t.get("name"),
              "next": f"llc.py wait {created[0]}"}
    if made.get("databases"):
        answer["databases"] = made["databases"]
    out(answer)


def activity(args):
    q = {k: v for k, v in (("actor", args.actor), ("limit", args.limit), ("before", args.before)) if v}
    if args.object:
        q["object"] = args.object if ":" in args.object else "workload:" + args.object
    path = "/v1/activity" + ("?" + urllib.parse.urlencode(q) if q else "")
    out(request("GET", path, token=token()))


def monitoring(args):
    if not args.id:
        out(request("GET", "/v1/monitoring", token=token()))
        return
    path = f"{workload_path(args.id)}/monitor" + (f"?range={urllib.parse.quote(args.range)}" if args.range else "")
    out(request("GET", path, token=token()))


def alerts_path(wid):
    return f"{workload_path(wid)}/alert-settings"


# Alert settings are the workspace owners' to say: an agent sign-in reads them
# and is always refused a change, whatever its permissions, and a member's key
# is refused too (owners_only). The generic 403 advice (a permission on the
# Agents page) would send the user to something that can't help.
ALERTS_OWNERS_NEXT = ("only the workspace's owners change alert settings, and no permission lets an agent: tell the user, "
                      "and stop; an owner changes them in the console (the resource's Monitor tab, Alerts) or with an "
                      "owner's API key")

ALERT_KINDS = ("down", "cpu", "memory", "disk", "gpu")
LEVELED_KINDS = ("cpu", "memory", "disk")


def alerts_problem(p, wid, change=False):
    """A refusal of the alert-settings routes, worded for what it means: a
    LiveLLM without them (its router's 404 page, which names no resource), a 422
    with the part it names, and a change's 403, which only an owner gets
    past."""
    low = p.message.lower()
    names_one = any(w in low for w in ("workload", "workspace", "not found")) or wid in p.message
    if p.status == 404 and ("page not found" in low or not names_one):
        return Problem("alert settings aren't available on this LiveLLM",
                       "tell the user; every resource there gets the usual alerts, and llc.py monitoring still shows "
                       "them", EXIT_USER, 404)
    q = None
    if p.status == 422:
        field = p.payload.get("field")
        if isinstance(field, str) and field:
            parts = field.split(".")
            flag = f"--{parts[1]}" if len(parts) > 1 and parts[0] == "settings" and parts[1] in ALERT_KINDS else ""
            q = Problem(f"{p.message} (field {field})",
                        (f"fix {flag} as the message says" if flag else "fix the field the message names")
                        + "; do not retry unchanged", EXIT_OTHER, 422)
    elif change and p.status == 403 and p.refusal in ("", "owners_only"):
        q = Problem(p.message, ALERTS_OWNERS_NEXT, EXIT_USER, 403)
    if q is None:
        return p
    q.refusal, q.payload, q.oauth = p.refusal, p.payload, p.oauth
    return q


def alert_value(kind, text):
    """One flag's value as the API takes it: usual, off, or a level (cpu,
    memory and disk only). The API judges the level's range."""
    word = str(text).strip().lower()
    if word in ("usual", "off"):
        return {"mode": word}
    if kind in LEVELED_KINDS:
        try:
            return {"mode": "level", "level": int(word.rstrip("%"))}
        except ValueError:
            pass
        raise Problem(f"--{kind} takes usual, off or a whole percent from 50 to 99, not {text!r}",
                      f"fix --{kind}", EXIT_OTHER)
    raise Problem(f"--{kind} takes usual or off, not {text!r}", f"fix --{kind}", EXIT_OTHER)


def alerts(args):
    """A resource's alert settings: the platform's levels (usual), the kinds
    of alert that apply to it, and each kind's setting."""
    try:
        out(request("GET", alerts_path(args.id), token=token()))
    except Problem as p:
        raise alerts_problem(p, args.id) from None


def alerts_set(args):
    """Change only the kinds named; a kind left out keeps what it has."""
    settings = {k: alert_value(k, getattr(args, k)) for k in ALERT_KINDS if getattr(args, k, None) is not None}
    if not settings:
        raise Problem("name at least one kind of alert to change", "add --down, --cpu, --memory, --disk or --gpu",
                      EXIT_OTHER)
    try:
        out(request("PUT", alerts_path(args.id), {"settings": settings}, token=token()))
    except Problem as p:
        raise alerts_problem(p, args.id, change=True) from None


# --- A machine's NVIDIA driver --------------------------------------------------
#
# Every machine made on LiveLLM API 0.101.9 or newer installs the NVIDIA
# driver by itself when it has an NVIDIA card (Ubuntu, Debian, Fedora and
# Windows), at its first start and after each kernel update. gpu-driver reads
# where that is; gpu-driver-install puts the program on a machine made before
# it, or tries a failed install again. The install runs in the machine (up to
# 20 minutes); the platform never restarts the machine for it.

DRIVER_NEXT = {
    "restart-needed": "tell the user the driver is installed and the machine needs one restart to finish; restart it "
                      "only if they agree (llc.py restart ID)",
    "failed": "tell the user, with the log; llc.py gpu-driver-install ID --yes tries again",
    "not-installed": "llc.py gpu-driver-install ID --yes puts the driver program on it (a machine made before it)",
    "installing": "wait; read it again in a few minutes (an install takes up to 20 minutes)",
    "pending": "wait a minute and read it again",
}


def gpu_driver_path(wid):
    return f"{workload_path(wid)}/gpu-driver"


def gpu_driver_problem(p):
    """A LiveLLM without the driver routes (its router's 404 page) says so;
    everything else keeps the API's words."""
    if p.status == 404 and "page not found" in p.message.lower():
        return Problem("the NVIDIA driver isn't available on this LiveLLM",
                       "tell the user; it needs LiveLLM API 0.101.9 or newer", EXIT_USER, 404)
    return p


def with_driver_next(answer, wid):
    nxt = DRIVER_NEXT.get((answer or {}).get("state"))
    if nxt:
        answer = dict(answer, next=nxt.replace("ID", wid))
    return answer


def gpu_driver(args):
    """A machine's NVIDIA driver: its state, a detail and the end of its log."""
    try:
        out(with_driver_next(request("GET", gpu_driver_path(args.id), token=token(), timeout=180), args.id))
    except Problem as p:
        raise gpu_driver_problem(p) from None


def gpu_driver_install(args):
    """Put the NVIDIA driver program on a running machine and start it; it
    answers at once (installing)."""
    try:
        res = request("POST", gpu_driver_path(args.id), token=token(), timeout=300)
    except Problem as p:
        raise gpu_driver_problem(p) from None
    res = dict(res or {}, next=f"llc.py gpu-driver {args.id} in a few minutes shows how it goes")
    out(res)


# --- A Windows machine's screen server -----------------------------------------
#
# A Windows machine with a GPU draws its desktop on the card, which the
# machine's built-in screen doesn't show; the screen server inside it shows
# that desktop instead. Every Windows machine made on LiveLLM API 0.103.7 or
# newer has it; screen-server-install puts it on one made before, or tries a
# failed install again. Nothing restarts.

SCREEN_NEXT = {
    "none": "llc.py screen-server-install ID --yes puts it on the machine (one made before it); nothing restarts",
    "failed": "tell the user, with the detail and log; llc.py screen-server-install ID --yes tries again",
    "installing": "wait; read it again in a few minutes",
}


def screen_server_path(wid):
    return f"{workload_path(wid)}/screen-server"


def screen_server_problem(p, wid):
    """A LiveLLM without the routes (its router's 404 page) says so; a machine
    LiveLLM can't get onto yet (409 machine_unreachable) needs one restart,
    the user's call; a stopped or still-installing machine (409
    machine_stopped) is started or waited for, never retried as is;
    everything else keeps the API's words."""
    if p.status == 404 and "page not found" in p.message.lower():
        return Problem("the screen server isn't available on this LiveLLM",
                       "tell the user; it needs LiveLLM API 0.103.7 or newer", EXIT_USER, 404)
    if p.status == 409 and p.refusal == "machine_unreachable":
        return Problem(p.message, f"LiveLLM can't get onto this machine yet: ask the user whether to restart it once "
                       f"(llc.py restart {wid} --yes), then run this again; never restart it without their go",
                       EXIT_USER, 409)
    if p.status == 409 and p.refusal == "machine_stopped":
        return Problem(p.message, f"start it first (llc.py start {wid}), or wait for its Windows install to finish "
                       f"(llc.py wait {wid}), then run this again", EXIT_USER, 409)
    return p


def with_screen_next(answer, wid):
    nxt = SCREEN_NEXT.get((answer or {}).get("state"))
    if nxt:
        answer = dict(answer, next=nxt.replace("ID", wid))
    return answer


def screen_server(args):
    """A Windows machine's screen server: its state, a detail and the end of
    its log."""
    try:
        out(with_screen_next(request("GET", screen_server_path(args.id), token=token(), timeout=180), args.id))
    except Problem as p:
        raise screen_server_problem(p, args.id) from None


def screen_server_install(args):
    """Put the screen server on a running Windows machine and start it; the
    answer comes in about a minute (installing)."""
    try:
        res = request("POST", screen_server_path(args.id), token=token(), timeout=300)
    except Problem as p:
        raise screen_server_problem(p, args.id) from None
    out(dict(res or {}, next=f"llc.py screen-server {args.id} in a few minutes shows how it goes"))


# --- GPUs: rented by the minute, or booked for whole hours ------------------
#
# Renting spends the user's money, so every command that rents, books, extends
# or cancels needs --yes (the user agreed, after hearing the price), and a
# cancel the API says is charged in full is sent again with its confirm only
# with --confirm-charge (the user agreed to that charge too). Reads are open to
# any key and agent; renting needs a person, or an API key with the billing
# permission: an agent sign-in never rents.

GPU_USES = ("machine", "apps")

GPU_AGENT_NEXT = ("an agent sign-in can never rent GPUs, whatever its permissions: tell the user, and stop; they rent it "
                  "in the LiveLLM console (GPUs), or give you an API key with the billing permission (LIVELLM_API_KEY)")
GPU_KEY_NEXT = ("this API key can't rent GPUs: tell the user, and stop; a person gives the key the billing permission on "
                "the console's Keys page, or rents the GPU in the console")
GPU_PAYG_NEXT = ("GPUs are always pay as you go, and it is off: tell the user, and stop; they turn it on on the console's "
                 "Billing page; it costs them money, so they decide")
GPU_MAYBE_MADE_NEXT = ("no answer came back, so the change may have been made: run llc.py gpus and look before sending "
                       "it again; never rent or extend twice")


def gpus_path(*parts):
    return "/v1/gpus" + "".join("/" + urllib.parse.quote(str(x), safe="") for x in parts)


def gpu_problem(p, write=False):
    """A refusal of the GPU routes, worded for what it means: a LiveLLM
    without GPUs or without renting (404: an unknown rental is a 422 there),
    who may not rent (an agent sign-in, a key without billing: a 403 with no
    code), pay as you go off, and an answer lost on the way back."""
    q = None
    if p.status == 404:
        if write:
            q = Problem("GPU renting isn't offered on this LiveLLM", "tell the user, and stop; leave gpu out of what you "
                        "make (llc.py gpus lists any GPU the workspace already has)", EXIT_USER, 404)
        else:
            q = Problem("GPUs aren't offered on this LiveLLM", "tell the user if they wanted one, and leave gpu out",
                        EXIT_USER, 404)
    elif write and p.status == 403 and not p.refusal:
        q = Problem(p.message, GPU_KEY_NEXT if API_KEY else GPU_AGENT_NEXT, EXIT_USER, 403)
    elif write and p.status == 402 and p.refusal == "payg_off":
        q = Problem(p.message, GPU_PAYG_NEXT, EXIT_USER, 402)
    elif write and not p.refusal and (p.status is None or p.status >= 500):
        q = Problem(p.message, GPU_MAYBE_MADE_NEXT, EXIT_OTHER, p.status)
    if q is None:
        return p
    q.refusal, q.payload, q.oauth = p.refusal, p.payload, p.oauth
    return q


def gpu_call(method, path, body=None, write=False):
    try:
        return request(method, path, body, token=token())
    except Problem as p:
        raise gpu_problem(p, write) from None


def gpu_location(args):
    host, region = getattr(args, "host", None), getattr(args, "region", None)
    if host and region:
        raise Problem("name a host or a region, not both", "drop one of --host and --region", EXIT_OTHER)
    if host:
        return {"mode": "host", "host": host}
    if region:
        return {"mode": "region", "region": region}
    return None


def gpu_cards(text):
    """--cards rtx5090=2,h100=1: how many GPUs of each model, on one server."""
    cards = {}
    for part in split_names(text):
        model, _, n = part.partition("=")
        try:
            count = int(n) if n else 1
        except ValueError:
            count = 0
        if not model or count < 1:
            raise Problem(f"--cards takes MODEL=COUNT pairs such as rtx5090=2, not {part!r}", "fix --cards", EXIT_OTHER)
        cards[model] = cards.get(model, 0) + count
    if not cards:
        raise Problem("--cards names no GPU", "fix --cards, for example rtx5090=2", EXIT_OTHER)
    return cards


def gpu_body(args, rent=False):
    """The body of a rental, and of gpu-fit (its dry run): one GPU (--model),
    several on one server (--cards), or clusters from a file (--json); now, or
    booked (--start and --end, whole UTC hours)."""
    picked = [f for f, v in (("--model", args.model), ("--cards", args.cards), ("--json", args.json)) if v]
    if len(picked) != 1:
        raise Problem("name what to rent with one of --model (one GPU), --cards (several on one server) or --json "
                      "(clusters)" if not picked else f"{' and '.join(picked)} don't go together",
                      "llc.py gpu-models lists the models", EXIT_OTHER)
    location = gpu_location(args)
    target = None
    if rent and (args.machine or args.apps):
        if not args.start:
            raise Problem("--machine and --apps name what a booking gets at its start",
                          "for a GPU rented now, give it to the machine or the apps with llc.py set once it is ready "
                          "(its gpu field), and leave --machine and --apps out", EXIT_OTHER)
        if args.machine and args.apps:
            raise Problem("a GPU goes to one machine, or to apps, not both", "drop --machine or --apps", EXIT_OTHER)
        target = {"machine": args.machine} if args.machine else {"apps": split_names(args.apps)}
    if args.json:
        if location or target or args.use:
            raise Problem("with --json each cluster says its own use, location and target",
                          "put them in the file's clusters, and leave --use, --host, --region, --machine and --apps out",
                          EXIT_OTHER)
        data = read_json_file(args.json, "the clusters")
        extra = sorted(k for k in data if k != "clusters") if isinstance(data, dict) else []
        if extra:
            # hours or a model in the file would otherwise be dropped, and a
            # booking sent as a rental now with no end
            raise Problem(f"{args.json} holds {', '.join(extra)} beside clusters, which this command doesn't read from "
                          "the file", "keep only clusters in the file; hours go in --start and --end", EXIT_OTHER)
        clusters = data if isinstance(data, list) else data.get("clusters") if isinstance(data, dict) else None
        if not isinstance(clusters, list) or not clusters or not all(isinstance(c, dict) for c in clusters):
            raise Problem(f"{args.json} should hold a list of clusters, or {{\"clusters\": [...]}}, each "
                          "{\"use\": \"machine\" or \"apps\", \"cards\": {\"MODEL\": COUNT}}", "fix the file", EXIT_OTHER)
        body = {"clusters": clusters}
    else:
        if args.use not in GPU_USES:
            raise Problem("say what gets the GPU: --use machine (one machine has it whole) or --use apps (apps and "
                          "Desktop Apps share it)", "add --use", EXIT_OTHER)
        if args.model:
            body = {"model": args.model, "use": args.use}
            if location:
                body["location"] = location
            if target:
                body["target"] = target
        else:
            cluster = {"use": args.use, "cards": gpu_cards(args.cards)}
            if location:
                cluster["location"] = location
            if target:
                cluster["target"] = target
            body = {"clusters": [cluster]}
    if args.start and not args.end:
        raise Problem("a booking needs its end too", "add --end (a whole UTC hour after --start)", EXIT_OTHER)
    if args.start:
        body["startsAt"] = args.start
    if args.end:
        body["endsAt"] = args.end
    return body


def gpu_models(args):
    """Every GPU model with its price an hour, how many are free now, and with
    --from and --to the free GPUs in each of those hours."""
    query = {k: v for k, v in (("from", args.from_), ("to", args.to), ("use", args.use)) if v}
    if bool(args.from_) != bool(args.to):
        raise Problem("--from and --to go together", "add the other one (whole UTC hours, at most 14 days apart)",
                      EXIT_OTHER)
    path = gpus_path("models") + ("?" + urllib.parse.urlencode(query) if query else "")
    out(gpu_call("GET", path))


def gpus_list(_args):
    """The workspace's GPUs: rentals booked, running, and ended in the last 30
    days, each with its id, use, phase, end, what uses it and its charge this
    month."""
    out(gpu_call("GET", gpus_path()))


def gpu_fit(args):
    """What would fit, never rented: the same choice as gpu-rent."""
    out(gpu_call("POST", gpus_path("fit"), gpu_body(args)))


def gpu_rent(args):
    body = gpu_body(args, rent=True)
    answer = gpu_call("POST", gpus_path(), body, write=True)
    rentals = answer.get("clusters") or ([answer["rental"]] if answer.get("rental") else [])
    ids = [r.get("id") for r in rentals if isinstance(r, dict) and r.get("id")]
    first = ids[0] if ids else "ID"
    if args.start:
        answer["next"] = (f"booked: every booked hour is charged from its start, used or not; cancelling more than 24 "
                          f"hours before its start is free (llc.py gpu-release {first} --yes), later it is charged in full")
    else:
        answer["next"] = (f"charged by the minute until it ends or is released (llc.py gpu-release {first} --yes); "
                          f"llc.py gpus until its phase is ready, then give it to what the user named, with their "
                          f"agreement: llc.py set ID --json FILE --yes with {{\"vm\": {{\"gpu\": \"{first}\"}}}} for a "
                          f"machine, {{\"pod\": {{\"gpu\": \"{first}\"}}}} for an app, {{\"desktop\": {{\"gpu\": "
                          f"\"{first}\"}}}} for a Desktop App")
    out(answer)


def gpu_extend(args):
    """A later end for a booking or a running rental (every GPU of a
    cluster), if its GPUs are free for the added hours."""
    out(gpu_call("PATCH", gpus_path(args.id), {"endsAt": args.end}, write=True))


def gpu_use(args):
    """From machine to apps or back, at most once an hour, with nothing using
    it. The answer's phase says whether the GPU is getting ready."""
    answer = gpu_call("POST", gpus_path(args.id, "use"), {"use": args.use}, write=True)
    phase = (answer.get("rental") or {}).get("phase", "")
    if str(phase).startswith("switching"):
        answer["next"] = f"the GPU is getting ready for its new use: llc.py gpus until {args.id}'s phase is ready"
    out(answer)


def gpu_charged_cancel(p, what):
    return Problem(p.message, f"{what} now is charged in full (it starts within a day): tell the user what it costs "
                   f"(every hour booked, at the price llc.py gpu-models shows) and ask; only with their agreement run "
                   f"the same command again with --confirm-charge", EXIT_USER, 428)


def gpu_delete(path, confirm, may_charge, what):
    """A delete that is free, or charged in full once the API says so (428):
    sent with no body first; again with its confirm only with --confirm-charge."""
    try:
        return gpu_call("DELETE", path, write=True)
    except Problem as p:
        if p.status != 428:
            raise
        if not may_charge:
            q = gpu_charged_cancel(p, what)
            q.refusal, q.payload = p.refusal, p.payload
            raise q from None
    return gpu_call("DELETE", path, {"confirm": confirm}, write=True)


def gpu_release(args):
    """Release a running rental (charging stops now), or cancel a booking."""
    out(gpu_delete(gpus_path(args.id), args.id, args.confirm_charge, "cancelling this booking"))


def gpu_remove_card(args):
    """Take one GPU off a cluster of several (one that isn't working, say),
    while nothing runs on the cluster; the rest stay."""
    out(gpu_delete(gpus_path(args.id, "cards", args.card), args.card, args.confirm_charge,
                   "taking this booked GPU off"))


# A delete clears away what belonged to the resource before it answers, which
# can take a while; hanging up early could leave some of it behind.
RM_TIMEOUT = 180


def workspace_workloads(tok):
    return request("GET", "/v1/workspace", token=tok).get("spec", {}).get("workloads", [])


def rm(args):
    tok = token()
    q = {k: "true" for k, on in (("force", args.force), ("withDatabases", args.with_databases)) if on}
    path = workload_path(args.id) + ("?" + urllib.parse.urlencode(q) if q else "")
    # the databases made with the app, to say which went should the answer be lost
    made_with = []
    if args.with_databases:
        made_with = [w["id"] for w in workspace_workloads(tok)
                     if args.id in ((w.get("storage") or {}).get("createdWith") or [])]
    try:
        gone = request("DELETE", path, token=tok, timeout=RM_TIMEOUT)
    except Problem as p:
        if p.status is not None:
            raise  # refused: nothing was deleted
        # no answer came back; LiveLLM may have done it all the same: look
        left = {w["id"] for w in workspace_workloads(tok)}
        if args.id in left:
            raise
        answer = {"deleted": args.id, "note": "LiveLLM's answer was lost on the way; the workspace shows it deleted"}
        if args.with_databases:
            answer["databases"] = {"deleted": [d for d in made_with if d not in left],
                                   "kept": [d for d in made_with if d in left]}
        out(answer)
        return
    answer = {"deleted": args.id}
    if isinstance(gone, dict) and gone.get("databases"):
        answer["databases"] = gone["databases"]  # {deleted, kept}
    out(answer)


def main():
    p = argparse.ArgumentParser(prog="llc.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    login_p = sub.add_parser("login", help="sign this agent in: prints a link for the user; run it again once they allow it")
    login_p.add_argument("--access", choices=["use", "create", "full"], default=None,
                         help="use, create or full (default: create, or the pending sign-in's)")
    login_p.add_argument("--wait", action="store_true", help="for a person at a terminal: wait here until the link is allowed")
    login_p.set_defaults(fn=login)
    sub.add_parser("logout", help="end this sign-in").set_defaults(fn=logout)
    sub.add_parser("whoami", help="workspace, access and usage").set_defaults(fn=whoami)

    logs_p = sub.add_parser("logs", help="recent log lines and how the containers are doing")
    logs_p.add_argument("id")
    logs_p.add_argument("--lines", type=int, default=100)
    logs_p.set_defaults(fn=logs)

    sub.add_parser("ssh-keys", help="the workspace's SSH keys (read-only)").set_defaults(fn=ssh_keys)

    ls_p = sub.add_parser("ls", help="list resources")
    ls_p.add_argument("--type")
    ls_p.set_defaults(fn=ls)

    sub.add_parser("hosts", help="where resources can run: each host's id, region and free room").set_defaults(fn=hosts)
    sub.add_parser("cores", help="dedicated cores: the clock speeds a machine may ask for, their CPU model, and how many fit").set_defaults(fn=cores)
    sub.add_parser("devices", help="the devices a machine can be given (a GPU, a USB controller), and how many are free").set_defaults(fn=devices)
    sub.add_parser("node-ports", help="the port range for port groups, and this workspace's numbers in use").set_defaults(fn=node_ports)

    create_p = sub.add_parser("create", help="create a resource from a JSON file (type apps: several at once, with their databases)")
    create_p.add_argument("type")
    create_p.add_argument("--json", required=True)
    create_p.add_argument("--join", help="type apps: add them to this existing app (or stack) in the same step")
    create_p.add_argument("--engine", choices=["chrome", "camoufox"],
                          help="browser: the browser engine, set for good when it is made (default chrome)")
    create_p.add_argument("--private-address", metavar="ADDR",
                          help="machine: this private address (one in the workspace's range), fixed for its life; "
                               "left out, the next free one")
    create_p.add_argument("--no-private-network", action="store_true",
                          help="machine: make it without a private address (fixed when it is made)")
    create_p.add_argument("--public", action="store_true",
                          help="machine: Public on (outside networks in its allowCIDRs connect; none named: everyone)")
    create_p.add_argument("--no-public", action="store_true", help="machine: Public off")
    create_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this resource")
    create_p.set_defaults(fn=create)

    wait_p = sub.add_parser("wait", help="wait until a resource is ready")
    wait_p.add_argument("id")
    wait_p.add_argument("--timeout", type=int, default=600)
    wait_p.set_defaults(fn=wait)

    connect_p = sub.add_parser("connect", help="how to reach a resource's tool")
    connect_p.add_argument("id")
    connect_p.add_argument("--tool", choices=["cdp", "view", "api", "computer"])
    connect_p.add_argument("--screen-width", type=int, help="computer: shrink screenshots to this many pixels wide (320-3840)")
    connect_p.add_argument("--format", choices=["png", "jpeg"], help="computer: jpeg makes screenshots much smaller")
    connect_p.add_argument("--env", action="store_true", help="print shell exports instead of JSON")
    connect_p.set_defaults(fn=connect)

    exec_p = sub.add_parser("exec", help="run one command on a machine (PowerShell on Windows) or a Desktop App")
    exec_p.add_argument("id")
    exec_p.add_argument("command")
    exec_p.add_argument("--session", help="commands in the same session share a working folder")
    exec_p.add_argument("--timeout", type=int, default=300, help="seconds it may run before it is stopped, up to 600")
    exec_p.set_defaults(fn=run_command)

    share_p = sub.add_parser("share", help="a link to a screen, to watch or to use")
    share_p.add_argument("id")
    share_p.add_argument("--control", action="store_true", help="let whoever opens it use the screen, not only watch")
    share_p.add_argument("--for", dest="duration", choices=["1h", "24h", "7d"], default="1h")
    share_p.set_defaults(fn=share)
    shares_p = sub.add_parser("shares", help="a screen's open links")
    shares_p.add_argument("id")
    shares_p.set_defaults(fn=lambda a: out(request("GET", f"/v1/workloads/{urllib.parse.quote(a.id)}/shares", token=token())))
    unshare_p = sub.add_parser("unshare", help="close a screen link now")
    unshare_p.add_argument("id")
    unshare_p.add_argument("share")
    unshare_p.set_defaults(fn=simple("DELETE", lambda a: f"/v1/workloads/{urllib.parse.quote(a.id)}/shares/{urllib.parse.quote(a.share)}",
                                     lambda a: {"closed": a.share}))
    release_p = sub.add_parser("release", help="let a machine you worked on go, for other agents")
    release_p.add_argument("id")
    release_p.set_defaults(fn=lambda a: out(request("DELETE", f"/v1/workloads/{urllib.parse.quote(a.id)}/reservation", token=token())))

    build_p = sub.add_parser("build", help="build an app from its repository now")
    build_p.add_argument("id")
    build_p.add_argument("--wait", action="store_true", help="follow the build until it is live or has failed")
    build_p.add_argument("--timeout", type=int, default=1800, help="with --wait: seconds")
    build_p.set_defaults(fn=build)
    builds_p = sub.add_parser("builds", help="an app's builds")
    builds_p.add_argument("id")
    builds_p.set_defaults(fn=lambda a: out(request("GET", f"/v1/workloads/{urllib.parse.quote(a.id)}/builds", token=token())))
    progress_p = sub.add_parser("progress", help="how the newest build is going")
    progress_p.add_argument("id")
    progress_p.set_defaults(fn=lambda a: out(request("GET", f"/v1/workloads/{urllib.parse.quote(a.id)}/build-progress", token=token())))

    deploy_p = sub.add_parser("deploy", help="run an earlier build again (rollback)")
    deploy_p.add_argument("id")
    deploy_p.add_argument("build")
    deploy_p.add_argument("--yes", action="store_true", required=True)
    deploy_p.set_defaults(fn=simple("POST", lambda a: f"/v1/workloads/{urllib.parse.quote(a.id)}/builds/{urllib.parse.quote(a.build)}/deploy",
                                    lambda a: {"deployed": a.build, "on": a.id}))

    restart_p = sub.add_parser("restart", help="restart a resource")
    restart_p.add_argument("id")
    restart_p.add_argument("--yes", action="store_true", required=True)
    restart_p.set_defaults(fn=simple("POST", lambda a: f"/v1/workloads/{urllib.parse.quote(a.id)}/restart",
                                     lambda a: {"restarted": a.id}))

    backups_p = sub.add_parser("backups", help="a machine's or a database's backups")
    backups_p.add_argument("id")
    backups_p.set_defaults(fn=lambda a: out(request("GET", backups_path(a.id), token=token())))
    backup_p = sub.add_parser("backup", help="back up a machine or a database now")
    backup_p.add_argument("id")
    backup_p.add_argument("--clean", action="store_true", help="a machine: back up with it stopped (stop it first)")
    backup_p.add_argument("--name", help="a machine: the backup's name")
    backup_p.set_defaults(fn=take_backup)
    restore_p = sub.add_parser("restore", help="a database: into a new database; a machine: in place, stopped")
    restore_p.add_argument("id")
    restore_p.add_argument("backup")
    restore_p.add_argument("--as", dest="as_id", help="a database: the id of the new database")
    restore_p.add_argument("--at", help="a database with continuous backups: the minute to restore to, e.g. 2026-09-25T14:05:00Z")
    restore_p.add_argument("--password-env", help="a database: the environment variable holding the new database's password")
    restore_p.add_argument("--host", help="a database: pin the new one to this host (ids from llc.py hosts)")
    restore_p.add_argument("--region", help="a database: run the new one on any host in this region; neither: automatic")
    restore_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this restore")
    restore_p.set_defaults(fn=restore)

    stop_p = sub.add_parser("stop", help="stop an app or a machine; its disks are kept")
    stop_p.add_argument("id")
    stop_p.add_argument("--yes", action="store_true", required=True, help="the user agreed to stop it")
    stop_p.set_defaults(fn=set_stopped(True))
    start_p = sub.add_parser("start", help="start a stopped app or machine again")
    start_p.add_argument("id")
    start_p.set_defaults(fn=set_stopped(False))

    set_p = sub.add_parser("set", help="change some of a resource's settings; the file holds only what changes")
    set_p.add_argument("id")
    set_p.add_argument("--json", required=True)
    set_p.add_argument("--yes", action="store_true", required=True, help="the user agreed to this change")
    set_p.set_defaults(fn=set_settings)

    reach_p = sub.add_parser("reach", help="who may reach a resource from inside the workspace; change it with the user's agreement (a database: link)")
    reach_p.add_argument("id")
    reach_p.add_argument("--from", dest="source", help="exactly these resources, comma-separated, or '*' for the whole workspace")
    reach_p.add_argument("--none", action="store_true", help="nothing in the workspace reaches it")
    reach_p.add_argument("--add", help="these resources too, comma-separated; the rest kept")
    reach_p.add_argument("--remove", help="not these resources any more, comma-separated")
    reach_p.add_argument("--yes", action="store_true", help="any change: the user agreed to it")
    reach_p.set_defaults(fn=reach)

    pub_p = sub.add_parser("public", help="a machine's public address: on or off, its address, the networks let in; "
                                          "change it with the user's agreement")
    pub_p.add_argument("id")
    pub_p.add_argument("--on", action="store_true", help="Public on")
    pub_p.add_argument("--off", action="store_true", help="Public off (the allowed networks are kept)")
    pub_p.add_argument("--allow", metavar="CIDRS", help="with --on: the networks that may connect, comma-separated")
    pub_p.add_argument("--yes", action="store_true", help="any change: the user agreed to it")
    pub_p.set_defaults(fn=public)

    link_p = sub.add_parser("link", help="let an app, a machine or a Desktop App reach databases (no variables); --remove takes links out")
    link_p.add_argument("id")
    link_p.add_argument("databases", nargs="+")
    link_p.add_argument("--remove", action="store_true", help="take these links out")
    link_p.add_argument("--yes", action="store_true", help="any change: the user agreed to it")
    link_p.set_defaults(fn=link)

    bapi_p = sub.add_parser("browser-api", help="one address over several browsers: create, show, add, remove")
    bapi_p.add_argument("action", choices=["create", "show", "add", "remove"])
    bapi_p.add_argument("name")
    bapi_p.add_argument("browser", nargs="?", help="add/remove: the browser")
    bapi_p.add_argument("--browsers", help="create: the workspace browsers it drives, comma-separated")
    bapi_p.add_argument("--all", action="store_true", help="create: every browser in the workspace")
    bapi_p.add_argument("--remote", action="append", help="create: a browser running elsewhere, ID=wss://address")
    bapi_p.add_argument("--host", help="create: pin it to this host (ids from llc.py hosts)")
    bapi_p.add_argument("--region", help="create: run it on any host in this region; neither: automatic")
    bapi_p.add_argument("--dedicated-cores", action="store_true", help="create: all its cpu reserved for it on its server (left out: shared)")
    bapi_p.add_argument("--yes", action="store_true", help="create, add: the user agreed to what it lets in; remove: the user agreed")
    bapi_p.set_defaults(fn=browser_api)

    sub.add_parser("locales", help="the languages and time zones a browser can take").set_defaults(fn=locales)
    sub.add_parser("engines", help="the browser engines offered: Chrome, and Camoufox where it is").set_defaults(fn=engines)

    proxy_p = sub.add_parser("proxy", help="a browser's proxies: show, set, rotate, clear (go direct), remove")
    proxy_p.add_argument("action", choices=["show", "set", "rotate", "clear", "remove"])
    proxy_p.add_argument("id", help="the browser")
    proxy_p.add_argument("--json", help="set: a file with the proxy settings (logins in it are kept and never shown)")
    proxy_p.add_argument("--to", help="rotate: go to this proxy, by its name")
    proxy_p.add_argument("--yes", action="store_true", help="set, rotate, clear, remove: only once the user agreed to this change (SKILL.md rule 10)")
    proxy_p.set_defaults(fn=proxy)

    prof_p = sub.add_parser("profile", help="a browser's profile: show, snapshot, restore, rm, export, import, copy")
    prof_p.add_argument("action", choices=["show", "snapshot", "restore", "rm", "export", "import", "copy"])
    prof_p.add_argument("id", help="the browser (copy: the one that receives the profile)")
    prof_p.add_argument("--name", help="snapshot: its name")
    prof_p.add_argument("--snapshot", help="restore, rm: the snapshot; export, copy: send this snapshot instead of the profile now")
    prof_p.add_argument("--keep-current", action="store_true", help="restore: keep the profile it replaces as a snapshot")
    prof_p.add_argument("--out", help="export: the file to save it to (never overwritten)")
    prof_p.add_argument("--file", help="import: the profile file, exported from a LiveLLM browser")
    prof_p.add_argument("--password-env", help="export, import: the environment variable holding the file's password")
    prof_p.add_argument("--force", action="store_true", help="import: take a profile from a newer Chrome or Camoufox (only if the user agreed)")
    prof_p.add_argument("--from", dest="source", help="copy: the browser whose profile to copy")
    prof_p.add_argument("--yes", action="store_true", help="every change: only once the user agreed to it (export, import, copy: SKILL.md rule 10)")
    prof_p.set_defaults(fn=profile)

    cookies_p = sub.add_parser("cookies", help="add cookies to a running browser from a JSON file")
    cookies_p.add_argument("id")
    cookies_p.add_argument("--json", required=True, help="a JSON list of cookies: name, value, domain, path, ...")
    cookies_p.add_argument("--yes", action="store_true", help="only once the user gave these cookies and agreed to add them (SKILL.md rule 10)")
    cookies_p.set_defaults(fn=cookies)

    sub.add_parser("templates", help="the workspace's saved templates").set_defaults(
        fn=lambda a: out(request("GET", "/v1/templates", token=token())))
    tpl_p = sub.add_parser("template", help="a saved template: show, save one from a resource, use, rm")
    tpl_p.add_argument("action", choices=["show", "save", "use", "rm"])
    tpl_p.add_argument("ref", help="the template's id or name (save: the new template's name)")
    tpl_p.add_argument("new_id", nargs="?", help="use: the new resource's id (a Composable App: its name)")
    tpl_p.add_argument("--from", dest="source", help="save: the resource whose settings to keep (an app of a Composable App: the whole app)")
    tpl_p.add_argument("--description", help="save: a line about what it is for")
    tpl_p.add_argument("--secret", action="append", help="use: a secret it needs, PATH=VALUE (API_KEY=…, credentials.password=…)")
    tpl_p.add_argument("--secret-env", action="append", help="use: the same, the value read from an environment variable: PATH=VAR")
    tpl_p.add_argument("--json", help="use: a file with the secrets (secretEnv, imagePassword, gitToken, portPasswords, credentials, services) and placement")
    tpl_p.add_argument("--host", help="use: put everything it makes on this host (ids from llc.py hosts)")
    tpl_p.add_argument("--region", help="use: put everything it makes on any host in this region")
    tpl_p.add_argument("--automatic", action="store_true", help="use: everything it makes is automatic, whatever the template says")
    tpl_p.add_argument("--yes", action="store_true", help="use: the user asked for it; rm: the user agreed")
    tpl_p.set_defaults(fn=template)

    act_p = sub.add_parser("activity", help="what happened in the workspace, newest first")
    act_p.add_argument("--actor", choices=["you", "platform", "all"])
    act_p.add_argument("--object", help="one resource: its id, or TYPE:ID")
    act_p.add_argument("--limit", type=int)
    act_p.add_argument("--before", type=int, help="the next page: events older than this event id")
    act_p.set_defaults(fn=activity)

    mon_p = sub.add_parser("monitoring", help="up or down, uptime, use and alerts; with a machine's id, that machine")
    mon_p.add_argument("id", nargs="?")
    mon_p.add_argument("--range", choices=["15m", "1h", "6h", "24h", "7d"])
    mon_p.set_defaults(fn=monitoring)

    al_p = sub.add_parser("alerts", help="a resource's alert settings: which alerts it gets and at what level")
    al_p.add_argument("id")
    al_p.set_defaults(fn=alerts)

    als_p = sub.add_parser("alerts-set", help="change a resource's alert settings (the kinds named only; an owner's)")
    als_p.add_argument("id")
    als_p.add_argument("--down", help="usual (on) or off")
    als_p.add_argument("--cpu", help="usual, off, or a percent from 50 to 99")
    als_p.add_argument("--memory", help="usual, off, or a percent from 50 to 99")
    als_p.add_argument("--disk", help="usual, off, or a percent from 50 to 99")
    als_p.add_argument("--gpu", help="usual (on) or off")
    als_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this change")
    als_p.set_defaults(fn=alerts_set)

    gd_p = sub.add_parser("gpu-driver", help="a machine's NVIDIA driver: working, installing, restart-needed, failed…")
    gd_p.add_argument("id")
    gd_p.set_defaults(fn=gpu_driver)

    gdi_p = sub.add_parser("gpu-driver-install", help="put the NVIDIA driver program on a running machine, or try a failed install again")
    gdi_p.add_argument("id")
    gdi_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this")
    gdi_p.set_defaults(fn=gpu_driver_install)

    ss_p = sub.add_parser("screen-server", help="a Windows machine's screen server: working, installing, failed, none")
    ss_p.add_argument("id")
    ss_p.set_defaults(fn=screen_server)

    ssi_p = sub.add_parser("screen-server-install", help="put the screen server on a running Windows machine, or try a failed install again")
    ssi_p.add_argument("id")
    ssi_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this")
    ssi_p.set_defaults(fn=screen_server_install)

    gm_p = sub.add_parser("gpu-models", help="the GPUs to rent: each model's price an hour and how many are free")
    gm_p.add_argument("--from", dest="from_", help="with --to: free GPUs in each whole UTC hour from this one")
    gm_p.add_argument("--to", help="the hour after the last one counted (at most 14 days after --from)")
    gm_p.add_argument("--use", choices=GPU_USES, help="count free GPUs for a machine or for apps (default apps)")
    gm_p.set_defaults(fn=gpu_models)

    sub.add_parser("gpus", help="the workspace's GPU rentals: booked, running, and ended in the last 30 days").set_defaults(fn=gpus_list)

    def gpu_choice(sp, rent):
        sp.add_argument("--model", help="one GPU of this model (llc.py gpu-models)")
        sp.add_argument("--cards", help="several GPUs on one server, MODEL=COUNT,... (rtx5090=2)")
        sp.add_argument("--json", help="a file with clusters: [{\"use\", \"cards\", \"location\"?, \"target\"?}]")
        sp.add_argument("--use", help="machine (one machine has the GPU whole) or apps (apps and Desktop Apps share it)")
        sp.add_argument("--host", help="on this server (llc.py gpu-fit lists them)")
        sp.add_argument("--region", help="on a server of this region")
        sp.add_argument("--start", help="a booking: its first whole UTC hour (2026-11-20T14:00:00Z); left out, now")
        sp.add_argument("--end", help="when it ends, a whole UTC hour; a booking needs one, a rental now may run until released")
        if rent:
            sp.add_argument("--machine", help="a booking: the machine that gets it at its start (use machine)")
            sp.add_argument("--apps", help="a booking: the apps or Desktop Apps that get it at its start, a,b (use apps)")
            sp.add_argument("--yes", action="store_true", required=True,
                            help="the user agreed to rent it, after hearing the price")

    gf_p = sub.add_parser("gpu-fit", help="what GPUs would fit where, for the same choice as gpu-rent; rents nothing")
    gpu_choice(gf_p, rent=False)
    gf_p.set_defaults(fn=gpu_fit)

    gr_p = sub.add_parser("gpu-rent", help="rent GPUs now (by the minute) or book them (every hour charged); costs money")
    gpu_choice(gr_p, rent=True)
    gr_p.set_defaults(fn=gpu_rent)

    ge_p = sub.add_parser("gpu-extend", help="a later end for a rental or a booking; costs money")
    ge_p.add_argument("id")
    ge_p.add_argument("--end", required=True, help="the new end, a later whole UTC hour")
    ge_p.add_argument("--yes", action="store_true", required=True, help="the user agreed to the added hours and their price")
    ge_p.set_defaults(fn=gpu_extend)

    gu_p = sub.add_parser("gpu-use", help="change a rental from machine to apps or back (at most once an hour)")
    gu_p.add_argument("id")
    gu_p.add_argument("use", choices=GPU_USES)
    gu_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this change")
    gu_p.set_defaults(fn=gpu_use)

    grl_p = sub.add_parser("gpu-release", help="release a rental (charging stops now) or cancel a booking")
    grl_p.add_argument("id")
    grl_p.add_argument("--confirm-charge", action="store_true",
                       help="a booking starting within a day: the user agreed it is charged in full")
    grl_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this")
    grl_p.set_defaults(fn=gpu_release)

    grc_p = sub.add_parser("gpu-remove-card", help="take one GPU off a cluster of several, while nothing runs on it")
    grc_p.add_argument("id")
    grc_p.add_argument("card", help="the GPU's id (cards[].id in llc.py gpus)")
    grc_p.add_argument("--confirm-charge", action="store_true",
                       help="a booked GPU starting within a day: the user agreed it is charged in full")
    grc_p.add_argument("--yes", action="store_true", required=True, help="the user asked for this")
    grc_p.set_defaults(fn=gpu_remove_card)

    rm_p =sub.add_parser("rm", help="delete a resource")
    rm_p.add_argument("id")
    rm_p.add_argument("--with-databases", action="store_true", help="an app: also delete the databases made with it that no other app uses")
    rm_p.add_argument("--force", action="store_true", help="delete even though another app's settings name it")
    rm_p.add_argument("--yes", action="store_true", required=True, help="the user agreed to this deletion")
    rm_p.set_defaults(fn=rm)

    args = p.parse_args()
    try:
        args.fn(args)
    except Problem as e:
        json.dump({"error": e.message, "next": e.next}, sys.stderr, indent=2)
        sys.stderr.write("\n")
        sys.exit(e.code)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
