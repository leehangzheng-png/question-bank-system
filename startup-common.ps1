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

# PowerShell 5.1 reads .ps1 files as ANSI unless they carry a BOM, so every
# launcher script in this repository must stay ASCII-only. User-facing Chinese
# text belongs in start.bat (chcp 65001) and in README/使用手册.

function New-QBankSecretKey {
    # 48 random bytes mapped onto an ASCII alphabet that needs no dotenv quoting.
    $alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789_-'
    $bytes = New-Object byte[] 48
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $chars = New-Object System.Text.StringBuilder
    foreach ($value in $bytes) {
        [void]$chars.Append($alphabet[$value % $alphabet.Length])
    }
    return $chars.ToString()
}

function Assert-QBankAdminPassword {
    param([Parameter(Mandatory = $true)][string]$Password)

    if ($Password.Length -lt 16) {
        throw 'Admin password must be at least 16 characters.'
    }
    if ([System.Text.Encoding]::UTF8.GetByteCount($Password) -gt 72) {
        throw 'Admin password must not exceed 72 bytes.'
    }
    if ($Password -match '[^\x20-\x7E]') {
        throw 'Admin password must be ASCII: backend/.env has to stay pure ASCII, otherwise the rate limiter decodes it with the OS code page and startup fails.'
    }
    $weak = @('password', 'password123456', 'admin123456', '1234567890123456', 'changeme12345678')
    if ($weak -contains $Password.ToLowerInvariant()) {
        throw 'Admin password is a well-known weak value; pick something else.'
    }
}

function Set-QBankEnvValue {
    param(
        [Parameter(Mandatory = $true)][string]$Text,
        [Parameter(Mandatory = $true)][string]$Key,
        [Parameter(Mandatory = $true)][string]$Value
    )

    $pattern = '(?m)^[#\s]*' + [regex]::Escape($Key) + '=.*$'
    $replacement = $Key + '=' + $Value
    if ([regex]::IsMatch($Text, $pattern)) {
        return [regex]::Replace($Text, $pattern, $replacement, 1)
    }
    return $Text.TrimEnd() + "`r`n" + $replacement + "`r`n"
}

function Initialize-QBankEnvFile {
    <#
    .SYNOPSIS
    Create backend/.env on first run so that a fresh clone can start without manual editing.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$BackendDir,
        [string]$AdminPassword,
        [switch]$NonInteractive
    )

    $envPath = Join-Path $BackendDir '.env'
    $examplePath = Join-Path $BackendDir '.env.example'
    if (Test-Path -LiteralPath $envPath -PathType Leaf) {
        return [pscustomobject]@{ Created = $false; EnvPath = $envPath }
    }
    if (-not (Test-Path -LiteralPath $examplePath -PathType Leaf)) {
        throw "Missing config template: $examplePath (backend/.env.example must exist)."
    }

    $password = $AdminPassword
    if (-not $password -and $env:INITIAL_ADMIN_PASSWORD) {
        $password = $env:INITIAL_ADMIN_PASSWORD
    }
    if ($password) {
        Assert-QBankAdminPassword -Password $password
    } else {
        if ($NonInteractive) {
            throw 'First start needs an admin password: pass -AdminPassword "at least 16 chars" or set INITIAL_ADMIN_PASSWORD first.'
        }
        Write-Host ''
        Write-Host '============================================================'
        Write-Host '  FIRST START - SET THE ADMIN PASSWORD'
        Write-Host '  Type it once below. It is hashed into the database and is'
        Write-Host '  never echoed back; you will use it to sign in as "admin".'
        Write-Host '============================================================'
        Write-Host ''
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            $secure = Read-Host -AsSecureString 'Admin password (>=16 ASCII chars)'
            $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
            try {
                $candidate = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
            } finally {
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
            if ([string]::IsNullOrEmpty($candidate)) {
                Write-Warning 'Password must not be empty.'
                continue
            }
            try {
                Assert-QBankAdminPassword -Password $candidate
                $password = $candidate
                break
            } catch {
                Write-Warning $_.Exception.Message
            }
        }
        if (-not $password) {
            throw 'No admin password set: three attempts failed the requirements.'
        }
    }

    $text = Get-Content -LiteralPath $examplePath -Raw -Encoding UTF8
    $text = Set-QBankEnvValue -Text $text -Key 'SECRET_KEY' -Value (New-QBankSecretKey)
    $text = Set-QBankEnvValue -Text $text -Key 'INITIAL_ADMIN_PASSWORD' -Value $password

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($envPath, $text, $utf8NoBom)
    Write-Host 'Created backend/.env (SECRET_KEY generated, admin password written, neither is echoed).'
    Write-Host 'After signing in, delete INITIAL_ADMIN_PASSWORD from backend/.env.'
    return [pscustomobject]@{ Created = $true; EnvPath = $envPath }
}
