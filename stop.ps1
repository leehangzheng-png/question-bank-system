# Stop only processes recorded by this project's start.ps1.
# Usage: .\stop.ps1 [-NoPause]
param([switch]$NoPause)

. (Join-Path $PSScriptRoot 'startup-common.ps1')

function Stop-QBank {
    param([Parameter(Mandatory = $true)][string]$Root)

    $paths = Get-QBankPaths -Root $Root
    if (-not (Test-Path -LiteralPath $paths.StateFile -PathType Leaf)) {
        throw "Project state file is missing: $($paths.StateFile). Unknown processes were not stopped."
    }
    try {
        $state = Get-Content -LiteralPath $paths.StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        throw "Project state file is unreadable: $($paths.StateFile). No process was stopped."
    }
    if ($state.Version -ne 1 -or $state.ProjectRoot -ine $paths.Root -or
        $null -eq $state.Backend -or $null -eq $state.Frontend -or
        $state.Backend.Pid -eq $state.Frontend.Pid) {
        throw 'Project state does not match this launcher; no process was stopped.'
    }
    $backendProcess = Get-QBankVerifiedProcess -Record $state.Backend
    $frontendProcess = Get-QBankVerifiedProcess -Record $state.Frontend
    if ($null -eq $backendProcess -or $null -eq $frontendProcess) {
        throw 'Recorded process identity changed or is unavailable; no process was stopped.'
    }

    $backendProcess.Kill()
    $frontendProcess.Kill()
    $backendStopped = $backendProcess.WaitForExit(5000)
    $frontendStopped = $frontendProcess.WaitForExit(5000)
    if (-not $backendStopped -or -not $frontendStopped) {
        throw 'A recorded process did not stop within five seconds; state was preserved.'
    }
    Remove-Item -LiteralPath $paths.StateFile -Force
    Write-Host 'Only the two recorded project services were stopped.'
}

if ($MyInvocation.InvocationName -ne '.') {
    $ErrorActionPreference = 'Stop'
    try {
        Stop-QBank -Root $PSScriptRoot
        if (-not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
    } catch {
        [Console]::Error.WriteLine('[ERROR] ' + $_.Exception.Message)
        if (-not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
        exit 1
    }
}
