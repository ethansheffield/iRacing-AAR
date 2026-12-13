# iracing-aar installer for Windows. Run install.bat (it calls this with the right permissions).
# Safe to run again: it updates dependencies and keeps your data, token and reports.

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$App = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $App

function Say($msg, $color = "Gray") { Write-Host $msg -ForegroundColor $color }
function Step($n, $msg) { Write-Host ""; Write-Host "[$n/6] $msg" -ForegroundColor Cyan }

Say ""
Say "  iRacing After Action Report - installer" "Red"
Say "  Installing into: $App"

# ---------------------------------------------------------------- 1. Python
Step 1 "Checking for Python 3.12 or newer"

function Test-Py($exe, $pre) {
    try {
        $out = & $exe @pre -c "import sys; print(sys.version_info >= (3, 12))" 2>$null
        return ("$out".Trim() -eq "True")
    } catch { return $false }
}

# Returns @{ Exe = "..."; Pre = @(...) } or $null
function Find-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        if (Test-Py "py" @("-3")) { return @{ Exe = "py"; Pre = @("-3") } }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        if (Test-Py "python" @()) { return @{ Exe = "python"; Pre = @() } }
    }
    foreach ($v in "314", "313", "312") {
        $p = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        if ((Test-Path $p) -and (Test-Py $p @())) { return @{ Exe = $p; Pre = @() } }
    }
    return $null
}

$py = Find-Python
if (-not $py) {
    Say "  Python 3.12+ not found." "Yellow"
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $ans = Read-Host "  Install Python 3.12 for your user now with winget? (Y/n)"
        if ($ans -eq "" -or $ans -match "^[Yy]") {
            winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
            $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
            $py = Find-Python
        }
    }
    if (-not $py) {
        Say "  Please install Python 3.12 from python.org (tick 'Add python.exe to PATH'), then run install.bat again." "Red"
        Start-Process "https://www.python.org/downloads/windows/"
        Read-Host "Press Enter to close"
        exit 1
    }
}
$pyExe = $py.Exe
$pyArgs = $py.Pre
Say ("  Found: " + (& $pyExe @pyArgs --version)) "Green"

# ---------------------------------------------------------------- 2. Virtual environment and packages
Step 2 "Installing packages (first run takes a minute or two)"
$venvPy = Join-Path $App ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { & $pyExe @pyArgs -m venv .venv }
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install -r requirements.txt --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { Say "  Package install failed. See the messages above." "Red"; Read-Host "Press Enter to close"; exit 1 }
Say "  Packages ready." "Green"

# ---------------------------------------------------------------- 3. Settings (Documents\iRacing AAR\config.py, never touched by updates)
Step 3 "Settings"
$DataDir = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "iRacing AAR"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$cfgPath = Join-Path $DataDir "config.py"
$utf8 = New-Object System.Text.UTF8Encoding($false)
if (-not (Test-Path $cfgPath)) {
    $seed = Join-Path $App "config.py"
    if (-not (Test-Path $seed)) { $seed = Join-Path $App "config.example.py" }
    Copy-Item $seed $cfgPath
}
$cfg = [IO.File]::ReadAllText($cfgPath, $utf8)
Say "  Settings file: $cfgPath"

# One-time move: older versions kept the token at the top of aar.py.
$oldMain = [IO.File]::ReadAllText((Join-Path $App "aar.py"), $utf8)
$oldTok = [regex]::Match($oldMain, '(?m)^G61_TOKEN = "(.+)"')
if ($oldTok.Success -and -not ([regex]::Match($cfg, '(?m)^G61_TOKEN = "(.+)"')).Success) {
    $cfg = [regex]::Replace($cfg, '(?m)^G61_TOKEN = ".*"', ('G61_TOKEN = "' + $oldTok.Groups[1].Value + '"'))
    Say "  Moved your saved token into config.py." "Green"
}

