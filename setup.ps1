# setup.ps1 - Windows version of setup.sh: runs Cadence straight from this project
# folder (nothing is copied or packed) and gives it Start-menu and desktop shortcuts.
#
#   powershell -ExecutionPolicy Bypass -File setup.ps1                  set up / repair (safe to run again)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --remove         remove the shortcuts (the venv and files stay)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets  add the default (test) presets to
#                                  gui\presets.json again, in the "test" group; your own presets are kept
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --group-presets  only sort gui\presets.json into groups
#
# What it does:
#   1. creates <project>\.venv (or reuses a working one made for this folder) and pip-installs
#      <project>\requirements.txt - only again when that file changed
#   2. downloads Playwright's Chromium
#   3. finds Google Chrome (else Chromium, else Playwright's Chromium) and saves its path in
#      .venv\chrome-path.txt, where the sessions read it (setup.sh makes a google-chrome shim)
#   4. on a fresh install (no gui\presets.json yet) writes the default presets from
#      gui\presets.default.json; then gives every preset without a group one: "test" for
#      the test presets (names starting with test_), "misc" for all others
#   5. adds "Cadence" to the Start menu (plus "Stop" and "log" entries) and the
#      desktop, and the `cadence` command, all running run.ps1 in this folder
#      (icon: local\media\img\icon.ico, or icon.png wrapped into an .ico)
# The shortcuts store this folder's path: after moving the project, run setup.ps1 again.
# This file is ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without a BOM.

$ErrorActionPreference = 'Stop'

$AppId          = 'cadence'
$AppName        = 'Cadence'
$OldAppId       = 'agent-console'                                # the names before the rename to Cadence
$OldAppName     = 'Agent Console'
$MinPyMinor     = 10
$Root           = $PSScriptRoot                                  # setup.ps1 lives in the project root
$Venv           = Join-Path $Root '.venv'
$VenvPy         = Join-Path $Venv 'Scripts\python.exe'
$Req            = Join-Path $Root 'requirements.txt'
$Presets        = Join-Path $Root 'gui\presets.json'             # your presets (private, git-ignored)
$DefaultPresets = Join-Path $Root 'gui\presets.default.json'     # the shipped ones (shared)
$DefaultGroup   = 'misc'                                         # group of a preset saved without one
$TestGroup      = 'test'                                         # group of the test presets (test_*)
$ChromeFile     = Join-Path $Venv 'chrome-path.txt'
$MenuDir        = Join-Path ([Environment]::GetFolderPath('Programs')) $AppName
$BinDir         = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'   # on the user's PATH by default
$BinCmd         = Join-Path $BinDir "$AppId.cmd"
$Description    = 'Run LLM coding agents (ChatGPT, Claude, Gemini) from a local web UI'

function Step($text) { Write-Host ''; Write-Host "==> $text" }                 # Inputs: text. Output: a step heading.
function Ok($text)   { Write-Host "  + $text" }                                # Inputs: text. Output: a success line.
function Warn($text) { Write-Host "  ! $text" -ForegroundColor Yellow }        # Inputs: text. Output: a warning.
function Die($text)  { Write-Host ''; Write-Host "Error: $text" -ForegroundColor Red; exit 1 }  # Inputs: text. Output: the error; exits 1.

# ---------------------------------------------------------------------------
# Running other programs (PowerShell 5.1 turns their stderr into errors otherwise)
# ---------------------------------------------------------------------------
function Test-Native {
  # Inputs: $Exe - program; $Arguments - its arguments. Output: $true when it ran and
  # exited 0. Everything it prints is discarded.
  param([string]$Exe, [string[]]$Arguments)
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { & $Exe @Arguments *> $null; return ($LASTEXITCODE -eq 0) }
  catch { return $false }
  finally { $ErrorActionPreference = $old }
}

function Invoke-Native {
  # Inputs: $Exe - program; $Arguments - its arguments. Output: $true when it exited 0.
  # Its output is shown on the console.
  param([string]$Exe, [string[]]$Arguments)
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { & $Exe @Arguments | Out-Host; return ($LASTEXITCODE -eq 0) }
  catch { Warn $_.Exception.Message; return $false }
  finally { $ErrorActionPreference = $old }
}

