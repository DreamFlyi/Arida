$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    uv sync --frozen --group dev
    if ($LASTEXITCODE -ne 0) { throw 'Dependency install failed' }
    npm ci
    if ($LASTEXITCODE -ne 0) { throw 'Agent dependency install failed' }
    npm run build
    if ($LASTEXITCODE -ne 0) { throw 'Agent build failed' }
    uv run pyinstaller --noconfirm --clean --onedir --name arida --paths src --collect-all arida --collect-all frida --collect-all zeroconf --copy-metadata arida-mcp --copy-metadata frida --copy-metadata mcp scripts/entry.py
    if ($LASTEXITCODE -ne 0) { throw 'Windows package build failed' }
    uv run python scripts/package_assets.py
    if ($LASTEXITCODE -ne 0) { throw 'Packaging documentation failed' }
    Write-Output "Built: $(Join-Path (Get-Location) 'dist/arida/arida.exe')"
} finally {
    Pop-Location
}
