# Project-local Windows PowerShell launcher.
# Usage: .\start.ps1 [-NoBrowser] [-NoPause] [-TimeoutSeconds 45]
param(
    [switch]$NoBrowser,
    [switch]$NoPause,
    [ValidateRange(0, 120)][int]$TimeoutSeconds = 45
)

$ErrorActionPreference = 'Stop'
try {
    . (Join-Path $PSScriptRoot 'startup-launch.ps1')
    Start-QBank -Root $PSScriptRoot -NoBrowser:$NoBrowser -TimeoutSeconds $TimeoutSeconds
    Write-Host 'Use .\stop.ps1 to stop only this project.'
    if (-not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
} catch {
    [Console]::Error.WriteLine('[ERROR] ' + $_.Exception.Message)
    if (-not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
    exit 1
}
