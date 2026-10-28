# Agrocast LiveStream v2: Architecture

This replaces the original single-file programs (kept untouched and read-only in
`D:\Projects\Agrocast\LiveStream_original`) with small, independent services. Three goals:

1. **Setup in clicks.** An admin control room creates, starts, stops and updates client
   servers. No hand-edited files, no PowerShell, no SSH keys.
2. **Nothing needs to be told an IP address.** Every program asks one registry where its
   server is right now, so restarting a server (which changes its public IP) breaks nothing.
3. **One failure doesn't take everything down.** Each job runs in its own process, behind
   its own interface, and fails on its own.

---

## 1. The pieces

```
                         ┌────────────────── CENTRAL (always on) ───────────────────┐
                         │  central/ : FastAPI on the web server (livestreamxk.com)  │
                         │   • Admin control room   (create/start/stop/deploy/logs)  │
                         │   • Client registry      (SQLite: clients, servers, IPs)  │
                         │   • Discovery API        ("where is client acme now?")    │
                         │   • Client portal + proxy (login, then proxied to edge)   │
                         └──────┬─────────────────┬─────────────────┬────────────────┘
                AWS API (boto3) │                 │ discovery       │ discovery
         EC2 start/stop/create, │                 │                 │
         SSM deploy + logs,     ▼                 ▼                 ▼
         Parameter Store   ┌───────────── EDGE (one server per client) ────────────┐
                           │  mediamtx            video relay (RTMP in, WebRTC out) │
   OBS launcher ──RTMP──►  │  control_api         settings, commands, counts        │
   (laptop)                │  ai_worker@<cam>     one process per camera (AI plan)  │
                           │  agrocast-boot       sets public IP + config at boot   │
                           └────────────────────────────▲───────────────────────────┘
                                                        │ polls commands (10 Hz)
                                        MK15 remote: rc/gimbal_agent ──UDP──► SIYI gimbal
```

| Folder | Runs on | Replaces |
|---|---|---|
| `edge/control_api/` | each client server | `detection_api.py` |
| `edge/ai_worker/` | each client server with a GPU, one process per camera | `detection.py` |
| `edge/boot/` | each client server | the manual mediamtx/IP edits in `update-servers.ps1` |
| `rc/gimbal_agent/` | the MK15 remote (Termux) | `gimbal_control.py`, `start-gimbal.sh` |
| `central/` | the always-on web server | `proxy.php`, website hosting, all four PowerShell scripts |
| `central/web/portal/` | client's browser | `drone_stream_portal.html` (split into modules) |
| `central/web/admin/` | Agrocast staff's browser | new |
| `launcher/` | client's laptop | manual OBS setup |

---

## 2. One server per client, sized by the plan

The original used two servers per client. v2 uses **one**, chosen by plan and camera count.
Everything on it talks over `localhost`, so the AI worker needs no IP at all, and you
measured lower latency with streaming and detection on the same machine.

| Plan | Cameras | Instance (starting rule, editable in the admin) |
|---|---|---|
| Live + camera control | 1–4 | `t3.medium` |
| Live + camera control | 5–10 | `t3.large` |
| AI (detection + follow) | 1–2 | `g4dn.xlarge` (1× T4) |
| AI | 3–4 | `g4dn.2xlarge` (1× T4, more CPU for decoding) |
| AI | 5+ | split across more servers |

These thresholds are a **starting point, not measured**. The admin shows each server's GPU
and CPU load so the table can be tuned from real numbers. It lives in
`central/sizing.py`.

---

## 3. How every program finds its server (no hardcoded IPs)

| Program | How it gets the address | When |
|---|---|---|
| ai_worker, control_api | `localhost`, same server | never changes |
| mediamtx WebRTC public IP | `agrocast-boot` asks AWS's instance metadata service for its own public IP | every boot |
| OBS launcher (laptop) | `GET /api/discover/launcher` with the client code + device token | every launch |
| Gimbal agent (MK15) | `GET /api/discover/remote`, same idea | every start, and again whenever the API stops answering |
| Client website | the client logs in on central; central looks up their server and proxies | every request |
| Central → edge | the registry's IP, refreshed from AWS whenever a server starts | on start / status refresh |

Edge API keys live in **AWS Systems Manager Parameter Store** (`/agrocast/clients/<id>/api_key`,
SecureString). Device tokens and passwords are stored in central's database **only as
hashes**. Nothing secret is in code. An edge server gets its key during a deploy, through
a link central signs for that one server for 15 minutes, so edge servers need no AWS
permissions of their own (only the SSM agent role).
The browser never sees the edge API key; central adds it when proxying.

---

## 4. Fault isolation: what fails, and what keeps working

| If this fails… | …this keeps working | How |
|---|---|---|
| AI worker (crash, GPU error) | live video, gimbal control, website | separate process; systemd restarts it; live video never passes through it |
| ReID model (missing or fails) | detection, tracking, simple counts, follow by proximity | the ReID module is optional; its errors are caught at its boundary |
| Follow controller (bad state) | detection and video | follow runs in a guarded step; on error it resets and stops the camera. No fresh follow result for 0.5 s (stalled stream, model loading): comms holds the camera. See `docs/AUTO_FOLLOW.md` |
| ffmpeg (AI video encoder) | detection, counts, clickable boxes | the writer restarts ffmpeg on its own |
| One camera's worker | other cameras | one process per camera (`ai_worker@cam_drone2`) |
| control_api restarts | video; the remote stops the gimbal safely | state is in SQLite (atomic), so settings and sessions survive |
| Central (website/admin) down | flights in progress: video, AI, gimbal on the edge | the edge runs without central; the remote keeps its last known server |
| Network to the remote drops | nothing moves unexpectedly | the remote stops the gimbal after 1 s without fresh commands |
| A slow API call | the AI video loop | all network calls run on a separate thread with short timeouts |
| AWS API unreachable | discovery, portal, admin page | central serves the last state/IP it saw, marked `stale`; start/stop answer 503 |
| One client's server down | every other client | per-server timeouts; admin probes run in parallel |
| A bad agent update | the remote | SHA-256 checked before it's used; the previous copy is kept; rollback is a click |

