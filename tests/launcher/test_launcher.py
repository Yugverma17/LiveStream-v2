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


MK15 = Answer("standby", "This drone's video now comes from its MK15 remote.")


def test_video_moved_to_the_mk15_stops_obs_and_waits_then_comes_back():
    ln, fake, said, written = make(RUN1, MK15, MK15, RUN1)
    ln.step()
    assert ln.step() == core.CHECK_EVERY_S
    assert not fake.running and fake.stops == 1 and not ln.done and "MK15" in said[-1]
    ln.step()                                                       # still the MK15: nothing to start
    assert fake.starts == 1
    ln.step()                                                       # switched back to the laptop
    assert fake.running and fake.starts == 2 and written[-1][0] == "rtmp://1.1.1.1:1935/"


# ------------------------------------------------------------------ against a real central
def test_discovery_against_running_central(tmp_path, aws):
    from tests.central.conftest import Central, serve
    c = Central(tmp_path, *aws)
    ids = c.setup_client()
    c.post("/admin/api/clients/acme/cameras/cam_drone/video-source", {"source": "laptop"})   # the laptop fallback
    base, server = serve(c.app)
    try:
        good = config.LauncherConfig(base, "acme", "cam_drone", ids["launcher_token"])
        a = discovery.ask(good)
        assert a.status == "running" and a.server.endswith(":1935/")
        assert a.stream_key == f"drone?user=publisher&pass={c.secrets.publish_password('acme')}"
        assert discovery.ask(config.LauncherConfig(base, "acme", "cam_drone", "agd_bad")).status == "refused"
        c.registry.set_video_source("acme", "cam_drone", "remote")
        assert discovery.ask(good).status == "standby"
        c.registry.set_video_source("acme", "cam_drone", "laptop")
        c.ec2.stop_instances(InstanceIds=[ids["instance_id"]])
        assert discovery.ask(good).status == "waiting"
    finally:
        server.should_exit = True
    assert discovery.ask(config.LauncherConfig("http://127.0.0.1:1", "a", "b", "c"), timeout=2).status == "unreachable"


# ------------------------------------------------------------------ one-file setup
from launcher.agrocast_launcher import setup as pc_setup


def test_settings_built_into_the_exe_win_over_a_json(tmp_path):
    exe = tmp_path / "Agrocast-Setup.exe"
    exe.write_bytes(b"MZ" + b"\0" * 5000 + b'AGROCAST-CONFIG:{"central_url": "https://c/", "client": "acme", '
                    b'"camera_id": "cam_drone2", "device_token": "agd_x", "camera_name": "Drone 2"}')
    (tmp_path / config.FILE_NAME).write_text(json.dumps({"central_url": "https://c", "client": "zzz",
                                                         "camera_id": "cam_drone", "device_token": "agd_y"}))
    cfg, source = config.find(str(tmp_path), exe_path=str(exe))
    assert source == "embedded" and cfg.camera_id == "cam_drone2" and cfg.title == "acme - Drone 2"
    cfg, source = config.find(str(tmp_path), exe_path=str(tmp_path / "missing.exe"))
    assert cfg.client == "zzz"                                    # falls back to the json file


def test_capture_card_choice():
    assert pc_setup.pick_capture([]) is None
    assert pc_setup.pick_capture(["Integrated Camera", "USB Video"]) == "USB Video"
    assert pc_setup.pick_capture(["HD Webcam", "Cam Link 4K"]) == "Cam Link 4K"
    assert pc_setup.pick_capture(["Integrated Webcam"]) == "Integrated Webcam"     # the only one


def test_scene_uses_the_found_capture_card(tmp_path):
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k", capture_name="USB Video")
    scene = json.loads((tmp_path / "basic" / "scenes" / "Agrocast.json").read_text())
    assert scene["sources"][0]["settings"] == {"video_device_id": "USB Video:"}


def test_obs_is_installed_when_missing(tmp_path, monkeypatch):
    said, ran = [], []
    found = iter([(None, False), ("C:/obs/obs64.exe", False)])
    monkeypatch.setattr(pc_setup.obs, "find_obs", lambda d: next(found))
    exe, _ = pc_setup.ensure_obs(said.append, str(tmp_path), download=lambda say: "C:/tmp/obs-setup.exe",
                                 run_installer=ran.append)
    assert exe == "C:/obs/obs64.exe" and ran == ["C:/tmp/obs-setup.exe"]
    assert any("click Yes" in s for s in said)


