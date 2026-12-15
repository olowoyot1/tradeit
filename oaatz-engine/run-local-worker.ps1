$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$envFile = Join-Path $PSScriptRoot ".env.local"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $PSScriptRoot ".env.local.example") $envFile
    Write-Host "Created .env.local. Add your Neon DATABASE_URL to that file, then run this script again."
    notepad $envFile
    exit 1
}

if (-not (Test-Path (Join-Path $PSScriptRoot ".venv\Scripts\python.exe"))) {
    python -m venv .venv
}
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
& $python -m pip install --upgrade pip
& $python -m pip install -e .

Get-Content $envFile | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $parts = $line -split "=", 2
        $key = $parts[0].Trim()
        $value = $parts[1].Trim().Trim('"').Trim("'")
        [Environment]::SetEnvironmentVariable($key, $value, "Process")
    }
}

if (-not $env:DATABASE_URL -or $env:DATABASE_URL -like "*USER:PASSWORD@HOST*") {
    throw "Set your actual Neon DATABASE_URL in oaatz-engine/.env.local. Do not paste it into chat."
}
if ($env:HYPERLIQUID_BASE_URL -notlike "https://api.hyperliquid-testnet.xyz*") {
    throw "Safety stop: this worker only supports the Hyperliquid testnet endpoint."
}

Write-Host "Starting OAATZ testnet market scanner. Keep this window open while testing. Press Ctrl+C to stop."
& $python -m app.market_worker
