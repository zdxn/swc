# Launch the Southwest app without a console window
param(
    [string]$ProjectDir = "$PSScriptRoot"
)

$pythonw = Join-Path $ProjectDir ".venv/Scripts/pythonw.exe"
$app     = Join-Path $ProjectDir "app.py"

if (-not (Test-Path $pythonw)) {
    Write-Error "pythonw.exe not found at $pythonw. Create/activate the venv and install deps first."
    exit 1
}
if (-not (Test-Path $app)) {
    Write-Error "app.py not found at $app"
    exit 1
}

# Start detached/hidden so you can close this PowerShell window immediately
# Use python.exe instead of pythonw.exe for better error visibility during debugging
Start-Process -FilePath (Join-Path $ProjectDir ".venv/Scripts/python.exe") -ArgumentList "`"$app`" --minimized" -WorkingDirectory $ProjectDir -WindowStyle Hidden
