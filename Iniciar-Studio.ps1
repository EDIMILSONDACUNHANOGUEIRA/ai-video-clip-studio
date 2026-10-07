param(
    [string]$ProjectName = "",
    [switch]$Build,
    [switch]$CheckOnly,
    [string]$VisualModels = "",
    [string]$ProfessionalRuntime = ""
)

$ErrorActionPreference = "Stop"
$studioPython = Join-Path $PSScriptRoot ".venv/Scripts/python.exe"
if (-not (Test-Path -LiteralPath $studioPython)) {
    Write-Error "Prepare o ambiente Python 3.12 conforme README.md antes de iniciar."
    exit 2
}
$studioArguments = @((Join-Path $PSScriptRoot "scripts/start_local.py"))
if ($ProjectName) { $studioArguments += @("--project-name", $ProjectName) }
if ($Build) { $studioArguments += "--build" }
if ($CheckOnly) { $studioArguments += "--check-only" }
if ($VisualModels) { $studioArguments += @("--visual-models", $VisualModels) }
if ($ProfessionalRuntime) { $studioArguments += @("--professional-runtime", $ProfessionalRuntime) }
& $studioPython @studioArguments
exit $LASTEXITCODE
