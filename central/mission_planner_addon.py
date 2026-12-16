"""A one-click installer for the Agrocast add-on for Mission Planner.

The add-on (rc/mission_planner/AgrocastDroneShare.cs) passes the drone's data to the MK15 while
the MK15's Datalink is on Bluetooth to Mission Planner. Installing it by hand meant finding
Mission Planner's plugins folder, copying a file there with administrator rights and allowing
it through the firewall. This builds one file, AgrocastMissionPlannerAddon.cmd, that does all
of it when double-clicked:

  * asks Windows for administrator rights (Mission Planner's folder is under Program Files);
  * finds Mission Planner (the usual folders, the installed-programs list, a running copy);
  * writes the add-on into its plugins folder (the .cs file carried inside this .cmd);
  * lets Mission Planner hear the MK15s asking for the drone's data (Windows firewall: inbound
    UDP 14556 for MissionPlanner.exe only, on every network type, as phone hotspots are often
    "public" networks);
  * says whether to restart Mission Planner.

Run again any time: it replaces the add-on and its firewall rule. Nothing else is changed, and
the add-on itself never sends anything to the drone.

For tests only: AGRO_MP_DIR names the Mission Planner folder (no administrator rights, no
firewall change) and AGRO_NOPAUSE skips the "press a key" at the end.
"""

import os

from .settings import REPO_ROOT

ADDON = os.path.join(REPO_ROOT, "rc", "mission_planner", "AgrocastDroneShare.cs")
FILENAME = "AgrocastMissionPlannerAddon.cmd"
PS_MARK, CS_MARK = "##AGROCAST-PS##", "##AGROCAST-CS##"

BATCH = r"""@echo off
rem Agrocast drone share: puts the Agrocast add-on into Mission Planner (once per laptop).
rem Double-click it. Windows asks for administrator permission: Mission Planner's folder needs it.
rem It lets the Agrocast portal's Measure use the drone's height and GPS while the MK15's
rem Datalink is on Bluetooth to Mission Planner. It never sends anything to the drone.
setlocal
set "AGRO_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t=[IO.File]::ReadAllText($env:AGRO_SELF); $a=$t.IndexOf('#'+'#AGROCAST-PS#'+'#'); $b=$t.IndexOf('#'+'#AGROCAST-CS#'+'#'); Invoke-Expression $t.Substring($a, $b-$a)"
set "AGRO_RC=%ERRORLEVEL%"
if not defined AGRO_NOPAUSE pause
exit /b %AGRO_RC%
"""

POWERSHELL = r"""
$ErrorActionPreference = 'Stop'
$self = $env:AGRO_SELF
$testDir = $env:AGRO_MP_DIR
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin -and -not $testDir) {
    Write-Host 'Asking Windows for permission to write into Mission Planner''s folder...'
    Start-Process -FilePath $self -Verb RunAs
    Write-Host 'Carry on in the new window.'
    exit 0
}

# the add-on, carried at the end of this file
$text = [IO.File]::ReadAllText($self)
$cs = $text.Substring($text.IndexOf('#' + '#AGROCAST-CS#' + '#') + 15).TrimStart("`r", "`n")

# where Mission Planner is
$dirs = @()
if ($testDir) { $dirs += $testDir } else {
    foreach ($p in @("${env:ProgramFiles(x86)}\Mission Planner", "$env:ProgramFiles\Mission Planner")) { $dirs += $p }
    $keys = @('HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
              'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*')
    Get-ItemProperty $keys -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -like 'Mission Planner*' -and $_.InstallLocation } |
        ForEach-Object { $dirs += $_.InstallLocation.TrimEnd('\') }
    Get-Process MissionPlanner -ErrorAction SilentlyContinue |
        ForEach-Object { try { $dirs += (Split-Path $_.Path) } catch {} }
}
$dirs = @($dirs | Where-Object { $_ -and (Test-Path (Join-Path $_ 'MissionPlanner.exe')) } | Select-Object -Unique)
if ($dirs.Count -eq 0) {
    Write-Host ''
    Write-Host 'Mission Planner was not found on this laptop. Install it (ardupilot.org), then run this again.'
    exit 2
}

$rule = 'Agrocast drone share (Mission Planner)'
if (-not $testDir) { Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule }
foreach ($d in $dirs) {
    $plugins = Join-Path $d 'plugins'
    New-Item -ItemType Directory -Force $plugins | Out-Null
    [IO.File]::WriteAllText((Join-Path $plugins 'AgrocastDroneShare.cs'), $cs, (New-Object Text.UTF8Encoding $false))
    Write-Host "Add-on installed in $plugins"
    if (-not $testDir) {
        New-NetFirewallRule -DisplayName $rule -Direction Inbound -Action Allow -Protocol UDP -LocalPort 14556 `
            -Program (Join-Path $d 'MissionPlanner.exe') -Profile Any | Out-Null
        Write-Host 'Firewall: Mission Planner may hear the MK15 (UDP 14556).'
    }
}
Write-Host ''
if (Get-Process MissionPlanner -ErrorAction SilentlyContinue) {
    Write-Host 'Done. Mission Planner is open: close it and open it again, so the add-on loads.'
} else {
    Write-Host 'Done. Next time Mission Planner opens, "Agrocast drone share" is in its plugin list (Ctrl+P).'
}
Write-Host 'Each flight: keep this laptop on the same Wi-Fi as the MK15. Nothing else to do.'
exit 0
"""


def build_installer(addon_path=ADDON):
    """(file name, bytes) of the installer, with the current add-on inside."""
    with open(addon_path, encoding="utf-8") as f:
        cs = f.read().replace("\r\n", "\n")
    text = BATCH + PS_MARK + "\n" + POWERSHELL.lstrip("\n") + CS_MARK + "\n" + cs
    return FILENAME, text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
