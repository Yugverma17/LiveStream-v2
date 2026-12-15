# Agrocast LiveStream v2: notes for Claude

Read this first when working in this repository (on any machine).

## What this is

Live drone video, AI detection and auto-follow for Agrocast clients, run from one website:
**livestreamxk.com**. One sign-in page for clients (their portal) and admins (the control room).

- `central/`: FastAPI app + SQLite registry = the website, client portal, admin control room,
  discovery, deploys, costs. Runs on the website server (see Deploy).
- `edge/`: what runs on each client's AWS server (EC2): control API, AI worker, mediamtx config,
  boot/deploy scripts. Deployed from the control room through SSM (no SSH to edge servers).
- `launcher/`: AgrocastLauncher.exe for the drone PC (installs OBS, finds the capture card, streams).
- `rc/`: MK15 remote: `gimbal_agent/` (Python) and `android/` (the "Agrocast Remote" app).
- Design: `docs/ARCHITECTURE.md`. Setup from scratch: `docs/SETUP.md`. New laptop: `docs/NEW_LAPTOP.md`.

## Rules the owner set

- **No secrets in this repository**, ever. Secrets live in AWS Parameter Store (per client) or in
  files kept OUTSIDE the repo (see docs/NEW_LAPTOP.md). Check before every commit.
- The GitHub repo is **private** (Yugverma17/LiveStream-v2). The old original code is the separate
  repo Yugverma17/LiveStream: never change it.
- Commit with a clear message, with no Claude co-author lines (GitHub must show only the owner).
- **Always keep both GitHub repos at the latest `main`** (owner, 15 Dec 2026): after every change
  to `main`, push it to the private repo (`origin`, Yugverma17/LiveStream-v2) AND to the company
  repo https://github.com/Agrocast-Analytics-Pvt-Ltd/LivestreamXK. Their histories are separate
  (the company copy has older commits' Claude lines removed): never force-push either. To update
  the company repo, cherry-pick the new commits (`git rev-list --reverse xk-synced..main`; the
  `xk-synced` tag is local only) onto a fresh clone of its `main`, check that the file tree equals
  ours, push, then `git tag -f xk-synced main`. Unmerged branches stay local.
- Changing Apache on the website server: backup + `apachectl configtest` + owner's OK first. That
  server hosts ~34 other sites.
- Deleting AWS resources (servers, disks, key pairs) only when the owner says so.
- Run the tests before deploying.

## Tests

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt     (Linux/macOS: .venv/bin/python)
.venv/Scripts/python -m pytest -p no:warnings -q               (about 9 minutes, ~350 tests)
.venv/Scripts/python -m central demo                           (local demo with simulated AWS on :8000)
```
Tests never touch real AWS (moto). Run the full suite in the background; if it seems stuck,
use `-o faulthandler_timeout=90` to see where.

## Deploy central (the website)

From this folder, with the server key next to the repo (`../Agrocast.pem`):
```
git archive -o ../agrocast.tar.gz HEAD
scp -i ../Agrocast.pem ../agrocast.tar.gz ubuntu@13.203.148.195:/tmp/
ssh -i ../Agrocast.pem ubuntu@13.203.148.195 "rm -rf /tmp/agrocast && mkdir -p /tmp/agrocast && tar -xzf /tmp/agrocast.tar.gz -C /tmp/agrocast && sudo bash /tmp/agrocast/central/deploy/install_central.sh"
```
Then check: `systemctl is-active agrocast-central` on the server and https://livestreamxk.com/admin/
returns 200. The install keeps the database and keys (/var/lib/agrocast-central).
Only committed code is deployed (git archive HEAD).

Edge servers get new code from the control room: **Publish** (top bar), then **Deploy** per server.

## Where things run

- Website server: ubuntu@13.203.148.195 (arm64, Ubuntu 22.04), service `agrocast-central` on
  127.0.0.1:8000 behind Apache. Central's AWS access: IAM user agrocast-central-user, keys in
  /etc/agrocast-central/aws.env on that server (policy: central/iam-policy.json, applied as
  arn:aws:iam::836548370100:policy/agrocast-central).
- AWS account 836548370100, region ap-south-1 (Mumbai). Edge images ami-0e26453e2644eb8f0 (live),
  ami-08267f01a7917c401 (ai); launch templates agrocast-edge-live / agrocast-edge-ai; security
  group agrocast-edge. Admin CLI user on the owner's laptop: harsh-admin.
- Billing: the cost allocation tag `agrocast-client` is active, so the control room shows each
  client's actual AWS bill (Cost Explorer; updated about once a day).

## Things learned the hard way

- SSM Run Command runs /bin/sh (dash): deploy scripts run inside `exec bash <<'EOF'`.
- /opt/agrocast/python on edge servers must be a launcher script, not a symlink (venv).
- AI worker needs supervision < 0.27 (0.27+ removed ByteTrack).
- OBS capture device id = "name:path" with OBS escaping ('#' -> '#22', ':' -> '#3A').
- The drone-PC stream is 720p x264 superfast 2500 kbps (1080p overloaded the laptop CPU).
- Browsers cached old pages: web files are served with Cache-Control: no-cache.
- The first AI deploy installs big packages; deploy logs: control room -> server Logs -> deploy-log.
- AWS often has no spare g4dn.xlarge in bardoli's zone (ap-south-1a): Start fails with
  InsufficientInstanceCapacity. Control room -> server -> Size: start it bigger for the day,
  then Back to usual size once stopped. Needs the ResizeOnly... statement of
  central/iam-policy.json applied in AWS (`aws_setup.py --apply --central user`, owner's login).

## Not yet tested on real hardware

- The Agrocast Remote app on a real MK15.
- MK15 sending the camera video itself (no laptop): `docs/MK15_DIRECT_STREAM_TEST.md`; tested
  against mediamtx + ffmpeg on a laptop only. Way back: `docs/ROLLBACK_LAPTOP_PATH.md`.
- Auto-follow robustness (branch ai-follow-robustness): simulated only; flight checklist and
  the riskiest parts in `docs/AUTO_FOLLOW.md`.
- Measuring objects (portal Gimbal tab -> Measure): the sums are tested, real sizes against a
  tape measure are not. The drone's height from the MK15's telemetry works on Drone 1's MK15
  (needs SIYI TX > Datalink > Connection = UDP); not yet checked in flight. See `docs/MEASURE.md`.
- Old stopped servers from before this system (sentinel-gpu, agrocast-main-*, Client1-*) still
  cost ~$29/month in disks; the owner decides about them.
