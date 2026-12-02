# Project-local Windows PowerShell launcher.
# Usage: .\start.ps1 [-NoBrowser] [-NoPause] [-TimeoutSeconds 45] [-AdminPassword <value>]
param(
    [switch]$NoBrowser,
    [switch]$NoPause,
    [ValidateRange(0, 120)][int]$TimeoutSeconds = 45,
    # Only needed on the very first run of a fresh clone; otherwise the password
    # is taken from backend/.env or prompted for once.
    [string]$AdminPassword
)

$ErrorActionPreference = 'Stop'
try {
    . (Join-Path $PSScriptRoot 'startup-launch.ps1')
    Start-QBank -Root $PSScriptRoot -NoBrowser:$NoBrowser -TimeoutSeconds $TimeoutSeconds -AdminPassword $AdminPassword -NonInteractive:([bool]$AdminPassword)
    Write-Host 'Use .\stop.ps1 to stop only this project.'
    if (-not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
} catch {
    [Console]::Error.WriteLine('[ERROR] ' + $_.Exception.Message)
    if (-not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
    exit 1
}