function Get-NativeOutput {
  # Inputs: $Exe - program; $Arguments - its arguments. Output: the last line it printed
  # (trimmed) when it exited 0, else $null.
  param([string]$Exe, [string[]]$Arguments)
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try {
    $out = & $Exe @Arguments 2>$null
    if ($LASTEXITCODE -eq 0) {
      $line = "$($out | Select-Object -Last 1)".Trim()
      if ($line) { return $line }
    }
  } catch { }
  finally { $ErrorActionPreference = $old }
  return $null
}

# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------
function Test-PyVersion($py) {
  # Inputs: $py - a python executable. Output: $true when it is Python 3.MinPyMinor or newer.
  Test-Native $py @('-c', "import sys; sys.exit(0 if sys.version_info >= (3, $MinPyMinor) else 1)")
}

function Find-Python {
  # Inputs: none. Output: full path of the newest suitable python, or $null. Tries the
  # py launcher first, then python / python3 on PATH (the Microsoft Store stub fails the
  # version test, so it is skipped).
  $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
  if ($launcher) {
    foreach ($v in '3.14', '3.13', '3.12', '3.11', '3.10', '3') {
      $exe = Get-NativeOutput $launcher.Source @("-$v", '-c', 'import sys; print(sys.executable)')
      if ($exe -and (Test-Path -LiteralPath $exe) -and (Test-PyVersion $exe)) { return $exe }
    }
  }
  foreach ($name in 'python.exe', 'python3.exe') {
    foreach ($cmd in @(Get-Command $name -All -ErrorAction SilentlyContinue)) {
      if (Test-PyVersion $cmd.Source) { return $cmd.Source }
    }
  }
  return $null
}

