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
4. Give central its AWS access. Your website machine (13.203.148.195) is **not** in this AWS
   account, so central gets a limited IAM user instead of a role:

   ```powershell
   .venv\Scripts\python central\deploy\aws_setup.py --apply --central user
   ```

   Then in the IAM console: **Users → agrocast-central-user → Security credentials →
   Create access key → "Application running outside AWS"**. Keep the page open for
   step B4. This user can only do what `central/iam-policy.json` allows (see/start/stop/
   create Agrocast-tagged servers, run commands on them, read Agrocast's keys); it can't
   delete anything or touch your other servers.

Prefer clicking? Everything the script does is listed in its header
(`central/deploy/aws_setup.py`), and `edge/boot/build-image.sh` is what runs on the image.

### B. Central on the website machine (about 15 minutes)

The website machine is reached with the key file **`Agrocast.pem`** (the original
scripts used it; it's probably in `D:\Live Stream` on the work PC). Below,
`C:\keys\Agrocast.pem` stands for wherever you keep it.

1. On this PC, in the repo folder:

   ```powershell
   git archive -o agrocast.tar.gz HEAD
   ```

2. Copy it to the website machine:

   ```powershell
   scp -i C:\keys\Agrocast.pem agrocast.tar.gz ubuntu@13.203.148.195:/tmp/
   ```

3. Log in to it and install:

   ```powershell
   ssh -i C:\keys\Agrocast.pem ubuntu@13.203.148.195
   ```

   ```bash
   mkdir -p /tmp/agrocast && tar -xzf /tmp/agrocast.tar.gz -C /tmp/agrocast
   sudo bash /tmp/agrocast/central/deploy/install_central.sh
   ```

4. Give it the AWS key from step A4 (type the two values yourself; they never go in
   the repo or the chat):

   ```bash
   sudo nano /etc/agrocast-central/aws.env
   ```

   write two lines, `AWS_ACCESS_KEY_ID=...` and `AWS_SECRET_ACCESS_KEY=...`, save, then:

   ```bash
   sudo chmod 600 /etc/agrocast-central/aws.env && sudo systemctl restart agrocast-central
   ```

5. Do the two things the installer printed: create your admin login, and add the lines
   from `central/deploy/apache-agrocast.conf` to the site's Apache HTTPS settings
   (`apachectl configtest` before `systemctl reload apache2`, so a typo can't take the
   site down).
6. Open `https://livestreamxk.com/portal/`. It's the one sign-in page for everyone:
   a client's ID + password opens their panel; your admin username + password opens the
   control room, where **Open client panel** shows any client exactly as they see it.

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
4. Every camera gets its MK15 (and drone PC) entry by itself; see them on the client's page
   (**+ Remote / OBS laptop** adds more).
5. **Prepare each MK15 before it goes to the client** (clients never set up devices; their
   portal has no downloads and no codes): control room → client's page → the MK15's
   **Pairing code** → on the MK15 install the **Agrocast Remote** app (the control room's
   download link) → open it → type the code → Allow. It shows "Connected - Drone 1", starts
   by itself at every power-on and sends the drone's video itself (no laptop). Later code
   changes reach it from the control room (**Publish** the remote code); the client only
   switches the MK15 and the drone on.
   Drone PC (only if a client still uses the laptop path): the device's **Setup file** in
   the control room, run on that PC.
6. Check in the admin room: video, AI and remote lights turn green for that camera.
7. Press **Stop**, then **Start** on the server. It comes back with a new IP; within a
   minute "IP in server config" shows **✓ synced**, and the remote, the laptop and the
   website carry on with the new IP by themselves.
8. **Code** on the client's page: open a file, change it, **Save as <client>'s version**,
   then **Deploy this client's code to its servers**. Only this client changes.

### Updating the drone PC program

After changing the launcher: build it (`launcheruild.ps1`), then put it on central:

```powershell
scp -i C:\keys\Agrocast.pem launcher\dist\AgrocastLauncher.exe ubuntu@13.203.148.195:/tmp/
ssh -i C:\keys\Agrocast.pem ubuntu@13.203.148.195 "sudo install -D -o agrocast-central -m 644 /tmp/AgrocastLauncher.exe /var/lib/agrocast-central/downloads/AgrocastLauncher.exe"
```

New downloads get the new program; PCs already set up keep theirs until the client
downloads the setup file again.

### Building and updating the MK15 app (Agrocast Remote)

Once per PC, the Android build tools (about 2 GB, checksums verified):

```powershell
powershell -ExecutionPolicy Bypass -File rc\android\install-tools.ps1 -AcceptAndroidSdkLicense
```

Build, then upload it to central (the portal offers it to clients):

```powershell
powershell -ExecutionPolicy Bypass -File rc\androiduild-app.ps1
scp -i C:\keys\Agrocast.pem rc\android\dist\AgrocastRemote.apk ubuntu@13.203.148.195:/tmp/
ssh -i C:\keys\Agrocast.pem ubuntu@13.203.148.195 "sudo install -D -o agrocast-central -m 644 /tmp/AgrocastRemote.apk /var/lib/agrocast-central/downloads/AgrocastRemote.apk"
```

**Back up `D:\Projects\Agrocast\keys`.** It holds the app's signing key: Android only installs
an update of the app if it is signed with the same key. Gimbal code updates don't need a new
app: the app downloads them from central by itself.

### Things to check on the first real run

These could only be checked on real hardware:

- mediamtx accepts the generated `mediamtx.yml` (written for v1.9.3):
  `journalctl -u mediamtx` from **Logs**.
- OBS accepts the generated profile and starts streaming by itself.
- The video plays in the portal (WebRTC to the server's IP on UDP 8189).
- On an AI server, the worker sees the GPU (`agrocast-worker@drone` log).
- The remote moves the gimbal and the readout updates.
