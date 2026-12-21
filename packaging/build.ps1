[CmdletBinding()]
param(
    [string]$CompilerPath = '',
    [switch]$PortableOnly
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $project
try {
    $env:UV_CACHE_DIR = Join-Path $project '.uv-cache'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $project '.uv-python'
    $version = & uv run --locked --offline --group packaging python -c 'from importlib.metadata import version; print(version("dnotes"))'
    if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+(?:rc\d+)?$') {
        throw 'Unable to read the Dnotes version from the locked environment.'
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmssfff'
    $build = Join-Path $project "build\$stamp"
    $output = Join-Path $project "dist\$version-$stamp"
    $null = New-Item -ItemType Directory -Path $build,$output
    & uv run --locked --offline --group packaging pyinstaller --workpath (Join-Path $build 'work') --distpath (Join-Path $build 'app') (Join-Path $PSScriptRoot 'dnotes.spec')
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller exited with code $LASTEXITCODE." }
    $payload = Join-Path $build 'app\Dnotes'
    $runtime = Start-Process -FilePath (Join-Path $payload 'Dnotes.exe') -ArgumentList '--verify-runtime' -PassThru -Wait -WindowStyle Hidden
    if ($runtime.ExitCode -ne 0) { throw "Frozen Qt/OCR runtime verification failed: $($runtime.ExitCode)." }
    $legal = Join-Path $payload 'licenses'
    $null = New-Item -ItemType Directory -Path $legal
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'THIRD_PARTY.md') -Destination $legal
    Copy-Item -LiteralPath (Join-Path $project 'docs\USER_GUIDE.md') -Destination $payload
    foreach ($license in @('Apache-2.0.txt', 'GPL-3.0-only.txt', 'LGPL-3.0-only.txt')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot "licenses\$license") -Destination $legal
    }
    & uv run --locked --offline --group packaging python (Join-Path $PSScriptRoot 'collect_notices.py') $legal
    if ($LASTEXITCODE -ne 0) { throw "License collection exited with code $LASTEXITCODE." }

    $portable = Join-Path $build 'portable'
    $null = New-Item -ItemType Directory -Path $portable
    Copy-Item -LiteralPath $payload -Destination $portable -Recurse
    $portableApp = Join-Path $portable 'Dnotes'
    $null = New-Item -ItemType File -Path (Join-Path $portableApp 'portable.flag')
    $zip = Join-Path $output "Dnotes-$version-windows-x64-portable.zip"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($portableApp, $zip, 'Optimal', $true)

    if (-not $PortableOnly) {
        if (-not $CompilerPath) {
            $CompilerPath = Join-Path $project '.packaging-tools\Inno Setup 6\ISCC.exe'
        }
        if (-not (Test-Path -LiteralPath $CompilerPath -PathType Leaf)) {
            throw "Portable package created at $zip. Inno Setup compiler not found at $CompilerPath."
        }
        & $CompilerPath '/Q' "/DSourceDir=$payload" "/DOutputPath=$output" "/DReleaseVersion=$version" (Join-Path $PSScriptRoot 'installer.iss')
        if ($LASTEXITCODE -ne 0) { throw "ISCC exited with code $LASTEXITCODE." }
        $installer = Join-Path $output "Dnotes-$version-windows-x64-setup.exe"
        $appInfo = (Get-Item -LiteralPath (Join-Path $payload 'Dnotes.exe')).VersionInfo
        $setupInfo = (Get-Item -LiteralPath $installer).VersionInfo
        if ($setupInfo.ProductVersion.Trim() -ne $version -or $appInfo.ProductVersion -ne $version -or
            $setupInfo.ProductVersionRaw -ne $appInfo.ProductVersionRaw) {
            throw 'Installer and application version mismatch.'
        }
    }

    $artifacts = @(Get-ChildItem -LiteralPath $output -File)
    $hashLines = foreach ($artifact in $artifacts) {
        $hash = (Get-FileHash -LiteralPath $artifact.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$hash  $($artifact.Name)"
    }
    $hashLines | Set-Content -LiteralPath (Join-Path $output 'SHA256SUMS.txt') -Encoding utf8
    $artifacts | Select-Object FullName,Length
} finally {
    Pop-Location
}
