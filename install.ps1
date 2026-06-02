#Requires -Version 5.1
<#
.SYNOPSIS
    Installs the Claude Sessions Dashboard for the current user (no admin required).

.DESCRIPTION
    Sets up autostart at login via the Windows Startup folder and prints the
    VS Code keybinding snippet. Does NOT modify any system or VS Code files.

.PARAMETER Port
    TCP port the dashboard listens on. Default: 3456.

.PARAMETER NoAutostart
    Skip creating the Startup-folder launcher (useful if you prefer to start
    the server manually or via a different mechanism).

.EXAMPLE
    .\install.ps1
    .\install.ps1 -Port 4000
    .\install.ps1 -NoAutostart
#>
[CmdletBinding()]
param(
    [int]   $Port        = 3456,
    [switch]$NoAutostart
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ─── banner ───────────────────────────────────────────────────────────────────

Write-Host ""
Write-Host "╔══════════════════════════════════════════════════════════════╗" -ForegroundColor Cyan
Write-Host "║        Claude Sessions Dashboard  —  local installer         ║" -ForegroundColor Cyan
Write-Host "╠══════════════════════════════════════════════════════════════╣" -ForegroundColor Cyan
Write-Host "║  A tiny, dependency-free, 100 % local dashboard for your     ║" -ForegroundColor Cyan
Write-Host "║  Claude Code sessions. Reads only ~/.claude transcripts.     ║" -ForegroundColor Cyan
Write-Host "║  Binds to localhost only. Sends nothing anywhere.            ║" -ForegroundColor Cyan
Write-Host "╚══════════════════════════════════════════════════════════════╝" -ForegroundColor Cyan
Write-Host ""

# ─── locate repo ──────────────────────────────────────────────────────────────

$RepoDir   = $PSScriptRoot
$ServerPy  = Join-Path $RepoDir 'server.py'

if (-not (Test-Path $ServerPy)) {
    Write-Host "ERROR: server.py not found next to this script ($ServerPy)." -ForegroundColor Red
    Write-Host "       Run install.ps1 from inside the cloned repository folder." -ForegroundColor Red
    exit 1
}

Write-Host "[1/5] Repository: $RepoDir" -ForegroundColor Green

# ─── check python ─────────────────────────────────────────────────────────────

Write-Host "[2/5] Checking prerequisites..." -ForegroundColor Green

$PythonExe = $null
try {
    $pyVersion = & python --version 2>&1
    if ($LASTEXITCODE -eq 0) {
        $PythonExe = 'python'
        Write-Host "      python  : found  ($pyVersion)" -ForegroundColor Green
    }
} catch { }

if (-not $PythonExe) {
    Write-Host ""
    Write-Host "ERROR: 'python' was not found on your PATH." -ForegroundColor Red
    Write-Host "       Install Python 3.8+ from https://www.python.org/downloads/" -ForegroundColor Yellow
    Write-Host "       Make sure to tick 'Add Python to PATH' during setup." -ForegroundColor Yellow
    Write-Host ""
    exit 1
}

# Prefer pythonw for the hidden background launcher (no console window).
$PythonwExe = $null
$pythonwPath = Join-Path (Split-Path (Get-Command python -ErrorAction SilentlyContinue).Source) 'pythonw.exe'
if (Test-Path $pythonwPath) {
    $PythonwExe = $pythonwPath
    Write-Host "      pythonw : found  ($PythonwExe)" -ForegroundColor Green
} else {
    Write-Host "      pythonw : not found — will use python.exe with hidden window" -ForegroundColor Yellow
}

# ─── check claude CLI ─────────────────────────────────────────────────────────

try {
    $claudeVersion = & claude --version 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "      claude  : found  ($claudeVersion)" -ForegroundColor Green
    } else {
        throw "non-zero exit"
    }
} catch {
    Write-Host ""
    Write-Host "WARNING: 'claude' CLI was not found on your PATH." -ForegroundColor Yellow
    Write-Host "         The dashboard is only useful with Claude Code installed." -ForegroundColor Yellow
    Write-Host "         Install it from: https://claude.ai/claude-code" -ForegroundColor Yellow
    Write-Host "         Continuing anyway..." -ForegroundColor Yellow
    Write-Host ""
}

# ─── autostart via Task Scheduler ──────────────────────────────────────────────

$TaskName = 'ClaudeSessionsDashboard'
$LauncherExe = if ($PythonwExe) { $PythonwExe } else { $PythonExe }