def test_obs_download_refuses_a_wrong_file(tmp_path):
    import io

    class Fake(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False
    with pytest.raises(RuntimeError, match="checksum"):
        pc_setup.download_obs(lambda s: None, opener=lambda req, timeout: Fake(b"not obs"), dest_dir=str(tmp_path))
    assert os.listdir(tmp_path) == []                              # the bad file is deleted


def test_this_pcs_devices_pick_the_capture_card():
    # the two video devices Windows reported on the first real test PC
    assert pc_setup.pick_capture(["USB3 Video", "USB2.0 HD UVC WebCam"]) == "USB3 Video"
    assert pc_setup.pick_capture(["USB2.0 HD UVC WebCam", "USB3 Video"]) == "USB3 Video"


def test_existing_scene_on_a_webcam_moves_to_the_capture_card(tmp_path):
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k")                  # scene made with no device
    scene_file = tmp_path / "basic" / "scenes" / "Agrocast.json"
    scene = json.loads(scene_file.read_text())
    scene["sources"][0]["settings"] = {"video_device_id": "USB2.0 HD UVC WebCam:usb#vid_0c45"}
    scene_file.write_text(json.dumps(scene))                                      # OBS chose the webcam
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k", capture_name="USB3 Video")
    assert json.loads(scene_file.read_text())["sources"][0]["settings"]["video_device_id"] == "USB3 Video:"
    # a non-webcam device someone picked on purpose is left alone
    scene = json.loads(scene_file.read_text())
    scene["sources"][0]["settings"] = {"video_device_id": "Cam Link 4K:usb#x"}
    scene_file.write_text(json.dumps(scene))
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k", capture_name="USB3 Video")
    assert json.loads(scene_file.read_text())["sources"][0]["settings"]["video_device_id"].startswith("Cam Link 4K:")


def test_older_profile_gets_the_lighter_720p_settings_once(tmp_path):
    prof = tmp_path / "basic" / "profiles" / "Agrocast"
    prof.mkdir(parents=True)
    (prof / "basic.ini").write_text("[Video]\nOutputCX=1920\nOutputCY=1080\n")      # made by an older launcher
    (prof / "streamEncoder.json").write_text('{"bitrate": 4000, "preset": "veryfast"}')
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k")
    assert "OutputCX=1280" in (prof / "basic.ini").read_text()
    enc = json.loads((prof / "streamEncoder.json").read_text())
    assert (enc["preset"], enc["bitrate"], enc["x264opts"]) == ("superfast", 2500, "bframes=0")
    (prof / "basic.ini").write_text((prof / "basic.ini").read_text() + "\n[Custom]\nMine=1\n")
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k")
    assert "Mine=1" in (prof / "basic.ini").read_text()                          # only once per change


def test_registry_key_becomes_the_directshow_path():
    key = "##?#USB#VID_345F&PID_2130&MI_00#6&3a002315&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}"
    expected = r"\\?\usb#vid_345f&pid_2130&mi_00#6&3a002315&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
    assert pc_setup.interface_path(key) == expected
    # OBS escapes '#' as '#22' (checked against an id OBS saved itself on the test PC)
    assert pc_setup.device_id("USB3 Video", {"USB3 Video": expected}) == "USB3 Video:" + expected.replace("#", "#22")
    assert pc_setup.device_id("Other", {}) == "Other:" and pc_setup.device_id(None, {}) is None


def test_name_only_device_from_the_first_version_gets_its_path(tmp_path):
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k", capture_name="USB3 Video")   # "USB3 Video:"
    full = pc_setup.device_id("USB3 Video", {"USB3 Video": pc_setup.interface_path("##?#USB#VID_345F&PID_2130&MI_00#6&x&0&0000#{g}")})
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k", capture_id=full)
    scene = json.loads((tmp_path / "basic" / "scenes" / "Agrocast.json").read_text())
    assert scene["sources"][0]["settings"]["video_device_id"] == full


def test_unescaped_path_from_the_previous_version_is_corrected(tmp_path):
    raw = pc_setup.interface_path("##?#USB#VID_345F&PID_2130&MI_00#6&x&0&0000#{g}")
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k", capture_id="USB3 Video:" + raw)   # unescaped
    good = pc_setup.device_id("USB3 Video", {"USB3 Video": raw})
    obs.write_profile(str(tmp_path), "rtmp://1.1.1.1:1935/", "k", capture_id=good)
    scene = json.loads((tmp_path / "basic" / "scenes" / "Agrocast.json").read_text())
    assert scene["sources"][0]["settings"]["video_device_id"] == good and "#22" in good
