# Project-local launch workflow. Dot-sourceable for the contract tests.
. (Join-Path $PSScriptRoot 'startup-common.ps1')

function Initialize-QBankEnvironment {
    param([Parameter(Mandatory = $true)]$Paths)

    if (-not (Test-Path -LiteralPath $Paths.BackendDir -PathType Container)) {
        throw "Backend directory is missing: $($Paths.BackendDir)"
    }
    if (-not (Test-Path -LiteralPath $Paths.FrontendDir -PathType Container)) {
        throw "Frontend directory is missing: $($Paths.FrontendDir)"
    }

    $venvDir = Join-Path $Paths.BackendDir 'venv'
    if (-not (Test-Path -LiteralPath $venvDir)) {
        $basePython = Get-Command python.exe -ErrorAction SilentlyContinue
        if (-not $basePython) {
            throw 'Python 3 is not on PATH; cannot create the project venv.'
        }
        & $basePython.Source -m venv $venvDir
        if ($LASTEXITCODE -ne 0) {
            throw "Project venv creation failed with exit code $LASTEXITCODE."
        }
        & $Paths.VenvPython -m pip install -r (Join-Path $Paths.BackendDir 'requirements.txt')
        if ($LASTEXITCODE -ne 0) {
            throw "Project venv dependency installation failed with exit code $LASTEXITCODE."
        }
    }
    Assert-QBankVenv -PythonPath $Paths.VenvPython

    $node = Get-Command node.exe -ErrorAction SilentlyContinue
    $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $node -or -not $npm) {
        throw 'Node.js and npm must both be on PATH.'
    }
    if (-not (Test-Path -LiteralPath $Paths.ViteJs -PathType Leaf)) {
        if (-not (Test-Path -LiteralPath (Join-Path $Paths.FrontendDir 'package-lock.json'))) {
            throw 'Frontend package-lock.json is missing; npm ci cannot run.'
        }
        Push-Location $Paths.FrontendDir
        try {
            & $npm.Source ci --silent
            if ($LASTEXITCODE -ne 0) {
                throw "Frontend dependency installation failed with exit code $LASTEXITCODE."
            }
        } finally {
            Pop-Location
        }
    }
    if (-not (Test-Path -LiteralPath $Paths.ViteJs -PathType Leaf)) {
        throw "Vite entry point is missing after install: $($Paths.ViteJs)"
    }
    return [pscustomobject]@{
        Python = $Paths.VenvPython
        Node = $node.Source
    }
}

function Get-QBankAdminUsername {
    param([Parameter(Mandatory = $true)][string]$BackendDir)

    $envPath = Join-Path $BackendDir '.env'
    if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
        return 'admin'
    }
    $match = Select-String -LiteralPath $envPath -Pattern '^INITIAL_ADMIN_USERNAME\s*=\s*(\S+)' -Encoding UTF8 |
        Select-Object -First 1
    if ($match) {
        return $match.Matches[0].Groups[1].Value
    }
    return 'admin'
}

function Test-QBankBackendReady {
    param($Response)

    if ($null -eq $Response -or $Response.StatusCode -ne 200) {
        return $false
    }
    try {
        $payload = $Response.Content | ConvertFrom-Json
        return (
            $null -ne $payload.code -and
            $payload.code -eq 0 -and
            $payload.data.database -eq 'ok' -and
            $payload.data.status -eq 'ready'
        )
    } catch {
        return $false
    }
}

function Test-QBankFrontendReady {
    param($Response)
    return ($null -ne $Response -and $Response.StatusCode -eq 200)
}

