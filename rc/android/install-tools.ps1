# One-time: the tools needed to build the Agrocast Remote app, in D:\Projects\Agrocast\android-tools
#   powershell -ExecutionPolicy Bypass -File rc\android\install-tools.ps1 -AcceptAndroidSdkLicense
#
# Downloads (about 2 GB once installed), each checked against its published checksum:
#   Java 17 (Eclipse Temurin, adoptium.net) | Android SDK command-line tools (dl.google.com)
#   Gradle 8.7 (gradle.org) | then via the SDK manager: platform 34, build-tools 34, platform-tools
# -AcceptAndroidSdkLicense accepts Google's Android SDK license (required by the SDK manager).
param([switch]$AcceptAndroidSdkLicense)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root  = (Resolve-Path "$PSScriptRoot\..\..\..").Path
$tools = Join-Path $root "android-tools"
$dl    = Join-Path $tools "downloads"
New-Item -ItemType Directory -Force $dl | Out-Null

function Get-Checked($url, $file, $algo, $expected) {
    $path = Join-Path $dl $file
    if (-not (Test-Path $path) -or (Get-FileHash $path -Algorithm $algo).Hash -ne $expected.ToUpper()) {
        Write-Host "downloading $file"
        Invoke-WebRequest -Uri $url -OutFile $path -UseBasicParsing
    }
    $got = (Get-FileHash $path -Algorithm $algo).Hash
    if ($got -ne $expected.ToUpper()) { Remove-Item $path; throw "$file checksum mismatch ($got)" }
    Write-Host "ok  $file ($algo verified)"
    return $path
}

# --- Java 17
if (-not (Get-ChildItem (Join-Path $tools "jdk") -Directory -ErrorAction SilentlyContinue)) {
    $info = Invoke-RestMethod "https://api.adoptium.net/v3/assets/latest/17/hotspot?os=windows&architecture=x64&image_type=jdk&vendor=eclipse"
    $pkg = $info[0].binary.package
    $zip = Get-Checked $pkg.link $pkg.name "SHA256" $pkg.checksum
    Expand-Archive $zip (Join-Path $tools "jdk") -Force
}
$env:JAVA_HOME = (Get-ChildItem (Join-Path $tools "jdk") -Directory | Select-Object -First 1).FullName
Write-Host "java: $env:JAVA_HOME"

# --- Android SDK command-line tools
$sdk = Join-Path $tools "sdk"
$sdkmanager = Join-Path $sdk "cmdline-tools\latest\bin\sdkmanager.bat"
if (-not (Test-Path $sdkmanager)) {
    [xml]$repo = (Invoke-WebRequest "https://dl.google.com/android/repository/repository2-3.xml" -UseBasicParsing).Content
    $pkg = $repo.SelectNodes("//remotePackage[@path='cmdline-tools;latest']")[0]
    $arch = $pkg.archives.archive | Where-Object { $_.'host-os' -eq 'windows' } | Select-Object -First 1
    $name = $arch.complete.url
    $zip = Get-Checked "https://dl.google.com/android/repository/$name" $name "SHA1" $arch.complete.checksum.'#text'
    $tmp = Join-Path $sdk "cmdline-tools\tmp"
    Expand-Archive $zip $tmp -Force
    Move-Item (Join-Path $tmp "cmdline-tools") (Join-Path $sdk "cmdline-tools\latest")
    Remove-Item $tmp -Recurse
}

# --- Gradle
if (-not (Get-ChildItem (Join-Path $tools "gradle") -Directory -ErrorAction SilentlyContinue)) {
    $raw = (Invoke-WebRequest "https://services.gradle.org/distributions/gradle-8.7-bin.zip.sha256" -UseBasicParsing).Content
    if ($raw -is [byte[]]) { $raw = [System.Text.Encoding]::ASCII.GetString($raw) }   # served as binary
    $sha = $raw.Trim()
    $zip = Get-Checked "https://services.gradle.org/distributions/gradle-8.7-bin.zip" "gradle-8.7-bin.zip" "SHA256" $sha
    Expand-Archive $zip (Join-Path $tools "gradle") -Force
}

# --- SDK packages (needs the license)
if (-not $AcceptAndroidSdkLicense) { throw "Re-run with -AcceptAndroidSdkLicense to accept Google's Android SDK license and finish." }
$env:ANDROID_HOME = $sdk
$yes = ("y`n" * 20)
$yes | & $sdkmanager --sdk_root=$sdk --licenses | Out-Null
& $sdkmanager --sdk_root=$sdk "platforms;android-34" "build-tools;34.0.0" "platform-tools" | Select-String -Pattern "Warning|Error|done" | ForEach-Object { $_.Line }
Write-Host "Android build tools ready in $tools"
