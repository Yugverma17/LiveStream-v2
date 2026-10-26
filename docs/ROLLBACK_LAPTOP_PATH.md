# Going back to the working laptop setup

Before building the MK15 direct stream (no laptop, see `docs/MK15_DIRECT_STREAM_TEST.md`), the
version that works today with the laptop (OBS launcher, HDMI, capture card) was saved on
**2026-10-26**. If anything in the new setup fails, this page gets you back to it.

## What was saved

| What | Where | Check |
|---|---|---|
| Code (central, edge, launcher, MK15 agent, app) | git tag **`laptop-stable-2026-10-26`** = commit `5a16667`, pushed to the private GitHub repo | identical to the code running on livestreamxk.com that day (compared file by file) |
| Website server state: database, published edge and MK15 versions, the generic `AgrocastLauncher.exe` and `AgrocastRemote.apk` that clients download, the code as deployed | on the website server: `/var/backups/agrocast/agrocast-central-laptop-stable-2026-10-26.tar.gz` (root only) | sha256 `257fcd64abcea585b2e351d6967c02a0a3d38e3e9882ac9f2cc21f7c618c0e05` |
| Same backup, second copy | the owner's laptop: `C:\Agrocast\LiveStream\backups\` (outside the repository) | same sha256 |
| MK15 agent version in use | control room -> MK15 versions: **`4c6c89e4a49d`** | |
| Edge version in use | control room -> edge versions: **`d034338f5ed2`** (server of client `bard`; client `ad` was still on `0e6f9caf19bf`) | |
| Edge server images | `ami-0e26453e2644eb8f0` (live), `ami-08267f01a7917c401` (ai), launch templates `agrocast-edge-live` / `agrocast-edge-ai` | do not delete or replace these while the new setup is being tried |

The backup holds the client database (password hashes, device tokens as hashes, client
passwords as admins see them) and the cookie signing key: keep it as private as `Agrocast.pem`.
**Never copy it into the repository.**

## Rule while the new setup is being built

- New code goes on its own branch and is deployed only after the tests pass; `main` and the
  tag stay what works.
- The laptop path is never removed: the launcher keeps working, and each camera can be switched
  back to "video from: laptop" (once that setting exists; see the design note).
- Don't run the laptop and the MK15 sender for the same camera at the same time.

## How to go back: smallest step first

### 1. Just this flight: use the laptop again (no deploy)

Stop the video sender on the MK15 (or close Termux during the hand test), then start
AgrocastLauncher.exe on the laptop as before. Once the "video from" setting exists: set the
camera to **laptop** in the control room first.

### 2. A new MK15 agent version misbehaves

Control room -> MK15 versions -> **`4c6c89e4a49d`** -> "Make current (roll back)". Every MK15 picks
it up by itself (checksum checked, previous copy kept).

### 3. A new edge version misbehaves

Control room -> edge versions -> **`d034338f5ed2`** -> "Make current (roll back)", then **Deploy**
on each affected server.

### 4. The website (central) misbehaves after a deploy

Deploy the tag instead of `main`, from the repository folder (same commands as in CLAUDE.md,
only the first line differs):

```
git fetch --tags
git archive -o ../agrocast.tar.gz laptop-stable-2026-10-26
scp -i ../Agrocast.pem ../agrocast.tar.gz ubuntu@13.203.148.195:/tmp/
ssh -i ../Agrocast.pem ubuntu@13.203.148.195 "rm -rf /tmp/agrocast && mkdir -p /tmp/agrocast && tar -xzf /tmp/agrocast.tar.gz -C /tmp/agrocast && sudo bash /tmp/agrocast/central/deploy/install_central.sh"
```

Then check `systemctl is-active agrocast-central` and that https://livestreamxk.com/admin/ opens.
The install keeps the database, so clients, servers and paired devices stay as they are.

### 5. The MK15 app (APK) misbehaves

The working APK is in the backup (`state/downloads/AgrocastRemote.apk`). Android won't install
an older version over a newer one: uninstall Agrocast Remote on the MK15, install the old APK,
and pair again with a new code from the portal. Same signing key either way (kept outside the
repo, see `rc/android/build-app.ps1`).

If the website should offer the old APK or launcher for download again:

```
tar -xzf agrocast-central-laptop-stable-2026-10-26.tar.gz agrocast-central-laptop-stable-2026-10-26/state/downloads
scp -i ../Agrocast.pem agrocast-central-laptop-stable-2026-10-26/state/downloads/* ubuntu@13.203.148.195:/tmp/
ssh -i ../Agrocast.pem ubuntu@13.203.148.195 "sudo install -o agrocast-central -g root -m 644 /tmp/AgrocastLauncher.exe /tmp/AgrocastRemote.apk /var/lib/agrocast-central/downloads/"
```

### 6. Last resort: the website's data itself is damaged

Only if steps 1-5 don't help. This puts the database back to 2026-10-26: anything added later
(new clients, cameras, paired devices, audit lines) is lost, so first save the current state.

```
ssh -i ../Agrocast.pem ubuntu@13.203.148.195
sudo systemctl stop agrocast-central
sudo tar -C /var/lib -czf /var/backups/agrocast/before-restore-$(date +%F-%H%M).tar.gz agrocast-central
cd /tmp && sudo tar -xzf /var/backups/agrocast/agrocast-central-laptop-stable-2026-10-26.tar.gz
sudo rm -f /var/lib/agrocast-central/central.db-wal /var/lib/agrocast-central/central.db-shm
sudo cp -a agrocast-central-laptop-stable-2026-10-26/state/. /var/lib/agrocast-central/
sudo chown -R agrocast-central /var/lib/agrocast-central/central.db /var/lib/agrocast-central/releases /var/lib/agrocast-central/session.key
sudo systemctl start agrocast-central && systemctl is-active agrocast-central
```

Then do step 4 (code from the tag), and in the control room Deploy each edge server so it gets
the edge version the restored database names. Client secrets (API keys, publish passwords) are
in Parameter Store, not in the backup, so they are unaffected.
