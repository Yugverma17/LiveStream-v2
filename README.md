# Agrocast LiveStream v2

Live drone video, AI detection and auto-follow, rebuilt as small independent services
that can be set up, started and updated from an admin control room.

- **Start here to test it: [docs/SETUP.md](docs/SETUP.md)** (demo on your laptop first, then AWS)
- Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Another laptop: [docs/NEW_LAPTOP.md](docs/NEW_LAPTOP.md) · Notes for Claude: [CLAUDE.md](CLAUDE.md)
- Original code (untouched, read-only): `D:\Projects\Agrocast\LiveStream_original`,
  SHA-256 checksums in `D:\Projects\Agrocast\LiveStream_original_checksums.txt`

## Layout

| Folder | What | Status |
|---|---|---|
| `edge/ai_worker/` | AI worker, one process per camera (was `detection.py`) | done, tested |
| `edge/control_api/` | per-server control API (was `detection_api.py`) | done, tested |
| `edge/boot/` | boot config, mediamtx template, systemd units, deploy and image scripts | done, tested |
| `rc/gimbal_agent/` | MK15 gimbal agent (was `gimbal_control.py`) | done, tested |
| `rc/termux/` | one-line installer and self-updating boot script for the MK15 | done |
| `central/` | admin control room, client portal, registry, discovery, deploys, updates | done, tested |
| `launcher/` | AgrocastLauncher.exe: one-click OBS streaming for the client's laptop | done, tested |

## The AI worker, module by module

| Module | One job |
|---|---|
| `settings.py` | where to connect (localhost by default) and the API key from the environment |
| `video_in.py` | read RTSP on its own thread, newest frame only |
| `detector.py` | YOLOv8, model switching in the background |
| `tracking.py` | ByteTrack ids |
| `reid.py` | optional OSNet fingerprints |
| `counting.py` | in-frame, total and unique counts |
| `follow/geometry.py` | frame offset to real angle |
| `follow/controller.py` | pulse-and-confirm state machine |
| `follow/locator.py` | which box is the target; re-lock by appearance |
| `follow/engine.py` | ties locator and controller together |
| `overlay.py` | drawing |
| `video_out.py` | ffmpeg/NVENC encoder that restarts itself |
| `state.py` | the only data shared between threads |
| `api_client.py` | every HTTP call, with timeouts |
| `comms.py` | all networking, one guarded job per endpoint |
| `pipeline.py` | one frame through all of the above, each feature guarded |
| `main.py` | builds the real parts and runs the loop |

## The control API, module by module

| Module | One job |
|---|---|
| `app.py` | builds the app; one route module per area; errors fail one request, not the server |
| `auth.py` | API key from the `X-Api-Key` header or `?apikey=`, constant-time compare |
| `store.py` | SQLite for what must survive restarts (atomic); memory for live state |
| `routes/settings_routes.py` | classes, confidence, model, overlay, follow speed/switch |
| `routes/cameras_routes.py` | add, rename, remove cameras |
| `routes/counts_routes.py` | live counts, per-camera resets, sessions |
| `routes/gimbal_routes.py` | manual control, one-shot actions, presets, the remote's 10 Hz poll |
| `routes/follow_routes.py` | follow target and commands, clickable box list |
| `routes/health_routes.py` | `/health`, worker heartbeats, `/status` for the admin lights |
| `mediamtx.py` | asks mediamtx whether video is arriving |

Same routes, inputs and replies as the original, so today's website and remote work
against it unchanged. On first start it imports the original `agrocast_data.json`, so
existing cameras, settings, presets and sessions carry over.

Run: `python -m edge.control_api` (reads `AGROCAST_API_KEY`, `AGROCAST_DB`).

## The gimbal agent (MK15 remote), module by module

