# Auto-follow: how it works, what was fixed (Oct 2026), what still needs a flight

Branch `ai-follow-robustness` (from main a1b8b97). Code: `edge/ai_worker/follow/`, `pipeline.py`,
`comms.py`, `tracking.py`, `video_in.py`, the follow routes of the control API, and
`central/web/portal/js/follow.js`. Tests: `tests/edge/test_follow_scenarios.py` (simulated
flights), `tests/edge/test_follow_robustness_units.py`, plus the existing follow tests.

## The path, end to end

1. The portal sends the clicked box's track id **and its position** (`set_follow_target`).
2. Every frame the worker measures the **camera's own motion** from the picture (sparse optical
   flow on corners away from detected objects, `follow/motion.py`), detects (YOLO), tracks
   (ByteTrack), then `FollowEngine.step`:
   - `TargetLocator` decides which box is the target, using a Kalman filter of the target on the
     motion-compensated picture (`follow/target_filter.py`);
   - `PulseController` decides a bounded pulse (or holds), one unseen correction at a time.
3. Comms sends the pulse to the control API **at once**, and its stop **at the pulse's end
   time**; the MK15 bridge hears it at once (its poll is held open until something changes)
   and drives the SIYI gimbal.

## What was wrong (main a1b8b97) and what changed

| # | Problem (where) | Effect | Change |
|---|---|---|---|
| 1 | `comms.py:114` re-posted the last correction every 0.1 s with a fresh server time | stream stall, reconnect or model switch mid-pulse: **the gimbal kept turning** | a correction older than 0.5 s (wall clock of the video loop) is replaced by "hold"; a pulse stops at its own `until`; 15 s without video gives up |
| 2 | `pipeline.py:65` skipped follow while a model loaded | same runaway as 1 | covered by 1 |
| 3 | `pipeline.py:105` follow errors held the camera but never reset follow | a bad state failed every frame | follow is reset after an error |
| 4 | `video_in.py` no open/read timeout, reconnects invisible | long stalls; ByteTrack carried ids onto other objects after a reconnect | 5 s timeouts; a reconnect, a new resolution (ZT6 thermal 640x512) or a picture cut restarts the tracker; ids stay unique across restarts |
| 5 | `locator.py:44` followed id trusted blindly | id swap between crossing look-alikes = following the wrong one | the followed box must stay on the predicted track; during a crossing it coasts and decides at the split by motion (or appearance) |
| 6 | `locator.py:91` re-lock = nearest same-class box near the LAST position | bystander grabbed after an occlusion; two look-alikes = coin toss | search around the PREDICTED position with a radius growing with time lost; ids seen together with the target are excluded; equally-close candidates = wait, not guess; size check |
| 7 | `reid.py:45` crops < 12 px give no signature, which also disabled the position fallback | far targets never re-acquired | too-small candidates fall back to the careful position rules |
| 8 | `locator.py:74` signature refreshed even overlapped / after a swap | signature drifts to the other object | not refreshed while overlapped, nor when the new look is far from the old |
| 9 | `locator.py:51` a clicked id already gone was never found | "following" nothing until timeout | seeded from where this id was last seen, or the clicked box |
| 10 | `engine.py:41` only the latest re-acquired id counted as our own echo | spurious full resets | every id of this target counts |
| 11 | exact class match | car seen as truck = lost | car/bus/truck, bicycle/motorcycle and animals count as one kind |
| 12 | detector conf filtered before ByteTrack | its low-score association never ran, more id changes | detection at 0.1 for the tracker; display/counts still use the slider |
| 13 | YOLO at 640 px on 1080p | far targets vanish | a second detection on a crop around a small or missing target |
| 14 | `controller.py:130` 6 deg/s x 0.2 s floor | at high zoom one pulse > the deadzone: **ping-pong** (sim: 3-9 reversals at 30x) | each axis' pulse is sized for the command path's worst case (+0.2 s); shorter pulses, then a wider deadzone at very high zoom |
| 15 | `controller.py:94` confirm = "box moved 2%" | the target's own motion confirmed unseen pulses (pulse stacking) | confirmed when the SCENE moved the pulse's way and stopped; box-only fallback must move in the pulse's direction; a pulse that provably never moved is re-decided early |
| 16 | `controller.py:72` "camera still" window ended 0.15 s after the pulse, the video shows it ~0.8 s later | velocity contaminated | velocity comes from the motion-compensated filter |
| 17 | gaps not seen by the controller | stale confirm after occlusion/stall | a target back after > 0.6 s re-baselines |
| 18 | zoom changes move boxes radially | false confirms, gate jumps | zoom change rescales the filter and re-baselines the confirm |
| 19 | ZR10 optics only | wrong angles on a ZT6 | ZT6 normal 84.5 deg, ZT6 thermal ~32.9 deg (estimated), from the reported model and the portal's view |
| 20 | one pulse per ~1 s cycle | fast targets outrun follow | bounded lead (only with a measured velocity): decide on where the target will be, pulse up to 0.6 s / 2x speed / 35% of the view |
| 21 | portal banner just vanished | operator doesn't know why | "Searching...", "Video paused - camera held", "Lost - click it again" |

Each of 1, 5, 6, 14, 20 and the "wait, don't guess" rule has a scenario test that fails when
that one fix is switched off (checked by switching each off).

## Fault isolation

Follow still runs inside the pipeline's guard; each new piece has its own guard
(`follow_view`, `follow_motion`, `follow_crop`, `detect_crop`, `track_reset`, `follow_reset`),
ReID failures inside follow only mean "no appearance", and comms holds the camera whenever
follow stops producing results. Video and detection never depend on follow.

## Still unproven without a flight

- **Lead for fast targets** (`use_lead`): the riskiest change. Bounded and only used with a
  velocity measured on the motion-compensated picture; set `use_lead=False` in `params.py` to
  fall back to plain pulses.
- **Camera-motion measurement on real video**: drone sway, compression and night thermal noise.
  If it is unreliable the code falls back to the box-only confirm (the old, proven behaviour),
  but sway in the pulse's direction could confirm a pulse early.
- **Real gimbal speed per command unit**: the sim assumes ~1 deg/s per unit and passed at
  0.6x and 1.6x of that.
- **ZT6 thermal field of view** (32.9 x 26.6 deg) is computed from the 13 mm lens and an assumed
  12 um pixel pitch.
- **Crop detection pass**: not run against a real YOLO model here (fakes only); tracking.py's
  crop merge and id handling were run against real ByteTrack (supervision 0.26.1).
- **Both (split) view**: the thermal inset can show a second copy of the target; the "wait, don't
  guess" rule covers re-acquisition, nothing masks the inset.
- Not changed: the MK15 bridge (still speed commands polled every 0.1 s) and the disabled
  predictive controller. Commanding absolute angles (SIYI 0x0E) is still the real fix for
  timing jitter.

What to log in the field: `[FOLLOW]` lines now show the deadzone, the lead, and for each
confirm whether it was by scene or box with the measured vs expected shift: that ratio is the
gimbal's real speed per command unit.
