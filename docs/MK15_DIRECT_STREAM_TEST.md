# MK15 direct stream: test guide and design note

Goal: take the laptop, the HDMI cable and the capture card out of the live video path.
The MK15 remote already receives the camera's video over the drone radio; it can send that
video straight to the client's edge server.

```
Today:     ZR10 ──radio──► MK15 ──HDMI──► capture card ──► laptop (OBS) ──RTMP──► edge (mediamtx)
Proposed:  ZR10 ──radio──► MK15 ──────────────────── RTSP pulled, sent on as RTMP ──► edge (mediamtx)
```

Nothing after mediamtx changes: the AI worker reads `rtsp://localhost:8554/<stream>` and the
portal watches over WebRTC, whichever program publishes the stream.

## Status (2026-10-26): built into the Agrocast Remote app

The video sender is now part of the MK15 agent (`rc/gimbal_agent/video.py`, `rtsp.py`,
`rtmp.py`), in pure Python, so it reaches every MK15 through **Publish** in the control room
(the app updates itself; no new APK). It was chosen over the Kotlin/RootEncoder design below
because it updates over the air and can be tested on a laptop (`tests/rc/test_video.py`, also
against a real mediamtx 1.9.3 + ffmpeg).

How to use it:

1. Deploy central (adds the switch), then control room -> **Publish** the remote code (or use
   it for one client only first). Each MK15 installs it by itself within a few minutes.
2. In the SIYI app: camera main stream **H.264**, 720p or 1080p, 2-4 Mbps.
3. Control room -> the client -> Cameras -> **Video from: MK15 remote** for that drone.
   Within ~30 s the laptop launcher stops OBS ("video now comes from its MK15") and the MK15
   starts sending. Its screen shows "Video: sending 2.8 Mbps".
4. Back to the laptop: set **Video from: Laptop (OBS)**, start the launcher.

What it does about blurry / pausing video:

- The camera's own H.264 is passed on unchanged (no decoding, no re-encoding): camera
  quality, almost no CPU, so the MK15's own screen keeps running smoothly.
- Reading the camera never waits for the internet: a slow upload can't freeze the camera stream.
- If the upload falls more than 1.5 s behind, the waiting frames are skipped and sending
  resumes at the next keyframe (a short jump instead of a growing delay or grey smears).
- Frames that lost a piece on the way from the camera are never sent (no smears).
- Every 30 s the MK15's log (control room -> device -> Log) says: camera fps, sent fps, Mbps,
  frames skipped because the upload was too slow. Many skips = lower the camera bitrate.
- Cameras tried: `rtsp://192.168.144.25:8554/main.264` (ZR10, A8 mini), then `/video1`
  (ZT6, ZT30); directly, then tied to the drone link like the gimbal. Override with
  `camera_rtsp` in agent.json if needed.

Field-tested 2026-10-26 on bard Drone 2 (ZT6, Wi-Fi): 30 fps, 0.8-1.6 Mbps, no skipped
frames, Main / Thermal / Both switches fine. The ZT6 sends H.265 by default and its SIYI app
page has no codec option: the MK15 switches it to H.264 itself (SIYI SDK 0x20/0x21, the
camera confirms).

What else it copes with, each tested against two real mediamtx 1.9 + ffmpeg
(`tests/rc/test_video_field.py`; run with AGROCAST_MEDIAMTX and AGROCAST_FFMPEG set):

