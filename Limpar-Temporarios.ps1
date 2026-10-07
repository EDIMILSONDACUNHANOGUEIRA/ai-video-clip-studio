param(
    [string]$ProjectName = "",
    [string]$Plan = "",
    [switch]$Apply
)
$ErrorActionPreference = "Stop"
$studioPython = Join-Path $PSScriptRoot ".venv/Scripts/python.exe"
if (-not (Test-Path -LiteralPath $studioPython)) {
    Write-Error "Prepare o ambiente Python conforme README.md antes da manutenção."
    exit 2
}
$studioArguments = @((Join-Path $PSScriptRoot "scripts/cleanup_local.py"))
if ($ProjectName) { $studioArguments += @("--project-name", $ProjectName) }
if ($Plan) { $studioArguments += @("--plan", $Plan) }
if ($Apply) { $studioArguments += "--apply" }
& $studioPython @studioArguments
exit $LASTEXITCODE
