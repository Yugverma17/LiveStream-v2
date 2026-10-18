"""Central's configuration, from the environment. No secrets here: AWS access comes from
the machine's IAM role, edge API keys live in Parameter Store, admin passwords are
hashed in the database and the session signing key is generated on first start."""

import os
from dataclasses import dataclass, field

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass(frozen=True)
class CentralSettings:
    state_dir: str                  # database, releases, session key
    public_url: str                 # what remotes, launchers and edge servers are told to call
    region: str
    agent_source: str               # rc/gimbal_agent, packaged when the admin publishes
    termux_dir: str                 # rc/termux (install.sh, start-agent.sh)
    edge_source: str = os.path.join(REPO_ROOT, "edge")
    web_dir: str = os.path.join(REPO_ROOT, "central", "web")
    launch_templates: dict = field(default_factory=lambda: {"live": "agrocast-edge-live",
                                                            "ai": "agrocast-edge-ai"})
    cookie_secure: bool = True      # False only for local testing over plain http
    background: bool = True         # auto-stop timer; tests drive it by hand
    host: str = "127.0.0.1"         # behind the website's reverse proxy
    port: int = 8000

    @property
    def db_path(self):
        return os.path.join(self.state_dir, "central.db")

    @property
    def launcher_exe(self):
        # the generic AgrocastLauncher.exe (built on Windows with launcher/build.ps1, then
        # uploaded here); each download gets one device's settings appended
        return os.path.join(self.state_dir, "downloads", "AgrocastLauncher.exe")

    @property
    def remote_apk(self):
        # the Agrocast Remote Android app (built from rc/android), offered in the portal
        return os.path.join(self.state_dir, "downloads", "AgrocastRemote.apk")

    @property
    def releases_dir(self):
        return os.path.join(self.state_dir, "releases")


def load(env=None) -> CentralSettings:
    env = os.environ if env is None else env
    return CentralSettings(
        state_dir=env.get("AGROCAST_CENTRAL_STATE", "/var/lib/agrocast-central"),
        public_url=env.get("AGROCAST_PUBLIC_URL", "https://livestreamxk.com").rstrip("/"),
        region=env.get("AWS_REGION", "ap-south-1"),
        agent_source=env.get("AGROCAST_AGENT_SOURCE", os.path.join(REPO_ROOT, "rc", "gimbal_agent")),
        termux_dir=env.get("AGROCAST_TERMUX_DIR", os.path.join(REPO_ROOT, "rc", "termux")),
        launch_templates={"live": env.get("AGROCAST_LT_LIVE", "agrocast-edge-live"),
                          "ai": env.get("AGROCAST_LT_AI", "agrocast-edge-ai")},
        cookie_secure=env.get("AGROCAST_COOKIE_SECURE", "1") != "0",
        host=env.get("AGROCAST_CENTRAL_HOST", "127.0.0.1"),
        port=int(env.get("AGROCAST_CENTRAL_PORT", "8000")),
    )
