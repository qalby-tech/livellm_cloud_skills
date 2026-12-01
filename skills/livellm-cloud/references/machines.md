# Machines and desktops

A machine is a whole computer: an Ubuntu, Debian or Fedora server for jobs and
services, an Ubuntu desktop or Windows 11 when something needs a screen, and
Windows Server Core for Windows services. A Desktop App is lighter: one Linux
desktop that starts in seconds. In the console, machines are under
Machines (New resource → Linux, Windows 11 or Windows Server) and Desktop Apps
under Apps.

| Type | Use it for |
|---|---|
| `vm-ubuntu` | a Linux server: builds, tests, scripts, anything with a command line |
| `vm-ubuntu-desktop` | an Ubuntu desktop a person will look at |
| `vm-windows` | Windows 11 software; with `"windowsEdition": "server"`, a Windows Server |
| `desktop` | a Desktop App: a quick Linux desktop, one for each task |

A `vm-ubuntu` runs Ubuntu 24.04 unless you ask for another system with `"os"`:
`"debian"` (Debian 13) or `"fedora"` (Fedora 44). Those two are servers only,
and the system can't change once the machine exists. A `vm-windows` is Windows
11 Pro by default; `"windowsEdition": "server"` is Windows Server 2025 Core — a
command line, no desktop.

## Create one

`machine.json`:

```json
{
  "id": "ci-box",
  "cpus": 4,
  "memory": "8Gi",
  "storageSize": "40Gi",
  "stopAfter": "4h",
  "credentials": {
    "username": "agent",
    "password": "GENERATE-A-STRONG-ONE",
    "sshKeys": ["ssh-ed25519 AAAA… agent"]
  }
}
```

```
python3 scripts/llc.py create vm-ubuntu --json machine.json --yes
python3 scripts/llc.py wait ci-box
```

The login is set once, at creation, and can never be read back. Generate the
password, use it, and give it to the user once so they can get in too. A first
boot takes a few minutes; `wait` covers it.

**Log in with a key, not a password.** Generate a keypair, put the public half
in `credentials.sshKeys`, keep the private half where you run — never on the
machine, never in a file the user might commit. The keys the workspace's people
added are installed alongside yours, so they can get in without asking you, and
neither set removes the other.

**`stopAfter` stops the machine when you are done with it**: `"4h"`, `"90m"`,
up to 30 days, or `"off"` for a machine meant to keep running. Stopping keeps
the disk and everything on it — nothing is deleted — and it is the honest
default for a machine made for one job. `connect` shows when it will stop.
Stopping a machine, by hand or by its own time, clears the stop time: start it
again and it keeps running until you give it a new one.

**Cores are shared unless the user asks for dedicated ones.** `cpus` is how
many cores the machine has; shared, they may be slower while its server is
busy. `"dedicatedCores": true` gives the machine whole cores of its server for
it alone: nothing else runs on them. On servers whose cores have 2 threads
they come in pairs (`cpus` 2, 4, 6…; the API refuses another count), and a
dedicated core counts as 2 of the plan's cores and on pay as you go: say so
when the user asks for them. Where the servers run their cores at different
clock speeds, a machine's dedicated cores are all of one speed: any one with
that many free, or the one `"coreSpeed"` asks for, in MHz (`5700` is 5.7 GHz).
`python3 scripts/llc.py cores` lists the speeds there are, the CPU model of
the servers with each (`model`) and how many dedicated cores of each fit on
one server (whole cores: an even count where they have 2 threads);
`showSpeed: false` means every server runs at one speed, so leave `coreSpeed`
out. `"mixedSpeeds": true`
keeps the count when no one speed has it free (the cores may then run at
different speeds). A set takes them in the machine's block
(`{"vm": {"dedicatedCores": true}}`); one that leaves them out keeps them,
`false` (or `coreSpeed` 0) clears one, and they take effect at the machine's
next restart (ask the user before `restart`). A machine kept on mixed speeds
stays on them whatever `coreSpeed` says: a new speed goes with
`"mixedSpeeds": false` in the same set. `llc.py ls` shows a running
resource's cores: `cores.model`, the CPU of the server it runs on, shared or
dedicated ("Intel Core i9-14900K"), and for dedicated cores only the clock
they got (`cores.speedMHz`) or `cores.mixed` with the message "Mixed core
speeds". Shared cores aren't reserved and have no clock: never give the user
a speed for them.