| Module | One job |
|---|---|
| `siyi.py` | SIYI packet format, CRC16, payload encoders and reply decoders (no I/O) |
| `gimbal.py` | the gimbal over UDP; replies are CRC-checked |
| `config.py` | `~/.agrocast/agent.json`: client, camera and device token, no IP |
| `discovery.py` | asks central which server to use; falls back to the last good one |
| `link.py` | HTTP to the server's control API; looks the server up again if it stops answering |
| `bridge.py` | the 10 Hz loop and its safety rules (manual wins, stale = stop, failsafe stop) |
| `updater.py` | notices a new version on central; `start-agent.sh` verifies and swaps it |

Set up a remote once, from Termux:
`curl -fsSL https://livestreamxk.com/api/agent/install.sh | bash -s -- <client> <camera_id> <device_token>`
(the admin control room will show this line with the values filled in). After that it
starts at power-on, finds its server by itself and updates itself.

For bench testing without central, put `api_base` and `api_key` in `agent.json` instead.

## Central, module by module

| Module | One job |
|---|---|
| `registry.py` | SQLite: clients, servers, cameras, devices, agent releases, admins, audit log |
| `cloud.py` | all AWS calls: server state/IP, start, stop, tag (EC2); API keys (Parameter Store) |
| `status.py` | live state + IP per server, edge health lights; last known values if AWS is down |
| `sizing.py` | plan + camera count -> which server(s) |
| `security.py` | password hashing, device tokens, signed cookies, login throttling |
| `releases.py` | reproducible, versioned gimbal agent packages; publish and rollback |
| `edge_client.py` | HTTP to edge servers, with the API key added server-side |
| `routes/discover_routes.py` | "where is my server?" for remotes and launchers |
| `routes/agent_routes.py` | installer, boot script and packages for the MK15 |
| `routes/portal_routes.py` | client login and the proxy to the client's own server (replaces `proxy.php`) |
| `routes/admin_routes.py` | the admin control room's actions |
| `routes/edge_routes.py` | what a server's deploy downloads, through signed 15-minute links |
| `operations.py` | create servers, deploy, logs, restart (EC2 + SSM Run Command) |
| `jobs.py` | long actions in the background, each with a state and a log |
| `autostop.py` | stop idle servers after N minutes (per client, off by default) |
| `web/admin/` | the control room page |
| `web/portal/` | the client website, split into files (was `drone_stream_portal.html`) |
| `demo.py` | `python -m central demo`: everything on a laptop with simulated AWS |
| `deploy/aws_setup.py` | one-time AWS setup: roles, firewall, server images, launch templates (dry run first) |
| `deploy/install_central.sh` | install or update central on the website machine |

Run: `python -m central` (on the website machine, behind its web server).
Add an admin: "Admins" in the control room (top bar); the first one with `python -m central create-admin <name>`.
AWS access comes from the machine's IAM role; the policy it needs is `central/iam-policy.json`.

## Edge server boot, module by module

| File | One job |
|---|---|
| `boot/configure.py` | at boot: public IP into mediamtx, one AI worker per camera; during deploy: write config |
| `boot/mediamtx.yml.tmpl` | mediamtx settings; only OBS with the client's password can publish |
| `boot/systemd/*.service` | mediamtx, control API, boot step, `agrocast-worker@<stream>` |
| `boot/deploy.sh` | run by central over SSM: verify, switch, restart, health check, roll back |
| `boot/build-image.sh` | once, to make the golden server images |

## OBS launcher

`launcher/agrocast_launcher/`: `config.py` (the file from the admin room), `discovery.py`
(ask central), `obs.py` (profile, scene, start/stop OBS), `core.py` (wait, stream, follow
IP changes, keep streaming if central is down), `__main__.py` (the small window).
Build: `powershell -ExecutionPolicy Bypass -File launcher\build.ps1`.

## Tests

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

No GPU, drone, network or AWS account needed (AWS is simulated with moto). The fault-isolation tests break one feature at a time
(detector, ReID, follow, encoder) and check that everything else keeps running. The
gimbal tests check every packet byte-for-byte against the original `gimbal_control.py`
(read from the backup folder; skipped if it isn't there).
