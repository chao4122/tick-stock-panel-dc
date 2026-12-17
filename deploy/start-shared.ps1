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
    # Keep the developer's existing environment and optional packages intact.
    $runtime = Join-Path $root 'backend/.uv/shared'
    $python = Join-Path $runtime 'Scripts/python.exe'
    $env:PYTHONPATH = @('tivelo-contracts','tivelo-data','tivelo-market-cn','tivelo-extensions') |
        ForEach-Object { Join-Path $root "packages/$_/src" } |
        Join-String -Separator ([IO.Path]::PathSeparator)
    if ($Update -or !(Test-Path -LiteralPath (Join-Path $runtime 'Lib/site-packages/uvicorn/__init__.py'))) {
        $oldEnv = $env:UV_PROJECT_ENVIRONMENT
        try {
            $env:UV_PROJECT_ENVIRONMENT = $runtime
            # Import first-party packages directly to avoid editable-build failures on managed PCs.
            uv sync --python 3.12 --frozen --no-dev --no-install-project `
                --no-install-package tivelo-contracts --no-install-package tivelo-extensions `
                --no-install-package tivelo-data --no-install-package tivelo-market-cn
            if ($LASTEXITCODE) { throw 'Backend install failed' }
        } finally {
            $env:UV_PROJECT_ENVIRONMENT = $oldEnv
        }
    }
    $env:TSP_CLOUD_PASSWORD = Read-Host 'Cloud password' -MaskInput
    if (!$env:TSP_CLOUD_PASSWORD) { throw 'Cloud password required' }
    & $python -m uvicorn app.main:app --host 127.0.0.1 --port 3018 --no-access-log
    if ($LASTEXITCODE) { throw 'Shared client exited with an error' }
} finally {
    Remove-Item -LiteralPath Env:TSP_CLOUD_PASSWORD -ErrorAction SilentlyContinue
    Pop-Location
}
