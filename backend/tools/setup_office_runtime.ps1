param([string]$PackagePath = '')
$ErrorActionPreference = 'Stop'
$backendRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$runtimeBase = Join-Path $backendRoot '.runtime'
$destination = Join-Path $runtimeBase 'office'
$engine = Join-Path $destination 'LibreOffice/program/soffice.com'
$expectedVersion = 'LibreOffice 26.8.2.2 '
$packageHash = 'ff4b911403b67ee9e6249f820f9782c44bb32c94fdaa45b0da53a8e419e5307a'
$extractorHash = '5b4e187e74b184ad3a63ccf06c3d17dae2b8c4b6c298a996dbd51a9f6db29d21'
if (Test-Path -LiteralPath $engine) {
    $version = (& $engine --version | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $version.StartsWith($expectedVersion)) {
        throw 'Existing engine version differs; retain it and choose a separate runtime directory.'
    }
    Write-Output "$version - isolated runtime ready."
    exit 0
}
if (Test-Path -LiteralPath $destination) { throw 'Office runtime directory already exists; no files overwritten.' }
$downloads = Join-Path $runtimeBase 'downloads'
New-Item -ItemType Directory -Force -Path $downloads | Out-Null
if (-not $PackagePath) {
    $PackagePath = Join-Path $downloads 'LibreOffice_26.8.2_Win_x86-64.msi'
    if (-not (Test-Path -LiteralPath $PackagePath)) {
        Invoke-WebRequest -UseBasicParsing -Uri 'https://download.documentfoundation.org/libreoffice/stable/26.8.2/win/x86_64/LibreOffice_26.8.2_Win_x86-64.msi' -OutFile $PackagePath
    }
}
$PackagePath = (Resolve-Path -LiteralPath $PackagePath).Path
if ((Get-FileHash -LiteralPath $PackagePath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $packageHash) {
    throw 'LibreOffice package checksum mismatch.'
}
$extractorZip = Join-Path $downloads 'lessmsi-v2.12.9.zip'
if (-not (Test-Path -LiteralPath $extractorZip)) {
    Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/activescott/lessmsi/releases/download/v2.12.9/lessmsi-v2.12.9.zip' -OutFile $extractorZip
}
if ((Get-FileHash -LiteralPath $extractorZip -Algorithm SHA256).Hash.ToLowerInvariant() -ne $extractorHash) {
    throw 'MSI extractor checksum mismatch.'
}
$extractor = Join-Path $runtimeBase 'tools/lessmsi-v2.12.9'
if (-not (Test-Path -LiteralPath $extractor)) { Expand-Archive -LiteralPath $extractorZip -DestinationPath $extractor }
$staging = Join-Path $runtimeBase ('office-stage-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $staging | Out-Null
& (Join-Path $extractor 'lessmsi.exe') x $PackagePath ($staging + '\') | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'MSI extraction failed; staging retained for inspection.' }
$extracted = Join-Path $staging 'SourceDir/LibreOffice'
$version = (& (Join-Path $extracted 'program/soffice.com') --version | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or -not $version.StartsWith($expectedVersion)) { throw 'Extracted engine verification failed.' }
# Verify both absolute move endpoints before moving this one owned directory.
$sourceAbsolute = (Resolve-Path -LiteralPath $extracted).Path
$targetAbsolute = [IO.Path]::GetFullPath((Join-Path $destination 'LibreOffice'))
$runtimeAbsolute = [IO.Path]::GetFullPath($runtimeBase) + [IO.Path]::DirectorySeparatorChar
if (-not $sourceAbsolute.StartsWith($runtimeAbsolute,[StringComparison]::OrdinalIgnoreCase) -or
    -not $targetAbsolute.StartsWith($runtimeAbsolute,[StringComparison]::OrdinalIgnoreCase)) { throw 'Unexpected runtime paths.' }
New-Item -ItemType Directory -Path $destination | Out-Null
Move-Item -LiteralPath $sourceAbsolute -Destination $targetAbsolute
@{version=$version;package_sha256=$packageHash;extractor_sha256=$extractorHash} |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $destination 'setup-manifest.json') -Encoding UTF8
Write-Output "$version - isolated runtime ready; system installation unchanged."