function Get-Const($name) {
    $m = [regex]::Match($cfg, "(?m)^$name = `"(.*)`"")
    if ($m.Success) { return $m.Groups[1].Value } else { return "" }
}
function Set-Const($name, $value) {
    $safe = $value.Replace('\', '\\').Replace('"', '\"')
    $line = "$name = `"$safe`""
    $eval = [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $line }.GetNewClosure()
    $script:cfg = [regex]::Replace($script:cfg, "(?m)^$name = `".*`"", $eval)
}

$driver = Get-Const "MY_DRIVER_NAME"
do {
    if ($driver) { $newDriver = Read-Host "  Your name exactly as Garage 61 shows it [$driver]" }
    else { $newDriver = Read-Host "  Your name exactly as Garage 61 shows it" }
    $newDriver = $newDriver.Trim()
    if ($newDriver) { $driver = $newDriver; Set-Const "MY_DRIVER_NAME" $driver }
    elseif (-not $driver) { Say "  A name is needed so the app can tell your Garage 61 laps from others." "Yellow" }
} while (-not $driver)

$token = Get-Const "G61_TOKEN"
$keep = $false
if ($token) {
    $ans = Read-Host "  A Garage 61 token is already saved. Keep it? (Y/n)"
    $keep = ($ans -eq "" -or $ans -match "^[Yy]")
}
if (-not $keep) {
    Say "  Get it from garage61.net/developer/applications: click your app, then show personal access token."
    Say "  The token is optional now: your own laps come from iRacing's telemetry files. Press Enter to skip."
    $sec = Read-Host "  Paste your Garage 61 personal access token (input hidden)" -AsSecureString
    $token = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)).Trim()
    if ($token) { Set-Const "G61_TOKEN" $token }
}
[IO.File]::WriteAllText($cfgPath, $cfg, $utf8)

if ($token) {
    try {
        $me = Invoke-RestMethod -Uri "https://garage61.net/api/v1/me" -Headers @{ Authorization = "Bearer $token" }
        Say ("  Token works: " + $me.firstName + " " + $me.lastName + " (" + $me.subscriptionPlan + ")") "Green"
        Say ("  Permissions: " + ($me.apiPermissions -join ", "))
    } catch {
        Say "  Garage 61 did not accept the token: $($_.Exception.Message)" "Yellow"
        Say "  You can fix it later: edit G61_TOKEN in $cfgPath, or run install.bat again." "Yellow"
    }
} else {
    Say "  No token saved. That is fine: your laps come from iRacing's telemetry files." "Yellow"
}

# ---------------------------------------------------------------- 4. Folders
Step 4 "Creating folders"
foreach ($d in "inbox", "processed", "tracks", "reports", "cars") { New-Item -ItemType Directory -Force -Path (Join-Path $DataDir $d) | Out-Null }
Say "  Done." "Green"

# ---------------------------------------------------------------- 5. Shortcuts
Step 5 "Shortcuts"
$venvPyw = Join-Path $App ".venv\Scripts\pythonw.exe"
$shell = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath("Desktop")

$icon = Join-Path $App "aar_lib\assets\icon\aar.ico"

function New-Shortcut($path, $target, $arguments, $desc, $icon = $null) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $target
    $s.Arguments = $arguments
    $s.WorkingDirectory = $App
    $s.Description = $desc
    if ($icon) { $s.IconLocation = "$icon,0" }
    $s.Save()
}

New-Shortcut (Join-Path $desktop "iRacing AAR.lnk") $venvPyw "aar.py ui" "Open iRacing AAR (closing the window stops it)" $icon
New-Shortcut (Join-Path $desktop "iRacing AAR reports.lnk") (Join-Path $DataDir "reports") "" "Your reports"
$oldStop = Join-Path $desktop "Stop iRacing AAR.lnk"
if (Test-Path $oldStop) { Remove-Item $oldStop }
Say "  Desktop: 'iRacing AAR' (opens the status window) and 'iRacing AAR reports'." "Green"

$startup = Join-Path ([Environment]::GetFolderPath("Startup")) "iRacing AAR.lnk"
$ans = Read-Host "  Start automatically when you log in to Windows? (y/N)"
if ($ans -match "^[Yy]") {
    New-Shortcut $startup $venvPyw "aar.py ui" "Open iRacing AAR (closing the window stops it)" $icon
    Say "  Will start at login." "Green"
} elseif (Test-Path $startup) {
    Remove-Item $startup
    Say "  Removed from login startup."
}

# Notifications show "iRacing AAR" with the icon instead of "Windows PowerShell". Safe to re-run.
$aumid = "HKCU:\Software\Classes\AppUserModelId\IracingAAR.App"
New-Item -Path $aumid -Force | Out-Null
New-ItemProperty -Path $aumid -Name "DisplayName" -Value "iRacing AAR" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $aumid -Name "IconUri" -Value (Join-Path $App "aar_lib\assets\icon\aar-256.png") -PropertyType String -Force | Out-Null
New-ItemProperty -Path $aumid -Name "IconBackgroundColor" -Value "FF1F2A36" -PropertyType String -Force | Out-Null

# ---------------------------------------------------------------- 6. History
Step 6 "History"
Say "  Your iRacing telemetry history is read inside the app, in the background, a few files at a time."
Say "  Progress shows under History import. No Garage 61 requests are used for it."

Say ""
Say "  Health check:" "Cyan"
& $venvPy aar.py doctor --offline
Say ""
Say "  All set." "Green"
Say "  Double-click 'iRacing AAR' on the desktop. Keep the window open while you drive; closing it stops the app."
Say "  Your data, settings and reports live in $DataDir"
Say ""
$ans = Read-Host "  Open it now? (Y/n)"
if ($ans -eq "" -or $ans -match "^[Yy]") { Start-Process $venvPyw -ArgumentList "aar.py ui" -WorkingDirectory $App }
