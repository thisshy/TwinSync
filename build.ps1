$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -3 -m venv .venv
    } else {
        python -m venv .venv
    }
    if ($LASTEXITCODE) { throw 'Cannot create a virtual environment' }
}
function Invoke-BuildPython {
    & $python @args
    if ($LASTEXITCODE) { throw 'Python command failed' }
}
Invoke-BuildPython -c 'import sys; sys.exit(sys.version_info < (3,12))'
Invoke-BuildPython -m pip install -r requirements.txt
Invoke-BuildPython src\icon.py
$work = Join-Path $PSScriptRoot 'build'
$dist = Join-Path $PSScriptRoot 'dist'
$icon = Join-Path $PSScriptRoot 'src\app.ico'
$flags = @('-m','PyInstaller','--noconfirm','--clean','--workpath',$work,'--specpath',$work,'--distpath',$dist)
Invoke-BuildPython @flags --name TwinSyncWorker --console --onefile src\worker.py
Invoke-BuildPython @flags --name TwinSyncUI --windowed --onedir --add-data "$PSScriptRoot\src\uu_automation.ps1;." --icon $icon src\main.py
$release = Join-Path $dist ('TwinSync-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $release | Out-Null
Copy-Item -LiteralPath "$dist\TwinSyncUI" -Destination "$release\app" -Recurse
Rename-Item -LiteralPath "$release\app\TwinSyncUI.exe" -NewName 'TwinSync.exe'
Copy-Item -LiteralPath "$dist\TwinSyncWorker.exe",$icon -Destination "$release\app"
Copy-Item -LiteralPath 'config.example.json','README.md','LICENSE' -Destination $release
Copy-Item -LiteralPath 'docs' -Destination $release -Recurse
Write-Output "Ready: $release\app\TwinSync.exe"
