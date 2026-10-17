"""Central's configuration, from the environment. No secrets here: AWS access comes from
the machine's IAM role, edge API keys live in Parameter Store, admin passwords are
hashed in the database and the session signing key is generated on first start."""

import os
from dataclasses import dataclass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass(frozen=True)
class CentralSettings:
    state_dir: str                  # database, agent releases, session key
    public_url: str                 # what remotes and launchers are told to call
    region: str
    agent_source: str               # rc/gimbal_agent, packaged when the admin publishes
    termux_dir: str                 # rc/termux (install.sh, start-agent.sh)
    cookie_secure: bool = True      # False only for local testing over plain http
    host: str = "127.0.0.1"         # behind the website's reverse proxy
    port: int = 8000

    @property
    def db_path(self):
        return os.path.join(self.state_dir, "central.db")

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
        cookie_secure=env.get("AGROCAST_COOKIE_SECURE", "1") != "0",
        port=int(env.get("AGROCAST_CENTRAL_PORT", "8000")),
    )