Inside each program, the rule is the same: **each module has one job and one interface**,
and the main loop treats each module's failure as "skip this feature for this frame", not
"crash".

---

## 5. Admin control room

| Action | What happens | AWS |
|---|---|---|
| **New client** | name, plan, cameras → server created from the golden image, API key generated, registry entry, downloads ready | EC2 RunInstances (launch template), Parameter Store |
| **Start / Stop** | the server starts or stops; the new IP appears automatically | EC2 Start/Stop/DescribeInstances |
| **Status** | state, IP, video arriving?, AI worker alive?, remote connected? | DescribeInstances + edge health endpoint |
| **Deploy update** | push a code version to one client or all; per-server ✓/✗ | SSM Run Command |
| **Logs** | last lines of a service log | SSM Run Command |
| **Downloads** | OBS launcher (client code built in), remote setup command, portal login | generated from the registry |
| **Auto-stop** | stop a server after N minutes with no video | central timer |

The central server's IAM role (`central/iam-policy.json`) may only start/stop instances
tagged `agrocast-managed=true`, and has no delete or terminate permission. Every action
is written to an audit log.

### Central's API (built in phase 4)

| Who | Endpoints | Auth |
|---|---|---|
| MK15 remote | `GET /api/discover/remote` | device token (`X-Device-Token`), one per remote, revocable |
| OBS launcher | `GET /api/discover/launcher` | device token |
| MK15 updates | `GET /api/agent/manifest`, `/package/<version>.tar.gz`, `/install.sh`, `/start-agent.sh` | public (no secrets in them) |
| Client website | `POST /api/portal/login`, `GET /session`, `/edge/<server>/<path>`, `POST /video/<camera>/whep` | client password, then a signed cookie |
| Admin room | `/admin/api/...` (overview, clients, servers, cameras, devices, start/stop, API key, agent publish/rollback, audit) | admin password, then a signed cookie |

Cookies are HttpOnly and SameSite; every non-GET request must also carry
`X-Requested-With: agrocast`, which another website can't add. Logins are throttled
after 5 wrong passwords. Admins add, reset and remove other admins in the control
room (the "Admins" button; nobody can remove themselves or the last admin). The very
first admin is created on the server with `python -m central create-admin <name>`.

Central runs on the website's machine on `127.0.0.1:8000`; the website's web server
forwards `/api/` and `/admin/` to it, so it shares the site's HTTPS.

---

## 6. Build phases

| Phase | Contents | Status |
|---|---|---|
| 0 | Untouched backup of the original; new repository | done |
| 1 | `ai_worker` split into modules with unit tests; same behaviour as the original | done |
| 2 | `control_api` (FastAPI + SQLite, per-camera state) | done |
| 3 | `rc/gimbal_agent` split + discovery; Termux installer and self-update | done |
| 4 | `central`: registry, discovery, agent releases, portal proxy, admin start/stop/status | done |
| 5 | `central`: new client, deploy, logs (boto3 + SSM) | done |
| 6 | `edge/boot`: golden image, boot script, systemd units | done (not yet run on AWS) |
| 7 | Portal split into modules; admin UI | done (tried in the demo) |
| 8 | OBS launcher | done (not yet run with OBS) |

## 7. Behaviour changes from the original (deliberate)

Each is listed in the release notes when it lands:

- Counts-reset and sessions are **per camera** (the original used one global flag, so with
  two drones only one of them reset).
- Gimbal replies are **CRC-checked** (the original only checked outgoing packets).
- The remote finds its server through central and re-checks when the server stops
  answering (the original had the IP and key written into `gimbal_control.py`).
- Remote updates are a **versioned package with a SHA-256 check**, swapped only after it
  is verified, with the previous copy kept (the original downloaded and ran
  `gimbal_control.py` from the website with no integrity check).
- A remote whose token is refused by central **stops controlling the gimbal**, even if it
  remembers an old server.
- The proxy only forwards to **registered client servers** (the original `proxy.php` would
  forward to any IP).
- Counts and settings calls moved **off the video loop** (the original ran them on it with a
  2 s timeout, which could stutter the AI video).
- No API key or IP in any source file.
- The client website never sees a server IP or API key: it names a server or camera by
  id and central fills in the rest (the original typed both into the page).
- Each remote and launcher has its **own token**, revocable from the admin room (the
  original shared one key with everything).
- The portal password is checked by central (the original compared it inside the page,
  where anyone could read it: `const PASSWORD='Agrocast'`).
- Sending video needs the client's **publish password** (the launcher fills it in); the
  original mediamtx accepted video from anyone who knew the IP.
- Server code is updated by central over SSM with a checksum, a health check and an
  automatic roll back (the original used scp/ssh with the shared .pem key).
