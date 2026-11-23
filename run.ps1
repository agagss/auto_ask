# run.ps1 - starts Agent Console on Windows (the counterpart of run.sh; setup.ps1's
# shortcuts and the agent-console command run this).
#
#   run.ps1           start it, or re-open its page when it is already running
#   run.ps1 --stop    stop it, together with the bots' Chrome windows it started
#   run.ps1 --status  is it running, and on which address
#   run.ps1 --log     open log\gui.log
#
# The app listens on http://127.0.0.1:7860/ (set AGENT_CONSOLE_PORT for another port).
# Its pid is kept in %LOCALAPPDATA%\agent-console\app.pid.
# This file is ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without a BOM.

$ErrorActionPreference = 'Stop'

$Root    = $PSScriptRoot
$Venv    = Join-Path $Root '.venv'
$Py      = Join-Path $Venv 'Scripts\python.exe'
$Gui     = Join-Path $Root 'gui\gui.py'
$LogDir  = Join-Path $Root 'log'
$Log     = Join-Path $LogDir 'gui.log'
$State   = Join-Path $env:LOCALAPPDATA 'agent-console'
$PidFile = Join-Path $State 'app.pid'
$Port    = if ($env:AGENT_CONSOLE_PORT) { $env:AGENT_CONSOLE_PORT } else { '7860' }
$Url     = "http://127.0.0.1:$Port/"

function Show-Message($text, $isError) {
  # Inputs: $text - message; $isError - $true for an error. Output: none; prints it and,
  # unless AGENT_CONSOLE_NO_POPUP is set (the agent-console command sets it, since it
  # runs in a terminal), also shows a message box - shortcuts have no visible window.
  Write-Host $text
  if (-not $env:AGENT_CONSOLE_NO_POPUP) {
    $icon = if ($isError) { 16 } else { 64 }
    try { (New-Object -ComObject WScript.Shell).Popup($text, 0, 'Agent Console', $icon) | Out-Null } catch { }
  }
}

function Get-RunningApp {
  # Inputs: none. Output: the process (cmd.exe running gui.py) of the running app, or
  # $null; a stale pid file is removed.
  if (-not (Test-Path $PidFile)) { return $null }
  $id = (Get-Content $PidFile -Raw).Trim() -as [int]
  if ($id) {
    $proc = Get-Process -Id $id -ErrorAction SilentlyContinue
    if ($proc -and $proc.ProcessName -eq 'cmd') { return $proc }
  }
  Remove-Item -Force $PidFile -ErrorAction SilentlyContinue
  return $null
}

$option = if ($args.Count -gt 0) { [string]$args[0] } else { '' }
$app = Get-RunningApp

switch ($option) {
  '' { }
  '--stop' {
    if ($app) {
      # /T also ends python and the Chrome windows it started.
      & taskkill.exe /PID $app.Id /T /F | Out-Null
      Remove-Item -Force $PidFile -ErrorAction SilentlyContinue
      Show-Message 'Agent Console was stopped.' $false
    } else {
      Show-Message 'Agent Console is not running.' $false
    }
    exit 0
  }
  '--status' {
    if ($app) { Write-Host "Agent Console is running (pid $($app.Id)) on $Url" }
    else { Write-Host 'Agent Console is not running.' }
    exit 0
  }
  '--log' {
    if (Test-Path $Log) { Start-Process notepad.exe -ArgumentList "`"$Log`"" }
    else { Show-Message "There is no log yet ($Log); start Agent Console first." $false }
    exit 0
  }
  default { Show-Message "Unknown option: $option (use --stop, --status or --log)." $true; exit 1 }
}

if ($app) { Start-Process $Url; exit 0 }

if (-not (Test-Path $Py)) { Show-Message "No .venv in $Root - run setup.ps1 first." $true; exit 1 }
if (-not (Test-Path $Gui)) { Show-Message "$Gui not found." $true; exit 1 }
New-Item -ItemType Directory -Force -Path $State, $LogDir | Out-Null

$chromeFile = Join-Path $Venv 'chrome-path.txt'
if (Test-Path $chromeFile) { $env:AGENT_CONSOLE_CHROME = (Get-Content $chromeFile -Raw).Trim() }
$env:VIRTUAL_ENV         = $Venv
$env:PATH                = "$(Join-Path $Venv 'Scripts');$env:PATH"
$env:GRADIO_SERVER_PORT  = $Port
$env:PYTHONUTF8          = '1'   # the log gets the app's emoji instead of a UnicodeEncodeError
$env:PYTHONUNBUFFERED    = '1'   # lines reach the log at once

# cmd /c strips the outer quotes: ""python" "gui.py" > "log" 2>&1"
$cmdLine = '/d /c ""' + $Py + '" "' + $Gui + '" > "' + $Log + '" 2>&1"'
$proc = Start-Process -FilePath $env:ComSpec -ArgumentList $cmdLine -WorkingDirectory $Root `
                      -WindowStyle Hidden -PassThru
Set-Content -Path $PidFile -Value $proc.Id -Encoding ASCII
Write-Host "Agent Console is starting on $Url (log: $Log); it opens in your browser."
