"""The only Python the app itself owns; kept tiny so it rarely needs an app update.

It loads the newest gimbal agent version downloaded from livestreamxk.com (or the copy
built into the app), runs it, and after an update loads the new one. The Kotlin side
calls start/stop/pair/unpair/status.
"""

import json
import logging
import os
import sys
import threading

CENTRAL = "https://livestreamxk.com"
_stop = threading.Event()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")


def _service(state_dir):
    """gimbal_agent.service from the newest downloaded version, else the built-in one."""
    import gimbal_agent.service as builtin
    path = builtin.current_package(state_dir)
    if not path:
        return builtin
    for name in [m for m in sys.modules if m == "gimbal_agent" or m.startswith("gimbal_agent.")]:
        del sys.modules[name]
    sys.path.insert(0, path)
    try:
        import gimbal_agent.service as downloaded
        return downloaded
    except Exception:
        logging.exception("downloaded agent failed to load - using the built-in one")
        sys.path.remove(path)
        for name in [m for m in sys.modules if m == "gimbal_agent" or m.startswith("gimbal_agent.")]:
            del sys.modules[name]
        import gimbal_agent.service as builtin_again
        return builtin_again


def start(state_dir):
    """Blocks until stop(): run the agent, apply updates, run again."""
    _stop.clear()
    while not _stop.is_set():
        svc = _service(state_dir)
        result = svc.run(state_dir, should_stop=_stop.is_set)
        if result != "update":
            if not svc.is_paired(state_dir):
                _stop.wait(2)                 # wait for pairing, then try again
                continue
            break
        with open(svc.agent_json(state_dir), encoding="utf-8") as f:
            cfg = json.load(f)
        svc.install_update(state_dir, cfg.get("central_url", CENTRAL), cfg.get("client", ""))


def stop():
    _stop.set()


def pair(state_dir, code):
    import gimbal_agent.service as svc
    ok, message = svc.pair(state_dir, CENTRAL, code)
    return json.dumps({"ok": ok, "message": message})


def unpair(state_dir):
    import gimbal_agent.service as svc
    svc.unpair(state_dir)


def status(state_dir):
    import gimbal_agent.service as svc
    return json.dumps(svc.read_status(state_dir) if svc.is_paired(state_dir)
                      else {"state": "unpaired", "message": "Type the code from the Agrocast portal."})
