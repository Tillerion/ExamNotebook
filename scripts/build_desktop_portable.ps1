[CmdletBinding()]
param([string]$OutputDir, [switch]$SkipFrontend, [string]$NugetSource)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    if (!$OutputDir) { $OutputDir = Join-Path $root ('dist\ExamNotebook-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
    $dest = [IO.Path]::GetFullPath($OutputDir)
    if (Test-Path -LiteralPath $dest) { throw "Output already exists. Choose a new directory: $dest" }
    $py = Join-Path $root '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $py)) { throw 'Prepare .venv with Python 3.12.14 and backend/requirements.txt first.' }
    $base = uv python find --system --managed-python 3.12.14
    if ($LASTEXITCODE) { throw 'Run uv python install 3.12.14 first.' }
    $node = (Get-Command node.exe).Source
    if (!$SkipFrontend) {
        if (!(Test-Path -LiteralPath 'frontend\node_modules\.bin\vite.cmd')) {
            npm.cmd --prefix frontend ci
            if ($LASTEXITCODE) { throw 'npm ci failed' }
        }
        npm.cmd --prefix frontend run build
        if ($LASTEXITCODE) { throw 'Frontend build failed' }
    }
    if (!(Test-Path -LiteralPath 'frontend\dist\index.html')) { throw 'Missing frontend/dist' }
    $restore = @()
    if ($NugetSource) { $restore = @('--source', $NugetSource) }
    dotnet publish desktop/ExamNotebook.csproj -c Release -r win-x64 --self-contained true -p:DebugType=None -o $dest @restore
    if ($LASTEXITCODE) { throw 'Desktop publish failed' }
    & $py -I -B desktop/package_runtime.py $dest (Split-Path -Parent $base) $node
    if ($LASTEXITCODE) { throw 'Portable runtime assembly failed' }
    & (Join-Path $dest 'runtime\python\python.exe') -I -B -X utf8 desktop/tests/check_runtime.py $dest
    if ($LASTEXITCODE) { throw 'Portable runtime validation failed' }
    # The sandbox worker is launched with -I and writes caches despite the parent's -B.
    $runtime = (Resolve-Path -LiteralPath (Join-Path $dest 'runtime\python')).Path
    $caches = Get-ChildItem -LiteralPath $runtime -Recurse -Directory -Filter __pycache__
    foreach ($cache in $caches) {
        if (!$cache.FullName.StartsWith($runtime + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Unexpected cache path'
        }
        Get-ChildItem -LiteralPath $cache.FullName -File -Filter '*.pyc' | ForEach-Object {
            Remove-Item -LiteralPath $_.FullName
        }
        [IO.Directory]::Delete($cache.FullName)
    }
    Write-Host "Portable build: $dest"
} finally { Pop-Location }