if ($NoAutostart) {
    Write-Host "[3/5] Skipping autostart (NoAutostart flag set)." -ForegroundColor Yellow
} else {
    Write-Host "[3/5] Setting up autostart (Task Scheduler, at logon, auto-restart)..." -ForegroundColor Green

    # Remove a legacy Startup-folder launcher from older installs, if present.
    $LegacyVbs = Join-Path ([Environment]::GetFolderPath('Startup')) 'claude-dashboard.vbs'
    if (Test-Path $LegacyVbs) {
        Remove-Item $LegacyVbs -ErrorAction SilentlyContinue
        Write-Host "      Removed legacy Startup launcher (replaced by the task)." -ForegroundColor DarkGray
    }

    # Non-default port → persist as a user env var so the task inherits it at logon.
    if ($Port -ne 3456) {
        [Environment]::SetEnvironmentVariable('CLAUDE_DASHBOARD_PORT', "$Port", 'User')
    }

    $me = "$env:USERDOMAIN\$env:USERNAME"
    $taskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Claude Sessions Dashboard - local dashboard for Claude Code sessions. Starts hidden at logon.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>$me</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$me</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$LauncherExe</Command>
      <Arguments>"$ServerPy"</Arguments>
      <WorkingDirectory>$RepoDir</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

    $taskXmlPath = Join-Path $env:TEMP 'claude-dashboard-task.xml'
    $taskXml | Out-File -FilePath $taskXmlPath -Encoding Unicode
    & schtasks /create /tn $TaskName /xml "$taskXmlPath" /f | Out-Null
    Remove-Item $taskXmlPath -ErrorAction SilentlyContinue

    if ($LASTEXITCODE -eq 0) {
        Write-Host "      Registered scheduled task '$TaskName' (runs hidden at every logon)." -ForegroundColor Green
        Write-Host "      It auto-restarts (up to 3x, 1 min apart) if it ever stops." -ForegroundColor Green
    } else {
        Write-Host "      Could not register the task automatically (exit $LASTEXITCODE)." -ForegroundColor Yellow
        Write-Host "      You can still start it manually: python server.py" -ForegroundColor Yellow
    }
}

# ─── VS Code keybinding snippet ───────────────────────────────────────────────

Write-Host ""
Write-Host "[4/5] VS Code keybinding snippet" -ForegroundColor Green
Write-Host "      Add this to your keybindings.json (File > Preferences > Keyboard Shortcuts" -ForegroundColor Cyan
Write-Host "      then click the '{}' icon in the top-right corner):" -ForegroundColor Cyan
Write-Host ""
Write-Host @"
  {
    "key": "ctrl+alt+d",
    "command": "simpleBrowser.show",
    "args": "http://localhost:$Port/?root=`${workspaceFolder}"
  }
"@ -ForegroundColor White
Write-Host ""
Write-Host "      Ctrl+Alt+D will open the dashboard scoped to the current" -ForegroundColor Cyan
Write-Host "      workspace folder in VS Code's built-in Simple Browser." -ForegroundColor Cyan

# ─── optional terminal profile ────────────────────────────────────────────────

Write-Host ""
Write-Host "      Optional — terminal profile for a manual start (settings.json):" -ForegroundColor Cyan
Write-Host ""
Write-Host @"
  "terminal.integrated.profiles.windows": {
    "Claude Dashboard": {
      "source": "PowerShell",
      "args": ["-NoProfile", "-Command",
               "python '$ServerPy'; Read-Host 'Press Enter to close'"]
    }
  }
"@ -ForegroundColor White

# ─── start the server now ─────────────────────────────────────────────────────

Write-Host ""
Write-Host "[5/5] Starting the server now..." -ForegroundColor Green

$launcherExe = if ($PythonwExe) { $PythonwExe } else { $PythonExe }

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName               = $launcherExe
$psi.Arguments              = "`"$ServerPy`""
$psi.WorkingDirectory       = $RepoDir
$psi.WindowStyle            = [System.Diagnostics.ProcessWindowStyle]::Hidden
$psi.CreateNoWindow         = $true
$psi.UseShellExecute        = $false
$psi.EnvironmentVariables['CLAUDE_DASHBOARD_PORT'] = "$Port"

try {
    $proc = [System.Diagnostics.Process]::Start($psi)
    Write-Host "      Server started (PID $($proc.Id))." -ForegroundColor Green
} catch {
    Write-Host "      Could not start server automatically: $_" -ForegroundColor Yellow
    Write-Host "      Start it manually: python server.py" -ForegroundColor Yellow
}

# ─── done ─────────────────────────────────────────────────────────────────────

Write-Host ""
Write-Host "══════════════════════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host "  Done — next steps" -ForegroundColor Cyan
Write-Host "══════════════════════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host ""
Write-Host "  1. Open   http://localhost:$Port   in your browser — it's running now." -ForegroundColor White
Write-Host ""
Write-Host "  2. Paste the keybinding snippet above into VS Code's keybindings.json" -ForegroundColor White
Write-Host "     so Ctrl+Alt+D opens it scoped to whichever repo you have open." -ForegroundColor White
Write-Host ""
if (-not $NoAutostart) {
    Write-Host "  3. It will start automatically at every Windows login via the" -ForegroundColor White
    Write-Host "     '$TaskName' scheduled task (hidden, auto-restarting)." -ForegroundColor White
    Write-Host "     To remove autostart, run:  schtasks /delete /tn $TaskName /f" -ForegroundColor White
    Write-Host ""
}
Write-Host "  That's it. No dependencies, no cloud, no telemetry." -ForegroundColor DarkGray
Write-Host ""
