# Working on Agrocast LiveStream from another laptop

The code is in the private GitHub repo **Yugverma17/LiveStream-v2**. The secrets are NOT in it:
copy those by hand (USB stick or your password manager, not email or chat).

## 1. Install (once)

- **Git**: https://git-scm.com (sign in to GitHub the first time you clone: a browser window opens)
- **Python 3.12**: https://www.python.org (tick "Add to PATH")
- **AWS CLI v2**: https://aws.amazon.com/cli
- **Claude desktop app** (Code tab), signed in with the same Claude account
- Only if you build the MK15 app: run `rc/android/install-tools.ps1` (downloads the Android tools)

## 2. Get the code

Make a folder `Agrocast` anywhere (e.g. `D:\Projects\Agrocast`), then inside it:
```
git clone https://github.com/Yugverma17/LiveStream-v2.git livestream
```

## 3. Copy the secrets from the old laptop (D:\Projects\Agrocast)

Put them in the `Agrocast` folder **next to** `livestream` (never inside it):

| File / folder | What it is | Needed for |
|---|---|---|
| `Agrocast.pem` | SSH key of the website server | deploying the website |
| `keys\` | signing key of the Agrocast Remote app (**back it up: if lost, the app can't be updated**) | building the MK15 app |
| `harsh-admin_accessKeys.csv` | AWS admin access key | AWS CLI (step 4) |

Do not copy `agrocast-central-user_accessKeys.csv` unless you rebuild the website server: that
key already lives on the server.

## 4. Connect the AWS CLI

```
aws configure
```
Access key ID and secret: from `harsh-admin_accessKeys.csv`. Region: `ap-south-1`. Output: `json`.
Check: `aws sts get-caller-identity` shows account 836548370100.

## 5. Python and tests

In the `livestream` folder:
```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -p no:warnings -q
```

## 6. Claude

Open the `livestream` folder in the Claude desktop app (Code tab). Claude reads `CLAUDE.md`
first: what the project is, how to test and deploy, the rules. Conversations from the old laptop
don't move over, so start by telling Claude what you want to do next.

## 7. Before switching laptops each time

On the laptop you are leaving: commit and push (`git push`). On the one you are starting on:
`git pull`. Only one laptop should deploy at a time.
