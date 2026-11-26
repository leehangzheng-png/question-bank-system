# Windows PowerShell 5.1-compatible helpers shared by the project launcher.

function Get-QBankPaths {
    param([Parameter(Mandatory = $true)][string]$Root)

    $absoluteRoot = [System.IO.Path]::GetFullPath($Root)
    $backendDir = Join-Path $absoluteRoot 'backend'
    $frontendDir = Join-Path $absoluteRoot 'frontend'
    $runDir = Join-Path $absoluteRoot '.run'
    return [pscustomobject]@{
        Root = $absoluteRoot
        BackendDir = $backendDir
        FrontendDir = $frontendDir
        VenvPython = Join-Path $backendDir 'venv\Scripts\python.exe'
        ViteJs = Join-Path $frontendDir 'node_modules\vite\bin\vite.js'
        RunDir = $runDir
        StateFile = Join-Path $runDir 'services.json'
    }
}

function Assert-QBankVenv {
    param([Parameter(Mandatory = $true)][string]$PythonPath)

    if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
        throw "Project venv interpreter is missing: $PythonPath"
    }
    try {
        & $PythonPath -c 'import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 2)'
        if ($LASTEXITCODE -ne 0) {
            throw 'Interpreter is not a virtual environment'
        }
        & $PythonPath -c 'import uvicorn, fastapi, sqlalchemy'
        if ($LASTEXITCODE -ne 0) {
            throw 'Backend dependencies are incomplete'
        }
    } catch {
        throw "Project venv is unusable: $PythonPath. Run this interpreter with -m pip install -r requirements.txt. Cause: $($_.Exception.Message)"
    }
}

function Assert-QBankPortFree {
    param([Parameter(Mandatory = $true)][int]$Port)

    if ($Port -lt 1 -or $Port -gt 65535) {
        throw "Invalid port: $Port"
    }
    $listener = [System.Net.Sockets.TcpListener]::new(
        [System.Net.IPAddress]::Loopback, $Port
    )
    try {
        $listener.Start()
    } catch {
        throw "127.0.0.1:$Port is occupied or cannot be bound; existing processes were not stopped."
    } finally {
        $listener.Stop()
    }
}

function Get-QBankVerifiedProcess {
    param([Parameter(Mandatory = $true)]$Record)

    try {
        if (-not $Record.Pid -or -not $Record.Exe -or -not $Record.StartTicks) {
            return $null
        }
        $process = Get-Process -Id ([int]$Record.Pid) -ErrorAction Stop
        if (-not $process.Path) {
            return $null
        }
        if ($process.Path -ieq [string]$Record.Exe -and
            $process.StartTime.ToUniversalTime().Ticks -eq [long]$Record.StartTicks) {
            return $process
        }
        return $null
    } catch {
        return $null
    }
}

function Test-QBankProcessIdentity {
    param([Parameter(Mandatory = $true)]$Record)
    return $null -ne (Get-QBankVerifiedProcess -Record $Record)
}
