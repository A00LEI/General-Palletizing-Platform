$ErrorActionPreference = 'Stop'
$platformRoot = Split-Path -Parent $PSScriptRoot
$platformPython = Join-Path $platformRoot '.venv\Scripts\python.exe'
$env:PALLETIZING_PLATFORM_ROOT = $platformRoot
$env:PYTHONDONTWRITEBYTECODE = '1'
& $platformPython -B -m palletizing_algorithm --config (Join-Path $platformRoot 'configs\service.json')
exit $LASTEXITCODE