| Goes wrong | What happens |
|---|---|
| Camera / drone switched off or rebooted | "no camera picture"; sending resumes by itself when it is back |
| Server stopped, restarted or given a new IP | retries in 2-10 s, asks central again; resumes by itself |
| Picture changes (Main / Thermal / Both, other size) | a fresh stream on the server, about 1 s gap |
| Camera sends H.265 (now or after a view switch) | asks the camera for H.264, then carries on |
| Camera can't be switched to H.264 (bard's ZR10 says OK and keeps H.265) | sends its H.265 as it is to `<stream>_h265`; the server converts it to H.264 into `<stream>` (`edge/transcode.py`, started by mediamtx; GPU if there is one). MK15 shows "sending ... (H.265, converted on the server)" |
| Upload slower than the camera's bitrate | skips to the next keyframe, never more than 1.5 s behind; logged as "skipped N frames" |
| Wrong / changed publish password | "the server refused the video"; resumes when discovery gives the right one |
| Camera with B-frames | decode/display times kept apart (one glitch when first seen) |
| Wi-Fi takes the camera's traffic | camera connection tied to the drone link (as the gimbal) |
| Another sender (older launcher's OBS) on the same drone | MK15 says "another sender keeps taking this drone's stream - close OBS" |

Rolling out the H.265 conversion (needs both halves; edge first):
1. Deploy central (it carries the new edge and MK15 code).
2. Control room: Publish the server code, then **Deploy** each server whose drone has an
   H.265-only camera (mediamtx gets the `_h265` rule, its service the release's PYTHONPATH).
3. Then Publish the remote code. Until the server has the converter, an H.265-only camera
   shows no video, as before.
Cost: the conversion uses the server's GPU (AI plan) or about one CPU core at 720p (live plan).

Known limits:
- Laptops still have the launcher from before the switch: it stops OBS only when it starts
  while the drone is set to MK15, not when switched mid-stream. Close OBS before switching.
  A rebuilt launcher.exe (this branch's launcher code) fixes it.
- RTMP over TCP: on a very weak mobile link the stream may stall and reconnect; SRT would
  help (not enabled on the servers yet).
- Not yet tried: a ZR10 camera, a long flight on mobile data, MK15 heat and battery.

The Termux test below is still useful to diagnose a camera or network problem by hand.

Part 1 is a hand test with Termux and ffmpeg, no code changes.
Part 2 is the original design note (the app now does points 2-4 of it in Python).

---

## Part 1: test guide (needs the drone)

### What you need

- The drone with the SIYI ZR10, powered, linked to the MK15.
- The MK15 with internet (Wi-Fi first; a mobile hotspot in step 6), Termux installed
  (from F-Droid, as for `rc/termux/`).
- A client whose edge server you can start from the control room. Use a test client if you
  have one; the first camera's stream is called `drone` (later cameras `drone2`, `drone3`, ...).
- Your laptop with the AWS CLI (`harsh-admin`) or the AWS console, only to read the password.

### Step 1: set the camera stream to H.264, 2-4 Mbps

In the SIYI app on the MK15 (SIYI FPV), open the gimbal camera settings and set the **main
stream**:

| Setting | Value | Why |
|---|---|---|
| Video encoding | **H.264** | Browsers can't play H.265 over WebRTC, and plain RTMP (FLV) can't carry H.265 either. |
| Resolution | 1280x720 to start (1080p later if the uplink holds) | same as the laptop path today (720p) |
| Bitrate | **about 2-4 Mbps** (start at 2-3) | fits a mobile uplink; the laptop path sends 2.5 Mbps |

Menu names differ between SIYI app and firmware versions. If there is no bitrate setting,
note what the camera sends (step 2 shows it) and carry on.

Changing the stream also changes what the MK15 screen shows; that's expected.

### Step 2: confirm the camera's RTSP address from the MK15

SIYI documents `rtsp://192.168.144.25:8554/main.264` for the ZR10 and A8 mini. The gimbal agent
already reaches the same camera at `192.168.144.25:37260` (`rc/gimbal_agent/gimbal.py:16`), so
the MK15 can reach that address.

In Termux:

```
pkg update
pkg install ffmpeg
termux-wake-lock
ffprobe -rtsp_transport tcp rtsp://192.168.144.25:8554/main.264
```

`termux-wake-lock` keeps Termux running when the screen goes off.

Good result: a line like `Stream #0:0: Video: h264 ..., 1280x720, 30 fps`.

| You see | Meaning / what to try |
|---|---|
| `Video: hevc` | the camera is still on H.265: back to step 1 |
| `Connection refused` / timeout | try `rtsp://192.168.144.25:8554/video1` (other SIYI cameras) and `/main.264` without `-rtsp_transport tcp`; check the SIYI app still shows video |
| works only with the SIYI app closed | the camera allows one RTSP viewer at a time: write that down, it matters for part 2 |
| `Network is unreachable` | the MK15 lost the drone link, or Android routes 192.168.144.x through Wi-Fi: turn Wi-Fi off and retry, then report it |

Optional dry run without a server, 20 seconds to a file you can play on the MK15:

```
ffmpeg -rtsp_transport tcp -i rtsp://192.168.144.25:8554/main.264 -t 20 -c copy -an /sdcard/Download/zr10-test.mp4
```

### Step 3: get the server address and the publish password (safely)

1. Start the client's server in the control room (livestreamxk.com/admin/) and wait for
   **running**. Copy its public IP from the server row (the copy button).
2. Stop the laptop launcher / OBS for that camera if it is running (see "Never both" below).
3. Read the client's publish password on **your laptop**, from Parameter Store:

   ```
   aws ssm get-parameter --region ap-south-1 --with-decryption --name /agrocast/clients/<client-id>/publish_pass --query Parameter.Value --output text
   ```

   (or AWS console: Systems Manager -> Parameter Store -> `/agrocast/clients/<client-id>/publish_pass`
   -> Show decrypted value).

Rules for the password:

- **Type it yourself** into Termux on the MK15. Never paste it into a chat (including Claude),
  a ticket, a screenshot or a file in the repository.
- Use `read -s` (below) so it is not shown on screen and not saved in Termux's history.
- The password is per client. If it ever leaks, rotate it (new value in Parameter Store, then
  restart the server so the boot script writes it into mediamtx).

### Step 4: send the video from Termux

```
read -p "Edge IP: " EDGE
read -s -p "Publish password: " PASS; echo
ffmpeg -rtsp_transport tcp -i rtsp://192.168.144.25:8554/main.264 -c copy -an -f flv "rtmp://$EDGE:1935/drone?user=publisher&pass=$PASS"
```

- `-c copy`: no re-encoding, so the MK15's CPU only moves bytes.
- `-an`: video only (the camera sends no useful audio).
- Use the camera's stream name instead of `drone` if you test another camera.
- Stop with Ctrl+C. Afterwards: `unset PASS`.

| ffmpeg says | Meaning |
|---|---|
| `frame= ... fps= ... bitrate= ...` counting up | sending: go to step 5 |
| `401` / `Server error` / `Connection reset` right away | wrong password or stream name |
| `Connection timed out` on 1935 | wrong IP, server not running, or the MK15's network blocks outgoing 1935 |
| `Non-monotonous DTS` warnings | usually harmless; if the portal stutters, add `-fflags +genpts` before `-i` |
| `Codec hevc is not supported in FLV` | the camera is on H.265: step 1 |

### Step 5: what to check

| Check | How | Pass |
|---|---|---|
| Live video in the portal | sign in as the client, open the camera | plays within a few seconds, no freezes over 5 minutes |
| AI video (AI plan only) | portal: AI view | boxes on the video; the AI worker log shows no decode errors |
| Admin "video" light | control room -> server status | **video** turns green within ~5 s of starting ffmpeg, goes off after Ctrl+C |
| Gimbal control still smooth | move/zoom the camera from the portal while streaming | same feel as without streaming (the agent shares the uplink) |
| Latency, compared with the laptop path | point the camera at a phone showing a stopwatch; photograph the phone and the portal together. Do it once with the laptop path and once with Termux, same server, same bitrate. | MK15 path no worse than the laptop path |
| Survives a server restart | stop and start the server in the control room (its IP changes) | ffmpeg fails; restart it with the new IP. (The real app will do this by itself; see part 2.) |

### Step 6: MK15 heat, battery and upload over a mobile hotspot

Connect the MK15 to a phone's mobile hotspot instead of Wi-Fi and stream for **30 minutes**
with the gimbal agent running.

| Measure | How | Write down |
|---|---|---|
| Upload | ffmpeg's `bitrate=` and `speed=` (speed should stay at 1.0x); the hotspot phone's data counter | Mbps sent; data used per 30 min (3 Mbps ≈ 1.35 GB per hour) |
| Battery | battery % at start and end; repeat 30 min without streaming | % per 30 min, with and without |
| Heat | back of the MK15 by hand, and `cat /sys/class/thermal/thermal_zone*/temp` in Termux (may not be readable) | warm / hot / throttling or app slowdowns |
| Dropouts | portal freezes, ffmpeg errors when the hotspot signal drops | how many, and does ffmpeg stop or recover |

If ffmpeg stops when the mobile signal drops, that is expected for RTMP over TCP; the real
app must restart it (part 2), and SRT is the longer-term fix.

### Never both at once

mediamtx by default lets a new publisher take over a stream, so if the laptop (OBS) and the
MK15 both send to `drone`, they keep kicking each other off. Stop OBS/the launcher before the
Termux test, and close Termux before going back to the laptop.

### Go back to the laptop path

Ctrl+C in Termux, `unset PASS`, then start AgrocastLauncher.exe as usual. Nothing on the
server was changed by this test.

### Report back

Send (without the password or IP): which RTSP address worked, codec/resolution/bitrate from
ffprobe, whether the SIYI app had to be closed, portal + AI result, latency of both paths,
the step 6 numbers, and any ffmpeg errors. That decides whether part 2 is worth building.

---

## Part 2: design note for the real build (after part 1 passes)

### 1. A "video sender" in the Agrocast Remote app

Next to the gimbal agent, in the same foreground service (`AgentService`), a small Kotlin
component that pulls the camera's RTSP stream and republishes it as RTMP **without
re-encoding** (H.264 packets in, the same packets out). No decoding means low CPU and heat.

- **Recommended:** an Android RTSP client that hands out raw H.264 frames (for example
  alexeyvasilyev's `rtsp-client-android`) feeding **RootEncoder**'s RTMP publisher
  (`RtmpClient`: set SPS/PPS, then `sendVideo` per frame). Both are plain Gradle
  dependencies; pin exact versions when building.
- **Fallback:** ship a small ffmpeg executable built from source (only the RTSP demuxer, FLV
  muxer and network code, LGPL) as a native library and run the exact command tested in part 1
  as a child process. Closest to what was tested, but we'd own the ffmpeg build.
- **Not** FFmpegKit: retired, its binaries are no longer published.

Kotlin (not the Python agent) does the video, because the libraries are Java/Kotlin and
video should not share the gimbal loop's thread. The Python agent stays the single place that
talks to central; it hands the ingest address to the Kotlin side (for example a small
`video.json` in the app's private files, mode 0600, or a `bootstrap.video_target()` call).

The app screen and notification show the video state next to the gimbal state: "Video:
sending 2.8 Mbps", "Video: no camera", "Video: server off", "Video: from laptop".

### 2. Extend `GET /api/discover/remote` with the RTMP ingest

Today only `/api/discover/launcher` returns the ingest (`central/routes/discover_routes.py`),
and a device token only works for its own kind, so the remote can't ask that endpoint. Add
the same fields to the remote's answer, built the same way:

```
200 {"server_state": "running", "api_base": "http://<ip>:5000", "api_key": "...",
     "stream": "drone", "ingest_url": "rtmp://<ip>:1935/drone?user=publisher&pass=..."}
```

- Return `ingest_url` only when this camera's video comes from the remote (see 4), so a
  remote that only controls the gimbal never holds the publish password.
- Same error handling as the launcher: Parameter Store unreachable -> 503 and the remote keeps
  its last target; no password -> no `ingest_url`.
- Tests next to the launcher's in `tests/central/test_discover_routes.py`.

### 3. Follow IP changes like the gimbal agent and the launcher

- Ask on start, then every 30 s while streaming (as `launcher/agrocast_launcher/core.py`), and
  right away when the RTMP connection drops or the API stops answering (as `link.py`).
- New address -> stop and restart the sender. Server stopped -> stop sending, keep checking.
- Central unreachable -> keep sending to the last address (cached with `last_server.json`,
  same 0600 file handling). Token refused (403) -> stop sending, like the gimbal.
- Camera gone (RTSP fails) -> retry every few seconds; it comes back when the drone link does.

### 4. The laptop launcher stays as a fallback; never both for one camera

- Add a per-camera setting in the control room: **video from: laptop | remote** (default
  laptop, so nothing changes for existing clients).
- Central enforces it: `/discover/remote` gives the ingest only when set to remote;
  `/discover/launcher` answers a new state (e.g. `"video_from_remote"`) when set to remote, and
  the launcher says "This camera's video comes from the MK15" instead of starting OBS.
- So switching back to the laptop is one click, and the two can't fight over the stream.

### 5. Later: SRT ingest for mobile networks

RTMP over TCP stalls and then drops on a weak mobile link, and sends the publish password in
the clear. SRT recovers from packet loss with a small fixed delay and can encrypt (passphrase).
Today mediamtx has `srt: no` (`edge/boot/mediamtx.yml.tmpl`) and the `agrocast-edge` security
group has no SRT port (`central/deploy/aws_setup.py`). Turning it on means: enable SRT in the
template (publish auth still per client), open UDP 8890 in the security group, and return an
`srt://` ingest from discovery. Do it after the RTMP version has been flown, so there is a
baseline to compare with.

### 6. If the MK15 path falls short

If part 1 shows the MK15 can't carry it (RTSP not reachable from Android, overheating, battery
drain, the SIYI app and the sender can't share the stream), the other way to drop the laptop:

- a small **4G video encoder** on the drone, fed by the camera's Ethernet/HDMI, publishing
  RTMP/SRT straight to the edge (no radio hop to the ground at all); or
- a **companion computer** on the drone (Raspberry Pi class with a 4G modem) running the same
  ffmpeg command as part 1.

Both need weight, power and a SIM on the drone, and mobile coverage over the field.

### Order of work, once the owner gives the go-ahead

1. Part 1 on real hardware; decide.
2. Central: `video from` setting + `/discover/remote` ingest + launcher state, with tests.
3. App: video sender, status in the app, IP following.
4. One flight with a test client, then one client, laptop kept as fallback.
5. SRT, if mobile links are the weak point.