```json
{ "id": "build-box", "cpus": 8, "memory": "16Gi", "dedicatedCores": true, "coreSpeed": 5700 }
```

A Desktop App's cores are shared too unless `"dedicatedCores": true` asks for
all of its `cpu` as whole cores of its server for it alone (shared reserves a
quarter; dedicated in pairs where the cores have 2 threads, each counting as
2 of the plan's cores), with no speed to choose:
`{"desktop": {"dedicatedCores": true}}` applies at once and restarts it (ask
the user first).

**A USB controller or device.** `"devices": ["station-usb"]` gives the machine
one of the cluster's own USB devices, passed through to it. `python3
scripts/llc.py devices` lists the ones this workspace's machines may have:
`id` (what `devices` names), `label`, `kind` (`usb`), how many the cluster has
(`total`) and has `free`, and which of this workspace's machines have one
(`here`). A device belongs to one machine at a time, and the machine runs on
the server that has it, so ask the user before giving one. A set takes them in
the machine's block (`{"vm": {"devices": ["station-usb"]}}`); `[]` takes them all
off, and one that leaves them out keeps them. They change at the machine's
next restart (ask the user before `restart`). A GPU is never a device: a
machine gets one of the workspace's GPUs with `gpu` (a GPU named in `devices`
is 422 `gpu_not_a_device`): `references/gpus.md`.

**Its time zone.** `"timeZone": "Europe/Berlin"` (an IANA name) sets the
machine's time zone when it is made; left out, it gets the cluster's. After
that it is the machine's own: a set never changes it (`llc.py set` refuses
one), so change it on the machine itself, with the user's agreement.

**What LiveLLM sets itself.** A machine's settings, as the workspace lists
them, also hold what only LiveLLM writes: `hostDevices` and `hideHypervisor`
(what the machine's `devices` take on its server), `virtio` (a Windows machine
made with the faster disk and network card), `virtioMove` and `virtioMoveAt`
(an older Windows machine moving to them), `machineType`, `installed`, `pin`,
and a port group's `offset`. Leave them out of a create or a set: whatever is
sent for them is ignored.

## Run commands

```
python3 scripts/llc.py exec ci-box "uname -a"
python3 scripts/llc.py exec ci-box "cd app && make test" --session job --timeout 600
```

`exec` runs one command as the machine's own login — bash on Linux machines
and Desktop Apps, PowerShell on Windows machines — and answers once it ends
with `exitCode`, `output` (stdout and stderr together, cut at 1 MiB),
`truncated` and `durationMs`. A long command keeps going on the machine while
`exec` waits for it, up to `--timeout` (seconds, 300 by default, 600 at most);
past it the command is stopped and ends with exit code 124. Commands with the
same `--session` share a working folder. It works on every machine
(Ubuntu, Debian, Fedora, Windows 11, Windows Server) and on Desktop Apps. On
Windows, write PowerShell: `Get-ChildItem`, `$env:COMPUTERNAME`,
`Get-Service sshd`.

It needs the Run commands permission. Without it you get a 403: ask the user to
turn it on for this agent on the console's Agents page.

`exec`, `run_command` and the terminal reach the machine over its network, as
SSH does. A VPN in the machine that routes everything, or a firewall that drops
LiveLLM, cuts them as it would on any server; the machine keeps running and
its screen still works. LiveLLM then answers 504 `machine_unreachable` with
what it found (below). The lines that keep access under the user's own VPN are
the guide "Keep access with a VPN" in LiveLLM's docs, filled in for the
machine on its Network tab.

This is the simplest way for you to run commands: no keys, no open port. SSH
works as well, and is what the user uses.

## Reach it over SSH

```
python3 scripts/llc.py connect ci-box
```

`ssh` carries `host` and `port` (the script reads them from the machine's
status). Log in with the key you gave it, or the password from the create step:

```
ssh -i ./id_ed25519 -p PORT agent@HOST
```

The SSH port opens a little after the machine reports ready — retry for a
minute before calling it broken. No `ssh` at all means nothing outside the
workspace connects: Public is off, or no networks are let in (`connect` says
which in `outside`). Use `exec` and the screen, or see "Its public address"
below.

A Windows machine answers SSH the same way, with PowerShell as its shell, for
its login (an administrator), and takes the same keys: the workspace's and the
ones in its `credentials.sshKeys`. Windows Server has SSH as soon as it has
installed itself; Windows 11 fetches it from Windows Update after its first
start, so give it a few more minutes (`exec` waits for it too). Until then use
the screen or Remote Desktop.

Then work as usual: copy files with `scp`, run the job, read the output. Keep
what you run in the user's own directory, and leave the machine as you found it
unless they asked you to change it.

## Desktops

A desktop machine adds a screen, and you can work on it. Windows Server Core's
screen is a command line with a menu, not a desktop.

```
python3 scripts/llc.py connect desk-1 --tool computer
```

That answers with an address, a token and the actions it takes. Each call does
one thing and hands the screen back:

```
curl -s -X POST "$URL" -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"action": "screenshot"}'

