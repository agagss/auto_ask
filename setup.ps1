# setup.ps1 - Windows launcher of install.py, which holds every setup step (the same file
# setup.sh runs on Linux and macOS). It only finds a Python 3.10+ and runs install.py with it.
#
#   powershell -ExecutionPolicy Bypass -File setup.ps1                  set up / repair (safe to run again)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --remove         remove the shortcuts (the venv and files stay)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets  add the default (test) presets to
#                                  gui\presets.json again, in the "test" group; your own presets are kept
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --group-presets  only sort gui\presets.json into groups
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --help           what install.py does, step by step
#
# This file is ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without a BOM.

$ErrorActionPreference = 'Stop'

$MinPyMinor = 10
$Installer  = Join-Path $PSScriptRoot 'install.py'                  # setup.ps1 lives in the project root

function Die($text) { Write-Host ''; Write-Host "Error: $text" -ForegroundColor Red; exit 1 }  # Inputs: text. Output: the error; exits 1.

function Test-Native {
  # Inputs: $Exe - program; $Arguments - its arguments. Output: $true when it ran and
  # exited 0. Everything it prints is discarded (PowerShell 5.1 turns stderr into errors
  # otherwise).
  param([string]$Exe, [string[]]$Arguments)
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { & $Exe @Arguments *> $null; return ($LASTEXITCODE -eq 0) }
  catch { return $false }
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

if (-not (Test-Path -LiteralPath $Installer)) { Die "install.py not found in $PSScriptRoot - keep it next to setup.ps1." }
$py = Find-Python
if (-not $py) {
  Die "Python 3.$MinPyMinor or newer was not found. Install it from https://www.python.org/downloads/ (or: winget install Python.Python.3.13) and run this again."
}
$ErrorActionPreference = 'Continue'                                 # install.py reports its own errors
& $py $Installer @args
exit $LASTEXITCODE