function Start-QBank {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [switch]$NoBrowser,
        [ValidateRange(0, 120)][int]$TimeoutSeconds = 45,
        [string]$AdminPassword,
        [switch]$NonInteractive
    )

    $paths = Get-QBankPaths -Root $Root
    if (Test-Path -LiteralPath $paths.StateFile) {
        throw "Project state already exists: $($paths.StateFile). Use stop.ps1 or inspect stale state."
    }
    Assert-QBankPortFree -Port 8000
    Assert-QBankPortFree -Port 3000
    # A fresh clone has no backend/.env; create it before any dependency work so the
    # first failure a newcomer sees is about their own password, not a stack trace.
    $null = Initialize-QBankEnvFile -BackendDir $paths.BackendDir -AdminPassword $AdminPassword -NonInteractive:$NonInteractive
    $adminUser = Get-QBankAdminUsername -BackendDir $paths.BackendDir
    $tools = Initialize-QBankEnvironment -Paths $paths

    foreach ($directory in @(
        (Join-Path $paths.BackendDir 'uploads'),
        (Join-Path $paths.BackendDir 'backups'),
        (Join-Path $paths.BackendDir 'data'),
        $paths.RunDir
    )) {
        New-Item -ItemType Directory -Path $directory -Force | Out-Null
    }

    $createdProcesses = @()
    $tempState = $null
    try {
        $backendProcess = Start-Process -FilePath $tools.Python `
            -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000', '--log-level', 'warning') `
            -WorkingDirectory $paths.BackendDir -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $paths.RunDir 'backend.out.log') `
            -RedirectStandardError (Join-Path $paths.RunDir 'backend.err.log')
        $createdProcesses += $backendProcess
        $backendRecord = [pscustomobject]@{
            Pid = $backendProcess.Id
            Exe = $tools.Python
            StartTicks = $backendProcess.StartTime.ToUniversalTime().Ticks
        }

        $viteArgument = '"' + $paths.ViteJs + '"'
        $frontendProcess = Start-Process -FilePath $tools.Node `
            -ArgumentList @($viteArgument, '--host', '127.0.0.1', '--port', '3000', '--strictPort') `
            -WorkingDirectory $paths.FrontendDir -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $paths.RunDir 'frontend.out.log') `
            -RedirectStandardError (Join-Path $paths.RunDir 'frontend.err.log')
        $createdProcesses += $frontendProcess
        $frontendRecord = [pscustomobject]@{
            Pid = $frontendProcess.Id
            Exe = $tools.Node
            StartTicks = $frontendProcess.StartTime.ToUniversalTime().Ticks
        }

        $deadline = [datetime]::UtcNow.AddSeconds($TimeoutSeconds)
        while ($true) {
            if (-not (Test-QBankProcessIdentity -Record $backendRecord)) {
                throw 'Backend exited before it became ready; see .run/backend.err.log.'
            }
            if (-not (Test-QBankProcessIdentity -Record $frontendRecord)) {
                throw 'Frontend exited before it became ready; see .run/frontend.err.log.'
            }

            $backendResponse = $null
            $frontendResponse = $null
            try {
                $backendResponse = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/health' `
                    -UseBasicParsing -TimeoutSec 2
            } catch {}
            try {
                $frontendResponse = Invoke-WebRequest -Uri 'http://127.0.0.1:3000/' `
                    -UseBasicParsing -TimeoutSec 2
            } catch {}
            if ((Test-QBankBackendReady -Response $backendResponse) -and
                (Test-QBankFrontendReady -Response $frontendResponse)) {
                break
            }
            if ([datetime]::UtcNow -ge $deadline) {
                throw 'Services did not become ready before the timeout; see .run logs.'
            }
            Start-Sleep -Seconds 1
        }

        $state = [pscustomobject]@{
            Version = 1
            ProjectRoot = $paths.Root
            Backend = $backendRecord
            Frontend = $frontendRecord
        }
        $tempState = Join-Path $paths.RunDir ('services-' + [guid]::NewGuid().ToString('N') + '.tmp')
        $state | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $tempState -Encoding UTF8
        [System.IO.File]::Move($tempState, $paths.StateFile)
        $tempState = $null
    } catch {
        foreach ($created in $createdProcesses) {
            try {
                Stop-Process -InputObject $created -Force -ErrorAction Stop
            } catch {
                Write-Warning "A newly created process could not be stopped: $($_.Exception.Message)"
            }
        }
        if ($tempState -and (Test-Path -LiteralPath $tempState)) {
            Remove-Item -LiteralPath $tempState -Force
        }
        throw
    }

    Write-Host 'Backend ready at http://127.0.0.1:8000'
    Write-Host 'Frontend ready at http://127.0.0.1:3000'
    Write-Host "Sign in at http://127.0.0.1:3000/ as user '$adminUser' (password: the one you just set)."
    Write-Host "State: $($paths.StateFile)"
    if (-not $NoBrowser) {
        try {
            Start-Process 'http://127.0.0.1:3000/' | Out-Null
        } catch {
            Write-Warning 'Browser did not open. Use http://127.0.0.1:3000/ manually.'
        }
    }
}