function Test-VenvFolder {
  # Inputs: none. Output: $true when .venv's scripts were made for this folder, $false when
  # they name another one (the project was moved or copied) or cannot be read. Read from
  # Scripts\activate.bat: its 'set "VIRTUAL_ENV=<venv>"' line.
  $bat = Join-Path $Venv 'Scripts\activate.bat'
  if (-not (Test-Path -LiteralPath $bat)) { return $false }
  $m = Select-String -LiteralPath $bat -Pattern 'VIRTUAL_ENV=([^"\r\n]+)' | Select-Object -First 1
  if (-not $m) { return $false }
  $recorded = $m.Matches[0].Groups[1].Value.Trim().TrimEnd('\')
  $actual = (Resolve-Path -LiteralPath $Venv).Path.TrimEnd('\')
  return ($recorded -ieq $actual)
}

function Initialize-Venv {
  # Inputs: none. Output: none; makes sure .venv runs Python 3.10+ with pip (an existing
  # working venv is kept).
  Step "Python environment ($Venv)"
  if ((Test-Path $VenvPy) -and (Test-PyVersion $VenvPy) -and (Test-Native $VenvPy @('-m', 'pip', '--version')) -and (Test-VenvFolder)) {
    Ok "Using the existing venv ($(Get-NativeOutput $VenvPy @('-V')))"
    return
  }
  if ((Test-Path $Venv) -and -not (Test-VenvFolder)) {
    Warn 'the venv was made for another folder (the project was moved or copied); rebuilding it.'
  }
  $py = Find-Python
  if (-not $py) {
    Die "Python 3.$MinPyMinor or newer was not found. Install it from https://www.python.org/downloads/ (or: winget install Python.Python.3.13) and run this again."
  }
  if (-not (Test-Native $py @('-c', 'import venv, ensurepip'))) {
    Die "$py cannot create a venv (venv / ensurepip missing). Reinstall Python from python.org and run this again."
  }
  if (Test-Path $Venv) {
    try { Remove-Item -Recurse -Force $Venv }
    catch { Die "could not delete the old $Venv (is Cadence still running? stop it first)." }
  }
  if (-not (Invoke-Native $py @('-m', 'venv', $Venv))) { Die "could not create $Venv." }
  Ok "Created the venv ($(Get-NativeOutput $VenvPy @('-V')))"
  if (-not (Test-Native $VenvPy @('-c', 'import tkinter'))) {
    Warn "tkinter is missing, so the folder pickers will not open (run the Python installer again and tick 'tcl/tk and IDLE')."
  }
}

function Install-Packages {
  # Inputs: none. Output: none; pip-installs requirements.txt into the venv (skipped when
  # it has not changed since the last run) and Playwright's Chromium.
  Step 'Python packages'
  if (-not (Test-Path $Req)) { Die "$Req not found." }
  $stamp = Join-Path $Venv '.requirements.sha256'
  $sum = (Get-FileHash -Algorithm SHA256 -LiteralPath $Req).Hash.ToLower()
  if ((Test-Path $stamp) -and ((Get-Content $stamp -Raw).Trim() -eq $sum)) {
    Ok 'Already up to date'
  } else {
    if (-not (Invoke-Native $VenvPy @('-m', 'pip', 'install', '--disable-pip-version-check', '-q', '--upgrade', 'pip', 'wheel'))) {
      Die 'could not upgrade pip in the venv.'
    }
    if (-not (Invoke-Native $VenvPy @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', $Req))) {
      Die "pip could not install $Req."
    }
    Set-Content -Path $stamp -Value $sum -Encoding ASCII
    Ok 'Installed'
  }
  Step 'Playwright browser (Chromium)'
  if (Invoke-Native $VenvPy @('-m', 'playwright', 'install', 'chromium')) { Ok 'Ready' }
  else { Warn "download failed; retry later: `"$VenvPy`" -m playwright install chromium" }
}

function Find-Chrome {
  # Inputs: none. Output: none; writes the Chrome to use into .venv\chrome-path.txt:
  # Google Chrome (registry App Paths, then the usual install folders), else Chromium,
  # else Playwright's Chromium as a last resort.
  Step 'Google Chrome (used by "Persistent Chrome login")'
  if (Test-Path $ChromeFile) { Remove-Item -Force $ChromeFile }
  $candidates = @()
  foreach ($hive in 'HKCU:', 'HKLM:') {
    $item = Get-ItemProperty -Path "$hive\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe" -ErrorAction SilentlyContinue
    if ($item -and $item.'(default)') { $candidates += $item.'(default)'.Trim('"') }
  }
  foreach ($base in $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA) {
    if ($base) { $candidates += Join-Path $base 'Google\Chrome\Application\chrome.exe' }
  }
  $target = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
  if ($target) {
    Ok "Found $target"
  } else {
    $chromium = Join-Path $env:LOCALAPPDATA 'Chromium\Application\chrome.exe'
    if (Test-Path -LiteralPath $chromium) {
      $target = $chromium
    } else {
      $target = Get-NativeOutput $VenvPy @('-c', 'from playwright.sync_api import sync_playwright; p = sync_playwright().start(); print(p.chromium.executable_path); p.stop()')
    }
    Warn 'Google Chrome is not installed; Google sign-in (Gemini) may refuse the fallback.'
  }
  if ($target -and (Test-Path -LiteralPath $target)) {
    Set-Content -Path $ChromeFile -Value $target -Encoding UTF8
    Ok "Using $target as google-chrome"
  } else {
    Warn 'no Chrome found: install Google Chrome, or untick "Persistent Chrome login" in the app.'
  }
}

# ---------------------------------------------------------------------------
# Default presets and preset groups (same Python as in setup.sh)
# ---------------------------------------------------------------------------
$PresetsPy = @'
import json, os, sys

mine_path, default_path, mode, default_group, test_group = sys.argv[1:6]
try:
    with open(mine_path, encoding="utf-8") as f:
        mine = json.load(f)
except (OSError, json.JSONDecodeError) as exc:
    sys.exit(f"  ! {mine_path} cannot be read ({exc}); fix or delete it and run again.")
if not isinstance(mine, dict) or not isinstance(mine.get("presets"), dict):
    mine = {"presets": {}}
presets = mine["presets"]

added = 0
if mode == "merge":
    with open(default_path, encoding="utf-8") as f:
        defaults = json.load(f).get("presets", {})
    presets.update(defaults)
    added = len(defaults)

grouped = {}
for name, preset in presets.items():
    if isinstance(preset, dict) and not " ".join(str(preset.get("group") or "").split()):
        preset["group"] = test_group if name.startswith("test_") else default_group
        grouped[preset["group"]] = grouped.get(preset["group"], 0) + 1

if added or grouped:
    tmp = mine_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mine, f, indent=2, ensure_ascii=False)
    os.replace(tmp, mine_path)
if mode == "merge":
    print(f"  + Added / reset {added} default preset(s) (group \"{test_group}\"); "
          f"{len(presets) - added} of yours kept.")
if grouped:
    print("  + Grouped " + ", ".join(f"{n} preset(s) into \"{g}\"" for g, n in sorted(grouped.items()))
          + ".")
else:
    print("  + Every preset already has a group.")
groups = {}
for name, preset in presets.items():
    if isinstance(preset, dict):
        groups[preset.get("group")] = groups.get(preset.get("group"), 0) + 1
print("  + Groups: " + (", ".join(f"{g} ({n})" for g, n in sorted(groups.items(), key=str)) or "none"))
'@

function Update-Presets($mode) {
  # Inputs: $mode - "merge" (add every default preset to gui\presets.json, replacing those
  # with the same name) or "group" (no merge). Output: none. Then every preset without a
  # group gets one: "test" for names starting with test_, "misc" otherwise.
  $py = $VenvPy
  if (-not (Test-Path $py)) {
    $py = Find-Python
    if (-not $py) { Die "Python 3.$MinPyMinor or newer is needed to update the presets." }
  }
  $tmp = Join-Path ([IO.Path]::GetTempPath()) "$AppId-presets-$PID.py"
  [IO.File]::WriteAllText($tmp, $PresetsPy, (New-Object Text.UTF8Encoding $false))
  try { $done = Invoke-Native $py @($tmp, $Presets, $DefaultPresets, $mode, $DefaultGroup, $TestGroup) }
  finally { Remove-Item -Force $tmp -ErrorAction SilentlyContinue }
  if (-not $done) { Die 'could not update gui\presets.json.' }
}

function Install-Presets($mode) {
  # Inputs: $mode - "merge" to add the default presets to an existing gui\presets.json
  # (--reset-presets), anything else = only on a fresh install. Output: none. With no
  # gui\presets.json yet it is copied from gui\presets.default.json; afterwards every
  # preset without a group is sorted into one (Update-Presets).
  Step 'Presets (gui\presets.json)'
  if (-not (Test-Path $DefaultPresets)) {
    Warn 'no gui\presets.default.json in this copy; no default presets added.'
    if (Test-Path $Presets) { Update-Presets 'group' }
    return
  }
  if (-not (Test-Path $Presets)) {
    Copy-Item -LiteralPath $DefaultPresets -Destination $Presets
    Ok 'Fresh install: wrote the default presets (Load preset in the app).'
    Update-Presets 'group'
    return
  }
  if ($mode -ne 'merge') {
    Ok 'Keeping your presets (setup.ps1 --reset-presets adds the defaults again).'
    Update-Presets 'group'
    return
  }
  Update-Presets 'merge'
}

# ---------------------------------------------------------------------------
# Shortcuts
# ---------------------------------------------------------------------------
function ConvertTo-Ico($png, $ico) {
  # Inputs: $png - a PNG file; $ico - .ico file to write. Output: none; writes an .ico
  # that holds the PNG as its only image (Windows Vista and later read these).
  $bytes = [IO.File]::ReadAllBytes($png)
  $w = ([int]$bytes[16] -shl 24) -bor ([int]$bytes[17] -shl 16) -bor ([int]$bytes[18] -shl 8) -bor [int]$bytes[19]
  $h = ([int]$bytes[20] -shl 24) -bor ([int]$bytes[21] -shl 16) -bor ([int]$bytes[22] -shl 8) -bor [int]$bytes[23]
  if ($w -gt 256 -or $h -gt 256) { Warn "$png is ${w}x${h}; icons should be at most 256x256, so it may not show." }
  $ms = New-Object IO.MemoryStream
  $bw = New-Object IO.BinaryWriter($ms)
  $bw.Write([uint16]0); $bw.Write([uint16]1); $bw.Write([uint16]1)          # header: icon, 1 image
  $bw.Write([byte]$(if ($w -ge 256) { 0 } else { $w }))                      # 0 means 256
  $bw.Write([byte]$(if ($h -ge 256) { 0 } else { $h }))
  $bw.Write([byte]0); $bw.Write([byte]0)                                     # no palette, reserved
  $bw.Write([uint16]1); $bw.Write([uint16]32)                                # planes, bits per pixel
  $bw.Write([uint32]$bytes.Length); $bw.Write([uint32]22)                    # image size, offset
  $bw.Write($bytes)
  $bw.Flush()
  [IO.File]::WriteAllBytes($ico, $ms.ToArray())
}

function Get-Icon {
  # Inputs: none. Output: path of the shortcuts' .ico - local\media\img\icon.ico or
  # logo.ico, else icon.png / logo.png wrapped into .venv\cadence.ico - or $null
  # when there is none (Windows shortcuts cannot use the .svg).
  $img = Join-Path $Root 'local\media\img'
  foreach ($name in 'icon.ico', 'logo.ico') {
    $path = Join-Path $img $name
    if (Test-Path $path) { return $path }
  }
  foreach ($name in 'icon.png', 'logo.png') {
    $path = Join-Path $img $name
    if (Test-Path $path) {
      $ico = Join-Path $Venv "$AppId.ico"
      ConvertTo-Ico $path $ico
      return $ico
    }
  }
  return $null
}

function New-Shortcut($path, $runArgs, $icon, $desc) {
  # Inputs: $path - .lnk file to write; $runArgs - options for run.ps1 ("", "--stop",
  # "--log"); $icon - .ico path or $null; $desc - tooltip. Output: none; the shortcut
  # runs run.ps1 through PowerShell without a visible window.
  $shell = New-Object -ComObject WScript.Shell
  $lnk = $shell.CreateShortcut($path)
  $lnk.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
  $lnk.Arguments = ("-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Root\run.ps1`" $runArgs").Trim()
  $lnk.WorkingDirectory = $Root
  $lnk.WindowStyle = 7                                                       # start minimized
  $lnk.Description = $desc
  if ($icon) { $lnk.IconLocation = "$icon,0" }
  $lnk.Save()
}

function Install-Shortcuts {
  # Inputs: none. Output: none; adds the Start-menu folder (app, Stop, log), the desktop
  # icon and the cadence command; the old Agent Console ones go (Remove-OldShortcuts).
  Step 'Shortcuts and icon'
  Remove-OldShortcuts
  if (-not (Test-Path (Join-Path $Root 'run.ps1'))) { Die 'run.ps1 not found - put it next to setup.ps1 in the project root.' }
  $icon = Get-Icon
  if ($icon) { Ok "Icon: $icon" }
  else { Warn 'no icon.ico or icon.png in local\media\img (shortcuts cannot use .svg); using the default icon.' }

  New-Item -ItemType Directory -Force -Path $MenuDir | Out-Null
  New-Shortcut (Join-Path $MenuDir "$AppName.lnk") '' $icon $Description
  New-Shortcut (Join-Path $MenuDir "Stop $AppName.lnk") '--stop' $icon "Stop $AppName"
  New-Shortcut (Join-Path $MenuDir "$AppName log.lnk") '--log' $icon "Open the $AppName log file"
  Ok "Start menu: $AppName (with 'Stop $AppName' and '$AppName log')"

  $desk = [Environment]::GetFolderPath('Desktop')
  if ($desk -and (Test-Path $desk)) {
    New-Shortcut (Join-Path $desk "$AppName.lnk") '' $icon $Description
    Ok "Desktop icon: $(Join-Path $desk "$AppName.lnk")"
  } else {
    Warn 'no desktop folder found; only the Start-menu entries were added.'
  }

  New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
  Set-Content -Path $BinCmd -Encoding ASCII -Value @(
    '@echo off',
    'setlocal',
    'set CADENCE_NO_POPUP=1',
    "powershell -NoProfile -ExecutionPolicy Bypass -File `"$Root\run.ps1`" %*"
  )
  if (($env:Path -split ';') -contains $BinDir) { Ok "Terminal command: $AppId" }
  else { Warn "wrote $BinCmd, but that folder is not on your PATH; add it to use the $AppId command." }
}

function Remove-OldShortcuts {
  # Inputs: none. Output: none; deletes the Start-menu folder, desktop icon and command
  # left by a setup from before the rename to Cadence (Agent Console / agent-console).
  $found = $false
  $oldMenu = Join-Path ([Environment]::GetFolderPath('Programs')) $OldAppName
  if (Test-Path $oldMenu) { Remove-Item -Recurse -Force $oldMenu; $found = $true }
  $desk = [Environment]::GetFolderPath('Desktop')
  $oldLnk = if ($desk) { Join-Path $desk "$OldAppName.lnk" } else { $null }
  if ($oldLnk -and (Test-Path $oldLnk)) { Remove-Item -Force $oldLnk; $found = $true }
  $oldCmd = Join-Path $BinDir "$OldAppId.cmd"
  if (Test-Path $oldCmd) { Remove-Item -Force $oldCmd; $found = $true }
  if ($found) { Ok "Removed the old $OldAppName shortcuts and command (now: $AppId)." }
}

function Remove-Shortcuts {
  # Inputs: none. Output: none; deletes the Start-menu folder, the desktop icon and the
  # cadence command, and the old Agent Console ones (the project and .venv are not touched).
  Remove-OldShortcuts
  if (Test-Path $MenuDir) { Remove-Item -Recurse -Force $MenuDir }
  $desk = [Environment]::GetFolderPath('Desktop')
  if ($desk) { Remove-Item -Force (Join-Path $desk "$AppName.lnk") -ErrorAction SilentlyContinue }
  Remove-Item -Force $BinCmd -ErrorAction SilentlyContinue
  Ok "Removed the $AppName shortcuts (the project folder and .venv are unchanged)."
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
$Help = @'
setup.ps1 - set up Cadence on Windows (run from the project root).
  powershell -ExecutionPolicy Bypass -File setup.ps1                  set up / repair (safe to run again)
  powershell -ExecutionPolicy Bypass -File setup.ps1 --remove         remove the shortcuts
  powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets  add the default (test) presets again
  powershell -ExecutionPolicy Bypass -File setup.ps1 --group-presets  only sort gui\presets.json into groups
'@

$option = if ($args.Count -gt 0) { [string]$args[0] } else { '' }
switch ($option) {
  ''                { }
  '--remove'        { Remove-Shortcuts; exit 0 }
  '--reset-presets' { Install-Presets 'merge'; exit 0 }
  '--group-presets' {
    Step 'Preset groups (gui\presets.json)'
    if (-not (Test-Path $Presets)) { Die "$Presets not found (run setup.ps1 first)." }
    Update-Presets 'group'; exit 0
  }
  { $_ -in '-h', '--help', '/?' } { Write-Host $Help; exit 0 }
  default           { Die "unknown option: $option (see --help)" }
}

$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Die 'run this as your normal user, not "as administrator".'
}
if (-not (Test-Path (Join-Path $Root 'gui\gui.py'))) {
  Die "gui\gui.py not found in $Root - put setup.ps1 and run.ps1 in the project root."
}

Initialize-Venv
Install-Packages
Find-Chrome
Install-Presets ''
Install-Shortcuts

Step 'Done'
Write-Host @"
  Start:  double-click "$AppName" on the desktop or in the Start menu, or run: $AppId
          (it opens in your browser; clicking again re-opens the running app)
  Stop:   Start menu > "Stop $AppName", or: $AppId --stop
  Status: $AppId --status
  Log:    $AppId --log   (log\gui.log)
  Help:   the Tutorial button in the app's left bar
  Moved the project folder? Run this script again so the shortcuts point to the new place.
"@
