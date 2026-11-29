[CmdletBinding()]
param([switch]$SkipTests, [switch]$WithMaia)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Push-Location $root
try {
    $python = Join-Path $root '.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) { throw 'Run scripts\setup-windows.ps1 first.' }
    if (-not $SkipTests) {
        & $python -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw 'Tests failed.' }
    }

    $version = & $python -c "from mistake_scanner import __version__; print(__version__)"
    if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Could not determine the package version.' }
    $appName = 'SecondLookChess'
    $options = @('--noconfirm', '--clean', '--windowed', '--onedir', '--name', $appName, '--icon', 'src/mistake_scanner/assets/second-look.ico', '--paths', 'src', '--collect-data', 'mistake_scanner')
    if ($WithMaia) {
        & $python -c "import maia3,torch"
        if ($LASTEXITCODE -ne 0) { throw 'Run setup-windows.ps1 -WithMaia before building with Maia.' }
        $options += @('--collect-submodules', 'maia3', '--copy-metadata', 'maia3')
    }
    else {
        $options += @('--exclude-module', 'torch', '--exclude-module', 'maia3')
    }
    & $python -m PyInstaller @options src/mistake_scanner/__main__.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

    $buildFolder = "dist/$appName"
    Copy-Item README.md, THIRD_PARTY.md -Destination $buildFolder
    Copy-Item scripts/requirements-windows.lock -Destination $buildFolder
    & $python scripts/bundle-notices.py $buildFolder
    if ($LASTEXITCODE -ne 0) { throw 'Dependency notices could not be bundled.' }
    $folderName = "$appName-v$version"
    $folder = "dist/$folderName"
    if (Test-Path $folder) { Remove-Item $folder -Recurse -Force }
    Rename-Item -LiteralPath $buildFolder -NewName $folderName
    $archive = "dist/$folderName-windows-x64.zip"
    Compress-Archive -Path $folder -DestinationPath $archive -Force
    Get-FileHash $archive -Algorithm SHA256
}
finally {
    Pop-Location
}
