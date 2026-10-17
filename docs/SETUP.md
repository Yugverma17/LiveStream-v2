# Setting it up and testing it

Two stages. Do stage 1 first: it costs nothing and touches nothing real.

1. **Demo on your laptop**: the admin room, the client portal, discovery and deploys
   against a simulated AWS. About 10 minutes.
2. **The real thing on AWS**: one-time account setup, then one client end to end.

What has and hasn't been run so far:

| Part | Tested how |
|---|---|
| AI worker, control API, gimbal agent, central | automated tests (`pytest`) |
| Admin room and client portal pages | in a browser against the demo |
| `deploy.sh`, `start-agent.sh` | the real scripts, run by bash in a temporary folder |
| Golden image, mediamtx config, systemd units on a real server | **not yet**: first run is stage 2 |
| AgrocastLauncher.exe with real OBS and a capture card | **not yet**: built, logic tested |
| Gimbal agent on a real MK15 + gimbal | **not yet**: packets match the original byte for byte |

---

## Stage 1: demo on your laptop

From `D:\Projects\Agrocast\livestream` in PowerShell:

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m central demo
```

It prints the admin address and a one-time admin password. Then:

1. Open `http://127.0.0.1:8000/admin/` and sign in as `admin`.
2. **+ New client**: id `acme`, plan AI, 3 cameras. Leave "Create the server(s) now" on.
   Watch the job under **Jobs** turn green. The server shows `running`, a live IP and
   the code version, and the three cameras appear.
