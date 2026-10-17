import json
import os

import pytest

from launcher.agrocast_launcher import config, core, discovery, obs
from launcher.agrocast_launcher.discovery import Answer

CFG = config.LauncherConfig("https://central.test", "acme", "cam_drone", "agd_x")


# ------------------------------------------------------------------ config
def test_config_load_and_missing_fields(tmp_path):
    p = tmp_path / config.FILE_NAME
    p.write_text(json.dumps({"central_url": "https://c/", "client": "acme", "camera_id": "cam_drone",
                             "device_token": "agd_x"}))
    assert config.load(str(p)) == config.LauncherConfig("https://c", "acme", "cam_drone", "agd_x")
    assert config.find_config(str(tmp_path)) == str(p)
    p.write_text(json.dumps({"client": "acme"}))
    with pytest.raises(ValueError):
        config.load(str(p))


# ------------------------------------------------------------------ OBS files
def test_profile_first_time_then_only_address_changes(tmp_path):
    d = str(tmp_path)
    assert obs.write_profile(d, "rtmp://1.1.1.1:1935/", "drone?user=publisher&pass=aa") is True
    prof = tmp_path / "basic" / "profiles" / "Agrocast"
    svc = json.loads((prof / "service.json").read_text())
    assert svc == {"type": "rtmp_custom", "settings": {"server": "rtmp://1.1.1.1:1935/",
                   "key": "drone?user=publisher&pass=aa", "use_auth": False, "bwtest": False}}
    assert json.loads((prof / "streamEncoder.json").read_text())["keyint_sec"] == 1
    scene = json.loads((tmp_path / "basic" / "scenes" / "Agrocast.json").read_text())
    assert [s["id"] for s in scene["sources"]] == ["dshow_input", "scene"]
    # the client changes the bitrate in OBS; a new IP must not undo that
    (prof / "basic.ini").write_text((prof / "basic.ini").read_text() + "\n[Custom]\nMine=1\n")
    assert obs.write_profile(d, "rtmp://2.2.2.2:1935/", "drone?user=publisher&pass=aa") is False
    assert "Mine=1" in (prof / "basic.ini").read_text()
    assert json.loads((prof / "service.json").read_text())["settings"]["server"] == "rtmp://2.2.2.2:1935/"


def test_first_run_wizard_skipped_only_on_a_fresh_obs(tmp_path):
    fresh = tmp_path / "fresh"
    obs.write_profile(str(fresh), "rtmp://1.1.1.1:1935/", "k")
    assert "FirstRun=true" in (fresh / "global.ini").read_text()
    used = tmp_path / "used"
    used.mkdir()
    (used / "user.ini").write_text("[General]\nMine=1\n")
    obs.write_profile(str(used), "rtmp://1.1.1.1:1935/", "k")
    assert not (used / "global.ini").exists() and (used / "user.ini").read_text() == "[General]\nMine=1\n"


def test_find_obs_prefers_portable_copy(tmp_path):
    exe = tmp_path / "obs" / "bin" / "64bit" / "obs64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert obs.find_obs(str(tmp_path)) == (str(exe), True)
    assert obs.config_dir(str(exe), True) == os.path.join(str(tmp_path / "obs"), "config", "obs-studio")


def test_obs_arguments():
    a = obs.ObsProcess(r"C:\obs\bin\64bit\obs64.exe", portable=True).args()
    assert a[1:5] == ["--profile", "Agrocast", "--collection", "Agrocast"] and "--startstreaming" in a
    assert "--portable" in a
    assert "--portable" not in obs.ObsProcess("x", portable=False).args()


# ------------------------------------------------------------------ the launcher's decisions
class FakeObs:
    def __init__(self):
        self.running = False
        self.starts = self.stops = 0

    def start(self):
        self.running, self.starts = True, self.starts + 1

    def stop(self):
        self.running, self.stops = False, self.stops + 1

    def alive(self):
        return self.running


def make(*answers):
    seq = list(answers)
    fake = FakeObs()
    said, written = [], []
    ln = core.Launcher(CFG, lambda cfg: seq.pop(0) if len(seq) > 1 else seq[0], fake,
                       lambda server, key: written.append((server, key)) or len(written) == 1, said.append)
    return ln, fake, said, written


RUN1 = Answer("running", "ok", "rtmp://1.1.1.1:1935/", "drone?user=publisher&pass=aa")
RUN2 = Answer("running", "ok", "rtmp://2.2.2.2:1935/", "drone?user=publisher&pass=aa")
OFF = Answer("waiting", "The video server is stopped.")
DOWN = Answer("unreachable", "Can't reach Agrocast.")


def test_waits_while_server_off_then_starts_streaming():
    ln, fake, said, written = make(OFF, OFF, RUN1)
    assert ln.step() == core.WAIT_RETRY_S and fake.starts == 0
    ln.step()
    assert ln.step() == core.CHECK_EVERY_S
    assert fake.starts == 1 and written == [("rtmp://1.1.1.1:1935/", "drone?user=publisher&pass=aa")]
    assert any("Capture card" in s for s in said)                 # one-time tip on first setup


def test_same_address_leaves_obs_alone():
    ln, fake, _, _ = make(RUN1)
    for _ in range(5):
        ln.step()
    assert (fake.starts, fake.stops) == (1, 0)


def test_new_ip_restarts_obs_with_new_address():
    ln, fake, said, written = make(RUN1, RUN2)
    ln.step()
    ln.step()
    assert (fake.starts, fake.stops) == (2, 1) and written[-1][0] == "rtmp://2.2.2.2:1935/"
    assert any("moved" in s for s in said)


def test_central_down_while_streaming_keeps_streaming():
    ln, fake, said, _ = make(RUN1, DOWN, DOWN, RUN1)
    for _ in range(4):
        ln.step()
    assert (fake.starts, fake.stops) == (1, 0) and fake.running


def test_revoked_stops_streaming_and_ends():
    ln, fake, said, _ = make(RUN1, Answer("refused", "not authorised"))
    ln.step()
    ln.step()
    assert ln.done and not fake.running and said[-1] == "not authorised"


def test_closing_obs_ends_the_launcher():
    ln, fake, said, _ = make(RUN1)
    ln.step()
    fake.running = False
    ln.step()
    assert ln.done and "closed" in said[-1]


# ------------------------------------------------------------------ against a real central
def test_discovery_against_running_central(tmp_path, aws):
    from tests.central.conftest import Central, serve
    c = Central(tmp_path, *aws)
    ids = c.setup_client()
    base, server = serve(c.app)
    try:
        good = config.LauncherConfig(base, "acme", "cam_drone", ids["launcher_token"])
        a = discovery.ask(good)
        assert a.status == "running" and a.server.endswith(":1935/")
        assert a.stream_key == f"drone?user=publisher&pass={c.secrets.publish_password('acme')}"
        assert discovery.ask(config.LauncherConfig(base, "acme", "cam_drone", "agd_bad")).status == "refused"
        c.ec2.stop_instances(InstanceIds=[ids["instance_id"]])
        assert discovery.ask(good).status == "waiting"
    finally:
        server.should_exit = True
    assert discovery.ask(config.LauncherConfig("http://127.0.0.1:1", "a", "b", "c"), timeout=2).status == "unreachable"
