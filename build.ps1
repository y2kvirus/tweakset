$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# gamemode.spec builds one onedir folder with three exes sharing _internal\:
#   dist\Tweakset\Tweakset.exe         windowed GUI, asInvoker; elevates itself
#   dist\Tweakset\tweakset-cli.exe     console CLI, runs de-elevated
#   dist\Tweakset\TweaksetRestore.exe  console, requireAdministrator, no GUI libs:
#                                      reverts the journal without the app
# --onedir: no self-extraction to %TEMP% on every launch (faster start, fewer
# AV heuristics). The spec carries the old flags: --collect-data customtkinter,
# --collect-all pystray, --collect-submodules gamemode.modules, the icon and assets.

# Refuse to build while any of the exes runs (the new names or the old Game Mode
# ones). PyInstaller deletes part of _internal before failing on the locked
# files, which leaves a shortcut pointing at a broken install.
$running = Get-Process -Name "Tweakset", "tweakset-cli", "TweaksetRestore", "Game Mode", "gamemode-cli", "GameModeRestore" -ErrorAction SilentlyContinue
if ($running) {
    $names = ($running | ForEach-Object { "$($_.ProcessName).exe (PID $($_.Id))" }) -join ", "
    Write-Host "Not building: $names is running. Quit it (tray icon > Quit) and close any" -ForegroundColor Red
    Write-Host "tweakset-cli / TweaksetRestore window, then run build.ps1 again. dist\ was not touched." -ForegroundColor Red
    exit 1
}

# The notices list the exact packages installed for this build (they ship in the zip).
python tools\third_party_notices.py
if ($LASTEXITCODE -ne 0) { throw "Writing THIRD_PARTY_NOTICES.md failed ($LASTEXITCODE)" }

python -m PyInstaller --noconfirm gamemode.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed ($LASTEXITCODE)" }

# Remove the pre-Phase-0b onefile exe so nothing launches the stale build.
$legacy = Join-Path $PSScriptRoot "dist\Game Mode.exe"
if (Test-Path $legacy -PathType Leaf) { Remove-Item $legacy }

foreach ($exe in "Tweakset.exe", "tweakset-cli.exe", "TweaksetRestore.exe", "LICENSE", "THIRD_PARTY_NOTICES.md") {
    $name = if ($exe -like "*.exe") { $exe } else { "_internal\$exe" }
    $path = Join-Path $PSScriptRoot "dist\Tweakset\$name"
    if (-not (Test-Path $path -PathType Leaf)) { throw "Build output missing: $path" }
}
# The license and notices also sit next to the exes, where people look for them.
Copy-Item (Join-Path $PSScriptRoot "LICENSE"), (Join-Path $PSScriptRoot "THIRD_PARTY_NOTICES.md") (Join-Path $PSScriptRoot "dist\Tweakset")
Write-Host "`nBuild output: $PSScriptRoot\dist\Tweakset\Tweakset.exe" -ForegroundColor Green
Write-Host "CLI:          $PSScriptRoot\dist\Tweakset\tweakset-cli.exe" -ForegroundColor Green
Write-Host "Restore:      $PSScriptRoot\dist\Tweakset\TweaksetRestore.exe" -ForegroundColor Green
