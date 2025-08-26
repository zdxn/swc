# start_and_seed.ps1
param(
    [string]$ProjectDir = "$PSScriptRoot"
)

# 1) Ensure venv and deps
Write-Host "Setting up virtual environment and dependencies..."
$venvPath = Join-Path $ProjectDir ".venv"
$venvPython = Join-Path $venvPath "Scripts\python.exe"
$venvActivate = Join-Path $venvPath "Scripts\Activate.ps1"

if (-not (Test-Path $venvPath)) {
    & python -m venv $venvPath
}

# Activate venv for this session
. $venvActivate

# Install dependencies and Playwright browsers
pip install -r (Join-Path $ProjectDir "requirements.txt")
playwright install

# 2) Build/append scheduled entries (convert provided timezones to LOCAL time)
Write-Host "Seeding scheduled_flights.json..."

$easternId  = "Eastern Standard Time"
$pacificId  = "Pacific Standard Time"
$mountainId = "Mountain Standard Time"
$localTz    = [System.TimeZoneInfo]::Local

function Convert-ToLocalString([datetime]$dt, [string]$srcTzId) {
    $localDt = [System.TimeZoneInfo]::ConvertTimeBySystemTimeZoneId($dt, $srcTzId, $localTz.Id)
    return $localDt.ToString("yyyy-MM-dd HH:mm")
}

# Provided entries
$entries = @(
    @{ conf="BGTXKM"; first="Zachary"; last="Dixon"; dt=[datetime]::ParseExact("08/25/2025 8:00 PM","MM/dd/yyyy h:mm tt",$null); tz=$easternId },
    @{ conf="BGS3MC"; first="Zachary"; last="Dixon"; dt=[datetime]::ParseExact("08/31/2025 1:00 PM","MM/dd/yyyy h:mm tt",$null); tz=$pacificId },
    @{ conf="BGTTQD"; first="Zachary"; last="Dixon"; dt=[datetime]::ParseExact("10/01/2025 9:00 PM","MM/dd/yyyy h:mm tt",$null); tz=$easternId },
    @{ conf="BGTF7G"; first="Zachary"; last="Dixon"; dt=[datetime]::ParseExact("10/04/2025 4:05 PM","MM/dd/yyyy h:mm tt",$null); tz=$mountainId }
)

# Load existing schedules if any
$dataFile = Join-Path $ProjectDir "scheduled_flights.json"
if (Test-Path $dataFile) {
    $existing = Get-Content $dataFile -Raw | ConvertFrom-Json
    if ($null -eq $existing) { $existing = @() }
} else {
    $existing = @()
}

# Ensure existing is an array (ConvertFrom-Json can return single object)
if ($existing -isnot [System.Collections.IEnumerable]) {
    $existing = @($existing)
}

foreach ($e in $entries) {
    $runAtLocal = Convert-ToLocalString -dt $e.dt -srcTzId $e.tz
    $item = [pscustomobject]@{
        id           = [guid]::NewGuid().ToString()
        first        = $e.first
        last         = $e.last
        confirmation = $e.conf.ToUpper()
        run_at       = $runAtLocal   # Stored as local time string "yyyy-MM-dd HH:mm"
        status       = "scheduled"
        last_result  = $null
    }
    $existing += $item
    Write-Host ("Added {0} for {1} {2} at local {3}" -f $item.confirmation, $item.first, $item.last, $item.run_at)
}

$existing | ConvertTo-Json -Depth 5 | Set-Content -Path $dataFile -Encoding UTF8

# 3) Launch the app
Write-Host "Starting app..."
& $venvPython (Join-Path $ProjectDir "app.py")