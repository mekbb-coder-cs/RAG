param(
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

if (-not (Test-Path ".env")) {
    Write-Error ".env file not found. Copy .env.example to .env and configure production secrets first."
}

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Error "Virtual environment not found at .venv. Run offline wheel installation first."
}

Write-Host "Starting MU Offline AI Document Assistant on http://${BindHost}:${Port} ..."
& $VenvPython -m uvicorn app.main:app --host $BindHost --port $Port