# {"action":"screenshot","image":"<base64 PNG>","width":1920,"height":1080}
```

The actions are the ones a computer-use tool already uses, with the same
fields: `screenshot`, `zoom`, `cursor_position`, `mouse_move`, `left_click`,
`right_click`, `middle_click`, `double_click`, `triple_click`,
`left_click_drag`, `left_mouse_down`, `left_mouse_up`, `type`, `key`,
`hold_key`, `scroll`, `wait`. Coordinates are the pixels of the screenshot you
were given, and `"screenshot": false` skips the picture when you don't need it.
To keep screenshots small, connect with `--screen-width 1280` (320 to 3840) and
`--format jpeg`; clicks are then in the pixels of the smaller picture.

Look before you act: take a screenshot, decide from what is on it, then act,
then look again. The screen is a person's desktop, not a terminal: prefer `exec`
for anything with a command line, and a browser for web work.

`connect desk-1 --tool view` returns `liveView.url`: a page the user opens in
any browser to see and use that screen, for 15 minutes. For a link that lasts
longer, only lets them watch, or that you can close, make a screen link
(below).

### A Windows machine's screen server

A Windows machine with a GPU draws its desktop on the card, which its
built-in screen doesn't show. Its screen server shows that desktop on the
machine's screen instead; with an NVIDIA GPU whose driver works, it adds a
virtual monitor on the card. Every Windows machine made on LiveLLM API
0.103.7 or newer has it:

```
python3 scripts/llc.py screen-server win-1
```

`state` is `working` (`detail` says what is set up), `installing` (read again
in a few minutes), `failed` (tell the user, with `detail` and `log`), `none`
(a machine made before it), or `unsupported` (not a Windows machine: its
screen needs none). For `none`, and to try a failed install again, with the
user's go:

```
python3 scripts/llc.py screen-server-install win-1 --yes
```

The machine must be running; it answers in about a minute (`installing`), and
nothing restarts.

## Only one agent per machine

When you work a machine's screen, run commands on it or share its screen, it
is held for you for
10 minutes, renewed as you work. Another agent trying it gets a 409 naming you
and until when; the user is never held back. Let it go when you are done:

```
python3 scripts/llc.py release desk-1
```

Desktop Apps and browsers are never held: the user decides which agent uses
which.

## Desktop Apps

A Desktop App is one Linux desktop that starts in seconds; make one for each
desktop needed. `desk-a.json`:

```json
{ "id": "desk-a", "cpu": "2", "memory": "4Gi", "resolution": "1280x800" }
```

```
python3 scripts/llc.py create desktop --json desk-a.json --yes
python3 scripts/llc.py wait desk-a
python3 scripts/llc.py connect desk-a --tool computer
python3 scripts/llc.py exec desk-a "ls ~"
```

It starts clean every time unless `"keepFiles": true` gives it a home folder
that survives restarts (`storageSize` sets its size). `keepFiles` is set at
creation and can't be changed later. Use the Desktop App the user gave you.

## Screen links

To let the user watch a screen, or take it over, make a link that opens it in
any browser:

```
python3 scripts/llc.py share desk-1              # watch only
python3 scripts/llc.py share desk-1 --control    # watch and use
```

The answer holds `url`: give it to the user. It is shown only this once. A link
you make lasts an hour at most, whatever `--for` says; the user can make longer ones in
the console. It needs the Use desktops permission. `shares desk-1` lists the
open links, and `unshare desk-1 SHARE_ID` closes one you made: whoever has it
open loses the screen within a minute. Close a control link once the user is
done with it.
In the console, Share screen on the machine's page makes the same links, and
Windows machines also have Download RDP for Remote Desktop.

## Backups

A machine's disk can be backed up now or on a schedule, and put back later:

```
python3 scripts/llc.py backups ci-box                 # what is kept
python3 scripts/llc.py backup ci-box --name before-upgrade
python3 scripts/llc.py restore ci-box BACKUP --yes    # stop it first
```

A backup is taken while the machine runs; `--clean` takes it with the machine
stopped (stop it first). A restore puts the disk back in place and loses
everything written since, so do it only when the user asked, with the machine
stopped. A schedule goes in the machine's settings, keeping the last `keep`
backups (a count, 1 to 100):

```json
"vm": { "backup": { "schedule": "@daily", "keep": 7 } }
```

## Stopping and deleting

- A machine you created and no longer need: `rm ci-box --yes`. Its disk goes
  with it.
- A machine that should stay but cost less while idle: `stop ci-box --yes`
  (ask first if you didn't create it); a stopped machine keeps its disk, and
  `start ci-box` runs it again.
- Never delete a machine you did not create, even if it looks unused.

## Ports published together

A machine's own `tcp` and `udp` ports are each published at a number LiveLLM
picks. When a program needs several ports at fixed gaps, or a range (passive
FTP, SIP), put them in a group, `"portGroups"` in the create file or a set's
`vm` block:

```json
"portGroups": [
  { "name": "stream", "mirrored": true, "tcp": true, "udp": true,
    "ports": [{ "port": 30100 }, { "port": 30101 }, { "port": 30102 }],
    "allowCIDRs": ["203.0.113.7/32"] },
  { "name": "ftp", "mirrored": true, "count": 10 },
  { "name": "web", "ports": [{ "port": 8080, "tcp": true }, { "port": 8443, "tcp": true }] }
]
```

**Shifted** (no `mirrored`). The group keeps its ports' numbers inside the
machine and is published at those numbers plus one offset LiveLLM picks, so
the gaps between them stay (a port with neither `tcp` nor `udp` is TCP).

**Mirrored.** Published at the same numbers inside and out, all `tcp`, `udp`
or both as the group says (TCP when neither). Allocation:

- **Dynamic**: `count` and no `ports` (1 to 64). LiveLLM picks that many free
  numbers in a row.
- **Static**: `ports` and no `count`. The exact numbers named, `{ "port": N }`
  each, protocols on the group. Each must be inside the cluster's port range
  and free.

```
python3 scripts/llc.py node-ports
# {"from": 30000, "to": 32767, "inUse": [{"port": 30001, "resource": "box", "group": "stream"}, …]}
```

`node-ports` gives the range and the numbers this workspace holds, with the
machine and group. Other workspaces' numbers are not listed: a number missing
from `inUse` may still be taken. A Static group outside the range is 422
`group_ports_outside_range`; on a number in use, 409 `group_ports_taken`. Both
name every refused number.

**Once saved**, a mirrored group has both `count` and `ports`, and keeps its
numbers when sent with its `count` (a different `count` grows or cuts it).
`ports` with no `count` names new numbers: the group is placed again. A set's
`portGroups` replaces the whole list, so send every group: a mirrored one as
`name`, `mirrored`, `count`, `tcp`, `udp` and `allowCIDRs` from `connect`
(below), a shifted one with its `ports`. `connect`'s `published` and
`address` are addresses only: leave them out of a set.

A group is open to any address unless its `allowCIDRs` names some: give it the
user's addresses unless they asked for it open to anyone (rule 5). Up to 8
groups; a machine publishes at most 64 ports, SSH and its groups included.

`python3 scripts/llc.py connect ID` lists where each one is published:
`portGroups[].ports[]` has `port` (inside), `published` and `address`. Give
the user those addresses. A shifted group's offset stays for its life; a port
added to it later that can't take the same offset is refused. A group switched
between shifted and mirrored is placed again, as a new group. A set that
leaves `portGroups` out keeps them, and `[]` removes them all.

**Game streaming (Moonlight with Sunshine or Apollo).** The server tells
Moonlight its own port numbers when a stream starts, so its 27 ports (its base
port minus 5 to plus 21, TCP and UDP) must be mirrored. Read `node-ports`
first:

- **The range holds the server's own ports** (the default base 47989:
  47984-48010). Use a Static group of those 27 numbers, TCP and UDP, and leave
  the server's base port as it is. The user adds the PC in Moonlight as the
  machine's host. On 409 `group_ports_taken`, use the Dynamic group below.
- **Otherwise** use a Dynamic group, `"count": 27`, TCP and UDP. Once
  `connect` shows its numbers (say 30001-30027), set the server's base port
  (Configuration, Network, Port) to the first number plus 5 (30006) and
  restart the server; the user adds the PC as `host:30006`.

Streaming needs the desktop on the machine's own screen: if the user is signed
in over Remote Desktop, the stream fails until that session returns to the
console (`tscon %sessionname% /dest:console`, as administrator). With no
monitor on the GPU, the server's virtual display must be the only display
while streaming (Sunshine and Apollo: `dd_configuration_option =
ensure_only_display` in its config).

## Inside the workspace

A machine or Desktop App, new or made before this setting existed, is closed
to the rest of the workspace: no other resource there can connect to it until its `reachableFrom` names them. Machines
that must talk to each other (cluster nodes, a database on one and its app on
another, a job runner and its workers) each need a `reachableFrom` that names
the others, set in the create file or later with `reach`:

```json
{ "id": "node-2", "cpus": 2, "memory": "4Gi", "reachableFrom": ["node-1", "node-3"] }
```

```
python3 scripts/llc.py reach node-1 --add node-2,node-3 --yes
```

Each of these lets resources in: ask the user first (rule 11). `["*"]` (the
whole workspace) always needs their agreement. `reach ID` lists the names a
machine answers on inside: `<res>` for SSH and raw ports, `<res>-http`,
`<res>-internal` and `<res>-rdp`, and `<res>-host` (no port): the machine
itself on every port, TCP and UDP, for the resources its `reachableFrom` lets
in; a machine with a private address also lists that (`"private": true`), for
the workspace's machines with one. See `references/inside-access.md`.

A database is reached only by what links it. A machine or a Desktop App that
uses one links it, `"databases": [{"id": "db"}]` in the create file or
`link ci-box db --yes` later: it reaches the database and nothing restarts. It
gets no variables from the link (`env` is refused); `reach db` lists the
address. Linking is letting it in too: ask the user first unless you made both
(rule 11, `references/databases.md`).

## Its private address

Where LiveLLM offers it, a new machine gets a private address of its own, such
as `172.16.0.12`, in a network only the workspace's machines share. It sees it
on its second network card (`enp2s0` on Linux; the first stays LiveLLM's:
the internet, SSH, the screen, published ports, apps and databases by name),
set up when the machine is made (Windows too, where LiveLLM gives Windows
machines one). It is fixed for the
machine's life: stop, start, restart, a move to another host and updates keep
it, and only deleting the machine frees it.

It is chosen once, when the machine is made, in the create file or with a flag:

| The user wants | Create file | Flag |
|---|---|---|
| any free address (the default) | leave both out | none |
| this address | `"privateAddress": "172.16.0.20"` | `--private-address 172.16.0.20` |
| none | `"privateNetwork": false` | `--no-private-network` |

```
python3 scripts/llc.py create vm-ubuntu --json machine.json --private-address 172.16.0.20 --yes
```

After that nothing changes it: a set refuses both fields, and a machine made
without one can't get one. Another address means a new machine, only if the
user asks for one. `whoami` shows the workspace's range and gateway
(`privateNetwork`); the range's first ten addresses and its last are the
network's own. `ls` and `connect` show each machine's `privateAddress`, and
the create's answer the one it got. Where LiveLLM offers none, `whoami` has no
`privateNetwork` and machines have no address: don't ask for one.

The workspace's other machines with a private address reach it there on every
port, TCP and UDP, as its `reachableFrom` allows (below, and
`references/inside-access.md`): letting one in is rule 11, as for any
resource. Machines of other workspaces never reach it, even in the same range.
A VPN in the machine whose routes cover the range takes those addresses too.

## Its public address

A machine's SSH, its `tcp` and `udp` ports and its port groups answer from
outside only while **Public** is on, and only for the networks in its
`allowCIDRs`. On a desktop machine, Remote Desktop too, when Public was turned
on for it.

| The user wants | Create file | Flag |
|---|---|---|
| the workspace's default (`whoami`: `publicDefault`) | leave `public` out | none |
| Public on | `"public": true` | `--public` |
| Public off | `"public": false` | `--no-public` |

```
python3 scripts/llc.py create vm-ubuntu --json machine.json --public --yes
python3 scripts/llc.py public ci-box
python3 scripts/llc.py public ci-box --on --allow 203.0.113.0/24 --yes
python3 scripts/llc.py public ci-box --off --yes
```

`public ID` shows it: `public`, `allowCIDRs`, `publicAddress` and `outside`
(host, mode, SSH port). With `--on` or `--off` it changes it, only once the
user agreed (`--yes`). A set takes it in the vm block, `{"vm": {"public":
true}}`. Off keeps the allowed networks for the next time it is on.

**Before the user agrees to Off, tell them what it gives up** (`--off`
without `--yes` names it in `next`): a machine with its own `publicAddress`
lets it go, and it may go to another account after a day; turned on again it
may get another address, or none (`public_address_none_left`). On a shared
address its ports get new numbers when it is on again, and a mirrored port
group's numbers may be taken meanwhile (`public_ports_taken`).

**A desktop machine made before Public could be set** reads `"public": true`
but its Remote Desktop (3389) isn't published from outside: only turning
Public on publishes it. `public ID` and `connect` say so in `remoteDesktop`,
and `--on` answers `already` for it. To publish it, with the user's agreement
(and what Off gives up, above): `public ID --off --yes`, then `public ID --on
--yes`. Where `publicSwitch` is false it can't be published yet. Just after
On, `remoteDesktop` may still show while its port is given: look again in a
minute, and never turn it off and on again for it.

**Turning it on with no networks named lets everyone in** (`0.0.0.0/0`): a
create with `"public": true`, or off to on, while `allowCIDRs` is empty. The
answer says so in `note`. Name the user's networks (`--allow`, or
`allowCIDRs` in the file) unless they asked for it open to anyone (rule 5).
A create that leaves `public` out keeps an empty list: nothing outside
connects until networks are named.

`publicAddress` is the address it answers on from outside: its own where
LiveLLM gives each machine one (kept while Public is on, stopped or not),
else the shared one. LiveLLM picks it: never put it in a file. `ls`,
`connect` and `public` show it; `connect`'s `addresses` has every published
port. On its own address a port group answers at its real numbers (`offset`
0 in `connect`'s `portGroups`). `whoami` shows `publicSwitch` (whether Public can be off here) and
`publicAvailable` (false: no address is free for this account now).

| Refusal | What to do |
|---|---|
| 409 `public_switch_off` | Public can't be off here yet: tell the user, and stop. Leave `allowCIDRs` empty to keep outside networks out |
| 409 `public_address_none_left` | No address is free now, nothing changed: tell the user, and stop |
| 409 `public_address_cap` | The account holds every address it may: tell the user, and stop; never turn another machine's off to free one unless they ask |
| 409 `public_ports_taken` | A mirrored port group's numbers were taken while Public was off: ask the user for other numbers (`node-ports`) or a Dynamic group (`count`, no `ports`) |

None of them is sent again unchanged. Needs LiveLLM API 0.97 or newer:
`whoami` without `publicSwitch` means an older one, where `public`,
`--public` and `--no-public` are refused before anything is sent.

## Where it runs

Leave `placement` out and LiveLLM picks the host. To choose, put
`"placement": {"strategy": "region", "region": "<r>"}` or
`{"strategy": "host", "host": "<id>"}` in the file; `llc.py hosts` lists ids and regions.
Changing it (`set` with `{"vm": {"placement": …}}`, a Desktop App `{"desktop": …}`,
`null` for automatic) restarts it there; one pinned to a host waits while that host is down.

## When it goes wrong

- **Still `starting`.** Big disks and Windows take longer. `wait` with a longer
  timeout, then report what the status said.
- **SSH refuses the password.** It is the one set at creation. If the user lost
  it, they can change it in the console; it can't be read back.
- **A key the user just added doesn't work.** A workspace key reaches a running
  machine in a minute or two — but only one that started with at least one key
  of its own or of the workspace's. A machine that booted with none takes its
  first key after a restart, and one whose login the platform never recorded
  needs one of the workspace's people to save that once in the console. The
  console's Keys page names both after a change. This is also why the machines
  you create should carry a key from the start.
- **A key vanished from a machine.** The platform owns that file: anything
  added by hand inside the machine is removed on the next change.
- **The machine stopped by itself.** It had a stop time. Say so, and start it
  with `start <id>` (or Start on its page in the console), and give it
  `"stopAfter": "off"` on a save if it should keep running.
- **The screen is black.** It is asleep. Send a `mouse_move` or a `key`, wait a
  moment, then take the screenshot again. On a Windows machine with a GPU,
  still black: read `screen-server ID` (above).
- **409 `machine_unreachable` from `screen-server`.** LiveLLM can't get onto
  the machine yet. Ask the user whether to restart it once, then read it
  again.
- **409 `machine_stopped` from `screen-server` or `screen-server-install`.**
  The machine is stopped, or a Windows machine is still installing. Start it
  (`start <id>`) or wait for the install (`wait <id>`), then run it again;
  never retry as is.
- **The screen asks for a password.** It is locked, and that is the user's to
  type. Make a control link (`share ID --control`) and let them type it rather
  than guessing.
- **409, reserved by another agent.** Wait until the time the message names, or
  use another machine.
- **409 "Only 6 cores at 5.7 GHz are available. Continue with mixed core
  speeds?"** (`core_speed_short`) or **409 "No server has 20 free cores of
  one speed. Continue with cores of mixed speeds?"** (`core_speeds_mixed`). Too few
  dedicated cores of one speed are free; the next step says how many are. Ask
  the user: that many cores (`cpus`), or the cores they asked for at mixed
  speeds (`"mixedSpeeds": true`). Never offer 0, nor fewer than the machine
  runs on (2 for a desktop machine or Windows 11): then it is mixed speeds or
  another `coreSpeed`. Send it again with their choice, never unchanged.
- **422 "No server this machine may run on has cores at 3 GHz."**
  (`core_speed_unknown`). `llc.py cores` lists the speeds there are: ask the
  user for one, or leave `coreSpeed` out.
- **409 "Only 4 dedicated cores are available."** (`cores_short`). No server
  has that many whole cores free to dedicate, for a machine or any other kind.
  Ask the user: the dedicated cores the message names (`cpus` for a machine,
  `cpu` for any other kind; never 0, nor fewer than the machine runs on), or
  shared cores (`"dedicatedCores": false`). Mixed speeds don't help. Send it
  again with their choice, never unchanged.
- **422, dedicated cores in pairs** (such as "Dedicated cores come in pairs
  on these servers: use 8 or 10."). On servers whose cores have 2 threads a
  dedicated count is even, for a machine (`cpus`) and any other kind (`cpu`).
  The count is the user's: ask which of the counts the message names they
  want, then send that; never pick one yourself, never send it unchanged.
- **Any of these for a `template use`**: it takes no `cpus`, `coreSpeed` or
  `mixedSpeeds`, so create the machine directly with the user's choice
  instead (`references/workspace.md`, "Templates").
- **Any of these naming another machine** than the one you sent (its
  `workload`): no change to yours helps. Tell the user, and stop.
- **403 "NVIDIA RTX 5090 isn't offered to this workspace."** No permission
  changes it: tell the user, and stop.
- **409 "… is in use by another machine" or "… no node of this cluster has
  one."** Tell the user, and stop; `llc.py devices` shows what is free. Never
  take a device off another machine.
- **409 or 422 about a port group** (no free place on this cluster for it, a
  port that would be published at a number in use, a mirrored group that
  can't grow, more numbers than the cluster publishes). Tell the user what it
  says. A group removed and added again is published at new numbers: only with
  their agreement. "Taken just now by another save" goes once more as it was.
- **422 `group_ports_outside_range` or 409 `group_ports_taken`.** A Static
  group's numbers are outside the range or in use. Tell the user, with
  `node-ports`; ask for other numbers or a Dynamic group (`count`). Never send
  it again unchanged.
- **422 "… would publish 70 ports; a machine publishes at most 64".** Ask the
  user which ports to leave out.
- **409 "This server is full: it has no room for this machine."** or **"No
  server has room for this machine."** (`server_full`). Tell the user and
  stop: fewer cores or less memory, or another placement, may fit if they want
  that. Never delete anything to make room.
- **422 `private_network_not_offered`.** This LiveLLM gives no private
  address here, or none to Windows machines. Tell the user; make the machine
  without one (both fields left out) only if they agree.
- **422 `private_address_invalid`.** A private address is one IPv4 address,
  and never goes with `"privateNetwork": false`. Fix it, or leave it out.
- **422 `private_address_outside` or `private_address_reserved`.** Not in the
  workspace's range (`whoami`), or one of its first ten addresses or its last.
  Ask the user for another, or leave it out for the next free one.
- **409 `private_address_taken`.** Another machine of the workspace has it
  (`ls`). Ask the user for another, or leave it out; never send it unchanged.
- **409 `private_address_releasing`.** A machine deleted just now still holds
  it while it is freed: wait a minute, then send the same create once more.
- **422 `private_address_fixed`.** A set tried to change the address, or
  whether the machine has one. Leave both out: they are set when it is made.
- **409 `private_range_full`.** No free address is left. Tell the user, and
  stop: making the machine without one is their call, and never delete a
  machine to free one.
- **504 `machine_unreachable`** ("Can't reach this machine. A VPN (wg0) may
  route everything. Screen still works." or "… A VPN or firewall may block
  access."). The machine runs, but LiveLLM can't get onto it over its network.
  Tell the user what it says, and offer them its screen (`share ID --control`):
  only they change the machine's VPN or firewall. For a VPN, point them to the
  machine's Network tab, "Keep access with a VPN": the lines to add to their
  VPN's config. Never send the same command again in a loop; run it once more
  only after they say they changed it.
- **A command on Windows fails with "is not recognized".** It ran in
  PowerShell, not bash: write it in PowerShell (`Get-Content`, not `cat -n`;
  `$env:PATH`, not `$PATH`).
- **A new Windows 11 machine refuses SSH, and `exec` with it.** Its SSH comes
  from Windows Update after the first start and takes a few minutes more than
  the machine; `exec` goes through the same SSH. Retry for up to 15 minutes,
  and use the screen or Remote Desktop meanwhile.
- **The plan is full (402).** Stop and show usage. Suggest what could be removed
  and let the user decide; they can also turn on pay as you go or choose a
  bigger plan on the console's Billing page. On an organization's workspace
  (`organization_share`) only an owner of the organization gives it more,
  under Organization → Billing.
