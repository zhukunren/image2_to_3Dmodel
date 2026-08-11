[CmdletBinding()]
param(
    [ValidateSet("dev", "production", "compose")]
    [string]$Mode = "dev",
    [switch]$Worker
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $root

function Require-Command([string]$Name) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Required command '$Name' was not found on PATH."
    }
}

function Invoke-ProjectPython([string[]]$Arguments) {
    Require-Command "python"
    & python @Arguments
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

if ($Mode -eq "compose") {
    if ($Worker) {
        throw "-Worker cannot be combined with -Mode compose."
    }
    Require-Command "docker"
    # Validate interpolation first. Compose will fail closed when required
    # operator-managed variables such as DATABASE_URL are missing.
    & docker compose config --quiet
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    & docker compose up -d --build
    exit $LASTEXITCODE
}

if ($Mode -eq "dev") {
    if ([string]::IsNullOrWhiteSpace($env:ENVIRONMENT)) {
        $env:ENVIRONMENT = "development"
    }
    # The compatibility app remains available through npm run dev. The
    # canonical script starts the dependency-injected ASGI app instead.
    if ([string]::IsNullOrWhiteSpace($env:IMAGE2_APP_MODE)) {
        $env:IMAGE2_APP_MODE = "modular"
    }
    if ($Worker) {
        if ($env:IMAGE2_QUEUE_BACKEND -ne "redis") {
            throw "Development worker mode requires IMAGE2_QUEUE_BACKEND=redis."
        }
        Invoke-ProjectPython @("-m", "backend.workers.serve")
    } else {
        Invoke-ProjectPython @("-m", "backend.serve")
    }
    exit 0
}

# Production startup intentionally checks, but does not silently apply,
# migrations. Apply them explicitly with backend.db.migrate before release.
$env:ENVIRONMENT = "production"
Invoke-ProjectPython @("-m", "backend.db.migrate", "check")
if ($Worker) {
    Invoke-ProjectPython @("-m", "backend.workers.serve")
} else {
    Invoke-ProjectPython @("-m", "backend.serve")
}
