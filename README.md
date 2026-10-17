# Agrocast LiveStream v2

Live drone video, AI detection and auto-follow, rebuilt as small independent services
that can be set up, started and updated from an admin control room.

- Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Original code (untouched, read-only): `D:\Projects\Agrocast\LiveStream_original`,
  SHA-256 checksums in `D:\Projects\Agrocast\LiveStream_original_checksums.txt`

## Layout

| Folder | What | Status |
|---|---|---|
| `edge/ai_worker/` | AI worker, one process per camera (was `detection.py`) | done, tested |
| `edge/control_api/` | per-server control API (was `detection_api.py`) | done, tested |
| `edge/boot/` | boot script, systemd units, mediamtx config | planned |
| `rc/gimbal_agent/` | MK15 gimbal agent (was `gimbal_control.py`) | next |
| `central/` | admin control room, registry, discovery, portal + proxy | planned |
| `launcher/` | one-click OBS streamer for the client's laptop | planned |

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

## Tests

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

No GPU, drone or network needed. The fault-isolation tests break one feature at a time
(detector, ReID, follow, encoder) and check that everything else keeps running.
