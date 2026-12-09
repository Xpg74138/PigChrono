param(
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$BundleDir = 'build/desktop/dist/PigChrono',
    [string]$OutputDir = 'release-assets'
)

$ErrorActionPreference = 'Stop'
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid application version' }
$root = Split-Path $PSScriptRoot -Parent
$compiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
if (!(Test-Path $compiler)) { throw 'Inno Setup compiler is missing' }
$bundle = (Resolve-Path (Join-Path $root $BundleDir)).Path
$webengine = Get-ChildItem -Path $bundle -Filter 'QtWebEngineProcess.exe' -Recurse
if (!$webengine) { throw 'QtWebEngine browser runtime is missing' }
$assets = [System.IO.Path]::GetFullPath((Join-Path $root $OutputDir))
New-Item -ItemType Directory -Force $assets | Out-Null
& $compiler "/DAppVersion=$Version" "/DBundleDir=$bundle" "/O$assets" (Join-Path $root 'packaging/windows.iss')
if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed' }
$installer = Join-Path $assets "PigChrono-$Version-Windows-x64-Setup.exe"
if (!(Test-Path $installer)) { throw 'Installer output is missing' }

# Test the installed application, not merely the unpackaged development runtime.
# Smoke checks QtWebEngine and local host assets without camera/auth/model requests.
$install = Join-Path ([System.IO.Path]::GetTempPath()) ('pigchrono-installed-' + [guid]::NewGuid().ToString('N'))
$process = Start-Process $installer -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', ('/DIR="' + $install + '"')) -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "Installation failed: $($process.ExitCode)" }
& python (Join-Path $root 'scripts/smoke_desktop.py') --program (Join-Path $install 'PigChrono.exe')
if ($LASTEXITCODE -ne 0) { throw 'Installed application or gaze backend check failed' }
Write-Output "Installer: $installer"
