# Setting it up and testing it

Two stages. Do stage 1 first: it costs nothing and touches nothing real.

1. **Demo on your laptop**: the admin room, the client portal, discovery and deploys
   against a simulated AWS. About 10 minutes.
2. **The real thing on AWS**: one-time account setup, then one client end to end.

What has and hasn't been run so far:

| Part | Tested how |
|---|---|
| AI worker, control API, gimbal agent, central | automated tests (`pytest`) |
| AWS setup script (`aws_setup.py`) | against simulated AWS; the image build itself only on real AWS |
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

### A. One-time AWS setup (one script, about 40 minutes, mostly waiting)

1. On this PC, install the AWS CLI (aws.amazon.com/cli) and run `aws configure`. Type in
   the access key of an AWS user allowed to create IAM roles and EC2 resources, and
   region `ap-south-1`. You type the keys; they stay in your user folder, never in the repo.
2. See what would be created (changes nothing):

   ```powershell
   .venv\Scripts\python central\deploy\aws_setup.py
   ```

3. Create it all, including the two server images (a temporary server is started for
   each, set up through SSM, saved as an image and deleted; a GPU one runs ~15 minutes):

   ```powershell
   .venv\Scripts\python central\deploy\aws_setup.py --apply --images
   ```

   It makes: roles `agrocast-edge-role` and `agrocast-central`, the policy
   `agrocast-central` (from `central/iam-policy.json`), security group `agrocast-edge`
   (no SSH port), images `agrocast-edge-live` / `agrocast-edge-ai`, launch templates
   with the same names. Running it again only fills in what's missing.
4. If the website machine is an EC2 instance, give it central's role (find its id in the
   EC2 console):

   ```powershell
   .venv\Scripts\python central\deploy\aws_setup.py --apply --attach-central-to i-0123456789abcdef0
   ```

   If it is not EC2 (e.g. Lightsail, which can't take roles): create an IAM user with only
   the `agrocast-central` policy, make an access key for it, and on the website machine put
   it in `/etc/agrocast-central/aws.env` (owner root, mode 600) as two lines,
   `AWS_ACCESS_KEY_ID=...` and `AWS_SECRET_ACCESS_KEY=...`. Never in the code or the repo.

Prefer clicking? Everything the script does is listed in its header
(`central/deploy/aws_setup.py`), and `edge/boot/build-image.sh` is what runs on the image.

### B. Central on the website machine (about 10 minutes)

1. On this PC, in the repo folder: `git archive -o agrocast.tar.gz HEAD`
2. Copy `agrocast.tar.gz` to the website machine (13.203.148.195) with WinSCP or scp,
   then on that machine:

   ```bash
   mkdir -p /tmp/agrocast && tar -xzf agrocast.tar.gz -C /tmp/agrocast
   sudo bash /tmp/agrocast/central/deploy/install_central.sh
   ```

   It installs central as a service on `127.0.0.1:8000`, checks that it answers, and
   prints the next two commands: create your admin login, and the lines to add to the
   website's Apache (`central/deploy/apache-agrocast.conf`) or nginx
   (`central/deploy/nginx-agrocast.conf`) HTTPS settings.
3. Open `https://livestreamxk.com/admin/` and sign in.

To update central later: the same three commands with a new `agrocast.tar.gz`. The
database, clients and keys are kept.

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
7. Press **Stop**, then **Start** on the server. It comes back with a new IP; within a
   minute "IP in server config" shows **✓ synced**, and the remote, the laptop and the
   website carry on with the new IP by themselves.
8. **Code** on the client's page: open a file, change it, **Save as <client>'s version**,
   then **Deploy this client's code to its servers**. Only this client changes.

### Things to check on the first real run

These could only be checked on real hardware:

- mediamtx accepts the generated `mediamtx.yml` (written for v1.9.3):
  `journalctl -u mediamtx` from **Logs**.
- OBS accepts the generated profile and starts streaming by itself.
- The video plays in the portal (WebRTC to the server's IP on UDP 8189).
- On an AI server, the worker sees the GPU (`agrocast-worker@drone` log).
- The remote moves the gimbal and the readout updates.