3. Press **Stop**, then **Start**: the state and IP change. (The demo's IPs are fake.)
4. **Portal password**: Generate, Save.
5. **+ Remote / OBS laptop**: make one of each. The remote shows its Termux install line;
   the laptop gives you `agrocast-launcher.json` to download.
6. Open `http://127.0.0.1:8000/portal/`, sign in with `acme` + that password. You see the
   cameras, settings, gimbal buttons, counts and sessions working through central.
   Video stays "Connecting…" in the demo: there is no real video server behind it.
7. **Publish** (edge code) after changing a file, then **Deploy**: the server's version
   changes. **Versions** lets you roll back.

Each start of the demo begins empty. Stop it with Ctrl+C.

Run all automated tests (about 10 minutes, no AWS needed):

```powershell
.venv\Scripts\python -m pytest
```

---

## Stage 2: the real thing on AWS (region ap-south-1, Mumbai)

### Before anything: the leaked key

The public GitHub repo still contains `agrocast-main-key.pem`. Before using AWS for
this, tell your manager, delete that key pair in EC2 → Key pairs, and make the repo
private. The new system needs no `.pem` at all.

### A. One-time AWS setup (console, about 1 hour)

1. **Role for client servers.** IAM → Roles → Create role → AWS service, EC2 → attach
   `AmazonSSMManagedInstanceCore` → name `agrocast-edge-role`.
   (Details: `edge/boot/iam-edge-role.md`.)
2. **Role for central.** IAM → Policies → Create policy → JSON → paste
   `central/iam-policy.json` → name `agrocast-central`. Then IAM → Roles → Create role →
   EC2 → attach `agrocast-central` → name `agrocast-central-role`. Attach this role to
   the **website machine** (EC2 → the instance → Actions → Security → Modify IAM role).
   If the website machine is **not** an EC2 instance (e.g. Lightsail, which can't take
   roles): instead create an IAM user with only the `agrocast-central` policy, make an
   access key for it, and put it on the website machine in
   `/etc/agrocast-central/aws.env` (owner root, mode 600) as two lines,
   `AWS_ACCESS_KEY_ID=...` and `AWS_SECRET_ACCESS_KEY=...`. Never in the code or the repo.
3. **Security group** `agrocast-edge`: inbound TCP 1935 (OBS video), TCP 5000 (control
   API), TCP 8889 (video signalling), UDP 8189 (video) from anywhere. **No port 22.**
4. **Golden images** (once each, then rarely again):
   - Live: launch Ubuntu 24.04, t3.medium, role `agrocast-edge-role`.
   - AI: launch "Deep Learning OSS Nvidia Driver AMI GPU PyTorch (Ubuntu 22.04)" (the
     PyTorch one: it has `/opt/pytorch`, like your current GPU server), g4dn.xlarge,
     role `agrocast-edge-role`, 100 GB disk.
   - On each: Systems Manager → Session Manager → Start session (no SSH needed), then
     copy `edge/boot/` onto it (or `git clone` the private repo) and run
     `sudo bash edge/boot/build-image.sh live` (or `ai`).
   - Stop the instance → Actions → Image → Create image (`agrocast-edge-live` /
     `agrocast-edge-ai`). Then terminate the build instance.
5. **Launch templates**, EC2 → Launch templates → Create, one per image:
   - name `agrocast-edge-live` / `agrocast-edge-ai` (central uses these names)
   - AMI: the image from step 4; any instance type (central picks the size)
   - no key pair; security group `agrocast-edge`; IAM instance profile `agrocast-edge-role`
   - disk: 20 GB (live) / 100 GB (AI)
   - Advanced details → Metadata version: **V2 only**

### B. Central on the website machine

On the machine that hosts livestreamxk.com (13.203.148.195):

```bash
sudo useradd --system --home /var/lib/agrocast-central agrocast-central
sudo mkdir -p /opt/agrocast-central /var/lib/agrocast-central
sudo chown agrocast-central /var/lib/agrocast-central
# put the repository at /opt/agrocast-central/livestream (git clone of the PRIVATE repo, or copy it)
sudo python3 -m venv /opt/agrocast-central/venv
sudo /opt/agrocast-central/venv/bin/pip install -r /opt/agrocast-central/livestream/central/requirements.txt
sudo cp /opt/agrocast-central/livestream/central/deploy/agrocast-central.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now agrocast-central
cd /opt/agrocast-central/livestream
sudo -u agrocast-central AGROCAST_CENTRAL_STATE=/var/lib/agrocast-central /opt/agrocast-central/venv/bin/python -m central create-admin yug
```

Then add `central/deploy/apache-agrocast.conf` (Apache) or `central/deploy/nginx-agrocast.conf`
(nginx) to the site's HTTPS configuration and
reload Apache. Open `https://livestreamxk.com/admin/`.

The old `drone_stream_portal.html` and `proxy.php` keep working for existing clients
until you move them over. The new portal is at `https://livestreamxk.com/portal/`.

### C. First client, end to end

1. Admin room → **+ New client** → plan and cameras → Create. Follow the job: the server
   starts, SSM comes online (2-5 minutes), the code installs (the first time on an AI
   server, pip takes 5-10 minutes), the job turns green.
2. If the job fails, open it: the log shows the exact step. **Logs** shows any service.
3. **Portal password** → give the client their ID and password.
4. **Remote**: on the MK15 install Termux and Termux:Boot (from F-Droid or GitHub, not
   the Play Store), open Termux once, paste the install line from **+ Remote**.
5. **Laptop**: install OBS Studio, put `AgrocastLauncher.exe` (from
   `launcher\build.ps1`) and the downloaded `agrocast-launcher.json` in one folder,
   double-click the exe. First time only: in OBS, double-click "Capture card" and pick
   the capture device.
6. Check in the admin room: video, AI and remote lights turn green for that camera.

### Things to check on the first real run

These could only be checked on real hardware:

- mediamtx accepts the generated `mediamtx.yml` (written for v1.9.3):
  `journalctl -u mediamtx` from **Logs**.
- OBS accepts the generated profile and starts streaming by itself.
- The video plays in the portal (WebRTC to the server's IP on UDP 8189).
- On an AI server, the worker sees the GPU (`agrocast-worker@drone` log).
- The remote moves the gimbal and the readout updates.
