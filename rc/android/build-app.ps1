# Builds AgrocastRemote.apk (the MK15 app). Run from the repository root:
#   powershell -ExecutionPolicy Bypass -File rc\android\build-app.ps1
#
# Needs the Android build tools in D:\Projects\Agrocast\android-tools (Java 17, Android SDK,
# Gradle) - see docs/SETUP.md. The app's signing key is made on the first build and kept in
# D:\Projects\Agrocast\keys (NOT in the repository). Back that folder up: Android only
# installs an update of the app if it is signed with the same key.
$ErrorActionPreference = "Stop"
$root   = (Resolve-Path "$PSScriptRoot\..\..\..").Path          # D:\Projects\Agrocast
$tools  = Join-Path $root "android-tools"
$keys   = Join-Path $root "keys"
$env:JAVA_HOME = (Get-ChildItem (Join-Path $tools "jdk") -Directory | Select-Object -First 1).FullName
$env:ANDROID_HOME = Join-Path $tools "sdk"
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
$env:AGROCAST_BUILD_PYTHON = (& py -3.10 -c "import sys; print(sys.executable)")
$gradle = (Get-ChildItem (Join-Path $tools "gradle") -Directory | Select-Object -First 1).FullName + "\bin\gradle.bat"

# --- signing key, once
$props = Join-Path $keys "agrocast-remote.properties"
if (-not (Test-Path $props)) {
    New-Item -ItemType Directory -Force $keys | Out-Null
    $pw = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 32 | ForEach-Object { [char]$_ })
    $store = Join-Path $keys "agrocast-remote.jks"
    & "$env:JAVA_HOME\bin\keytool.exe" -genkeypair -keystore $store -alias agrocast-remote -keyalg RSA -keysize 3072 `
        -validity 36500 -storepass $pw -keypass $pw -dname "CN=Agrocast Remote, O=Agrocast Analytics" | Out-Null
    @("storeFile=$($store -replace '\\','/')", "storePassword=$pw", "keyAlias=agrocast-remote", "keyPassword=$pw") |
        Set-Content -Encoding ascii $props
    Write-Host "Made the app signing key in $keys - back this folder up."
}
$env:AGROCAST_SIGNING = $props

# --- build
Push-Location "$PSScriptRoot"
try { & $gradle --no-daemon -q assembleRelease; if ($LASTEXITCODE) { throw "gradle failed" } } finally { Pop-Location }
New-Item -ItemType Directory -Force "$PSScriptRoot\dist" | Out-Null
Copy-Item "$PSScriptRoot\app\build\outputs\apk\release\app-release.apk" "$PSScriptRoot\dist\AgrocastRemote.apk" -Force
Write-Host "Built rc\android\dist\AgrocastRemote.apk - upload it to central (docs/SETUP.md)."
