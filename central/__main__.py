"""python -m central                         run the service (systemd unit: agrocast-central)
python -m central create-admin <username>  add or reset an admin (asks for the password)
python -m central demo                     try everything locally on simulated AWS
"""

import getpass
import logging
import sys

from . import security, settings
from .registry import Registry
from .security import MIN_ADMIN_PASSWORD


def create_admin(cfg, username):
    password = getpass.getpass(f"Password for {username}: ")
    if len(password) < MIN_ADMIN_PASSWORD:
        raise SystemExit(f"use at least {MIN_ADMIN_PASSWORD} characters")
    if getpass.getpass("Again: ") != password:
        raise SystemExit("passwords don't match")
    reg = Registry(cfg.db_path)
    reg.add_admin(username, security.hash_password(password))
    reg.log("console", "create_admin", username)
    print(f"Admin {username} saved.")


def main(argv):
    if len(argv) == 2 and argv[1] == "demo":
        from .demo import main as demo
        return demo()
    cfg = settings.load()
    if len(argv) == 3 and argv[1] == "create-admin":
        return create_admin(cfg, argv[2])
    if len(argv) != 1:
        raise SystemExit(__doc__)

    import uvicorn
    from .app import create_app
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning",
                proxy_headers=False)


if __name__ == "__main__":
    main(sys.argv)
