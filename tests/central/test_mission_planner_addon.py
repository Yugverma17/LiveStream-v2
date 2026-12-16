"""The one-click installer for the Mission Planner add-on: downloaded from the control room,
double-clicked once on the laptop flying with Mission Planner."""

import os
import subprocess
import sys

import pytest

from central.mission_planner_addon import ADDON, build_installer


def addon_text():
    with open(ADDON, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def test_the_installer_carries_the_current_add_on_and_is_a_windows_batch_file():
    name, data = build_installer()
    assert name == "AgrocastMissionPlannerAddon.cmd"
    text = data.decode("utf-8")
    assert text.startswith("@echo off\r\n") and "\n" not in text.replace("\r\n", "")      # CRLF only
    assert text.replace("\r\n", "\n").endswith(addon_text())
    head = data[:data.index(b"##AGROCAST-CS##")]
    assert all(b < 128 for b in head)                     # cmd.exe reads the batch part as plain ASCII


def test_only_admins_can_download_it(central):
    central.http.cookies.clear()
    assert central.http.get("/admin/api/mission-planner-addon.cmd").status_code == 401
    central.login()
    r = central.http.get("/admin/api/mission-planner-addon.cmd")
    assert r.status_code == 200 and r.content == build_installer()[1]
    assert 'filename="AgrocastMissionPlannerAddon.cmd"' in r.headers["content-disposition"]


@pytest.mark.skipif(sys.platform != "win32", reason="runs the .cmd with cmd.exe")
def test_double_clicked_it_puts_the_add_on_into_mission_planners_plugins_folder(tmp_path):
    installer = tmp_path / "AgrocastMissionPlannerAddon.cmd"
    installer.write_bytes(build_installer()[1])
    mp = tmp_path / "Mission Planner's folder"             # spaces and a quote in the path
    mp.mkdir()
    (mp / "MissionPlanner.exe").write_bytes(b"x")
    env = dict(os.environ, AGRO_MP_DIR=str(mp), AGRO_NOPAUSE="1")
    run = subprocess.run(["cmd", "/c", str(installer)], env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (mp / "plugins" / "AgrocastDroneShare.cs").read_text(encoding="utf-8").replace("\r\n", "\n") == addon_text()
    assert "Add-on installed" in run.stdout
    # run again: replaced, still fine
    assert subprocess.run(["cmd", "/c", str(installer)], env=env, capture_output=True, timeout=120).returncode == 0
    # no Mission Planner there: says so, changes nothing
    env["AGRO_MP_DIR"] = str(tmp_path / "nowhere")
    run = subprocess.run(["cmd", "/c", str(installer)], env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 2 and "was not found" in run.stdout
