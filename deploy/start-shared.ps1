# Run from PowerShell 7. The cloud password stays in the child process environment.
param([Parameter(Mandatory=$true)][string]$CloudUrl, [switch]$Update)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Push-Location $root
try {
    if ($Update) {
        if ((git branch --show-current) -ne 'codex/v1.4-cloud') { throw 'Expected codex/v1.4-cloud' }
        $remote = if ((git remote) -contains 'personal') { 'personal' } else { 'origin' }
        git pull --ff-only $remote codex/v1.4-cloud
        if ($LASTEXITCODE) { throw 'Git update failed' }
    }
    if ($Update -or !(Test-Path -LiteralPath 'frontend/dist/index.html')) {
        Push-Location frontend
        try {
            pnpm install --frozen-lockfile
            if ($LASTEXITCODE) { throw 'Frontend install failed' }
            pnpm exec vite build
            if ($LASTEXITCODE) { throw 'Frontend build failed' }
        } finally { Pop-Location }
    }
    $env:TSP_SHARED = '1'
    $env:TSP_CLOUD_URL = $CloudUrl
    $env:HOST = '127.0.0.1'
    $env:PORT = '3018'
    $env:DATA_DIR = Join-Path $root 'data'
    $env:PYTHONUTF8 = '1'
    Set-Location backend
    if ($Update -or !(Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
        uv sync --frozen --no-dev
        if ($LASTEXITCODE) { throw 'Backend install failed' }
    }
    $env:TSP_CLOUD_PASSWORD = Read-Host 'Cloud password' -MaskInput
    if (!$env:TSP_CLOUD_PASSWORD) { throw 'Cloud password required' }
    & .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 3018 --no-access-log
    if ($LASTEXITCODE) { throw 'Shared client exited with an error' }
} finally {
    Remove-Item -LiteralPath Env:TSP_CLOUD_PASSWORD -ErrorAction SilentlyContinue
    Pop-Location
}
