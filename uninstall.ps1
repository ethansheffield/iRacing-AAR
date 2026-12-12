# Removes the shortcuts and stops the watcher. Your folder, data and reports are left alone;
# delete the folder yourself if you want everything gone.
$App = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $App
$venvPy = Join-Path $App ".venv\Scripts\python.exe"
if (Test-Path $venvPy) { & $venvPy aar.py stop }
$desktop = [Environment]::GetFolderPath("Desktop")
$startup = [Environment]::GetFolderPath("Startup")
foreach ($p in (Join-Path $desktop "iRacing AAR.lnk"), (Join-Path $desktop "Stop iRacing AAR.lnk"),
               (Join-Path $desktop "iRacing AAR reports.lnk"), (Join-Path $startup "iRacing AAR.lnk")) {
    if (Test-Path $p) { Remove-Item $p; Write-Host "Removed $p" }
}
$aumid = "HKCU:\Software\Classes\AppUserModelId\IracingAAR.App"
if (Test-Path $aumid) { Remove-Item $aumid -Recurse }
Write-Host "Shortcuts removed and watcher stopped. You can now delete this folder: $App"
