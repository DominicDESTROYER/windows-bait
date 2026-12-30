[CmdletBinding()]
param(
    [ValidateSet('PyInstaller', 'Portable')]
    [string] $Variant = 'PyInstaller',
    [switch] $Offline
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'

function Invoke-BytePython {
    & $Python @args
    if ($LASTEXITCODE -ne 0) { throw "Python failed with exit code $LASTEXITCODE." }
}

Push-Location $Root
try {
    if (-not (Test-Path -LiteralPath $Python)) { throw 'Create the Python 3.12 x64 .venv first. See README.md.' }
    Invoke-BytePython -c "import sys; assert sys.platform=='win32' and sys.version_info[:2]==(3,12) and sys.maxsize>2**32"
    Invoke-BytePython -m pytest -q
    if ($Variant -eq 'Portable') {
        if ($Offline) { Invoke-BytePython scripts\portable.py --offline }
        else { Invoke-BytePython scripts\portable.py }
        $Zip = 'dist\ByteAssistant-win-x64.zip'
        $PackageArgs = @('scripts\msi.py', '--portable')
    } else {
        if ($Offline) { Invoke-BytePython scripts\freeze.py --offline }
        else { Invoke-BytePython scripts\freeze.py }
        $Zip = 'dist\ByteAssistant-PyInstaller-x64.zip'
        $PackageArgs = @('scripts\msi.py')
    }
    Invoke-BytePython scripts\verify_release.py --variant $Variant
    Invoke-BytePython @PackageArgs
    Get-FileHash -Algorithm SHA256 -Path $Zip,'dist\ByteAssistant-Setup-x64.msi'
}
finally {
    Pop-Location
}
