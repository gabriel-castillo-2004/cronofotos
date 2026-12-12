$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoRoot
$ParentRoot = Split-Path -Parent (Split-Path -Parent $RepoRoot)

function Resolve-Tool([string]$Name) {
    foreach ($candidate in @(
        (Join-Path $RepoRoot ".venv\Scripts\$Name.exe"),
        (Join-Path $ParentRoot ".venv\Scripts\$Name.exe")
    )) {
        if (Test-Path $candidate) { return $candidate }
    }
    return $Name
}

$Ruff = Resolve-Tool "ruff"
$Pytest = Resolve-Tool "pytest"

Write-Host "==> 1/4 Validando limite <= 350 lineas en src/photo_organizer/" -ForegroundColor Cyan
$oversized = Get-ChildItem -Path (Join-Path $RepoRoot "src\photo_organizer") -Recurse -Filter "*.py" | ForEach-Object {
    $count = (Get-Content $_.FullName | Measure-Object -Line).Lines
    if ($count -gt 350) {
        [PSCustomObject]@{ File = $_.FullName; Lines = $count }
    }
}
if ($oversized) {
    $oversized | Format-Table -AutoSize
    Write-Error "Se encontraron archivos en src/photo_organizer/ que exceden 350 lineas."
    exit 1
}

Write-Host "==> 2/4 ruff check src tests (incluyendo C901 <= 10)" -ForegroundColor Cyan
& $Ruff check src tests
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> 3/4 node --check sobre src/photo_organizer/static/*.js" -ForegroundColor Cyan
Get-ChildItem -Path (Join-Path $RepoRoot "src\photo_organizer\static") -Filter "*.js" | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "==> 4/4 pytest -q" -ForegroundColor Cyan
$env:PYTHONPATH = Join-Path $RepoRoot "src"
& $Pytest -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "CHECK OK: TODO EN VERDE" -ForegroundColor Green
