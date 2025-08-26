# Debug version of start_silent.ps1 that shows errors
param(
    [string]$ProjectDir = "$PSScriptRoot"
)

$python = Join-Path $ProjectDir ".venv/Scripts/python.exe"
$app    = Join-Path $ProjectDir "app.py"

if (-not (Test-Path $python)) {
    Write-Error "python.exe not found at $python. Create/activate the venv and install deps first."
    exit 1
}
if (-not (Test-Path $app)) {
    Write-Error "app.py not found at $app"
    exit 1
}

Write-Host "Starting app with: $python $app --minimized"
Write-Host "Working directory: $ProjectDir"

# Start with visible window to see any errors
& $python $app --minimized
