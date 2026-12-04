[CmdletBinding()]
param(
    [switch]$SkipTests
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptsDir = $PSScriptRoot
$ProjectRoot = (Resolve-Path (Join-Path $ScriptsDir "..")).Path
$EngineDir = Join-Path $ProjectRoot "engine"
$SpecPath = Join-Path $EngineDir "launch_window_engine.spec"
$DistRoot = Join-Path $ProjectRoot "dist\SmartLaunchWindow"
$EngineDist = Join-Path $DistRoot "engine"

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) { throw "Python 3.8 venv not found: $VenvPython" }

$pyVer = (& $VenvPython --version) 2>&1
Write-Host "Using Python: $pyVer ($VenvPython)" -ForegroundColor Cyan
if ($pyVer -notmatch "3\.8\.") {
    throw "Win7 engine requires Python 3.8.x, got: $pyVer"
}

if (-not $SkipTests) {
    Write-Host "=== Running Launch Window CLI Unit & F4 Regression Tests ===" -ForegroundColor Cyan
    & $VenvPython -m pytest (Join-Path $EngineDir "tests") -v
    if ($LASTEXITCODE -ne 0) { throw "pytest failed with exit code $LASTEXITCODE" }
}

Write-Host "=== Building PyInstaller 5.13.2 onedir launch-window engine ===" -ForegroundColor Cyan
$pyWork = Join-Path $EngineDir "build"
$pyDist = Join-Path $EngineDir "dist"
if (Test-Path $pyWork) { Remove-Item $pyWork -Recurse -Force }
if (Test-Path $pyDist) { Remove-Item $pyDist -Recurse -Force }

& $VenvPython -m PyInstaller --noconfirm --clean --distpath $pyDist --workpath $pyWork $SpecPath
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed with exit code $LASTEXITCODE" }

$builtFolder = Join-Path $pyDist "smart-launch-window-engine"
if (-not (Test-Path (Join-Path $builtFolder "smart-launch-window-engine.exe"))) {
    throw "Missing smart-launch-window-engine.exe in $builtFolder"
}

if (Test-Path $EngineDist) { Remove-Item $EngineDist -Recurse -Force }
New-Item -ItemType Directory -Force -Path $EngineDist | Out-Null
Copy-Item (Join-Path $builtFolder "*") $EngineDist -Recurse -Force

$presetSrc = Join-Path $ProjectRoot "presets\F4"
$presetDst = Join-Path $DistRoot "presets\F4"
New-Item -ItemType Directory -Force -Path $presetDst | Out-Null
Copy-Item (Join-Path $presetSrc "*") $presetDst -Force

Write-Host "=== Running Frozen Smoke Test (No PYTHONPATH, Chinese CWD) ===" -ForegroundColor Cyan
$frozenExe = Join-Path $EngineDist "smart-launch-window-engine.exe"
$smokeCwd = Join-Path $env:TEMP ("smart_lw_" + [char]0x6d4b + [char]0x8bd5 + [char]0x4e2d + [char]0x6587 + [char]0x8def + [char]0x5f84)
$smokeOut = Join-Path $smokeCwd "out"
if (Test-Path $smokeCwd) { Remove-Item $smokeCwd -Recurse -Force }
New-Item -ItemType Directory -Force -Path $smokeOut | Out-Null

$prevPyPath = $env:PYTHONPATH
$prevPyHome = $env:PYTHONHOME
$env:PYTHONPATH = ""
$env:PYTHONHOME = ""
Push-Location $smokeCwd
try {
    function Invoke-Frozen {
        param([string]$Cmd, [hashtable]$PayloadObj)
        $reqPath = Join-Path $smokeCwd ("req_" + $Cmd + ".json")
        $json = @{ command = $Cmd; payload = $PayloadObj } | ConvertTo-Json -Depth 20 -Compress
        [System.IO.File]::WriteAllText($reqPath, $json, [System.Text.UTF8Encoding]::new($false))
        $lines = & $frozenExe --request-file $reqPath
        if ($LASTEXITCODE -ne 0) { throw "Frozen command '$Cmd' exited with code $LASTEXITCODE" }
        $resultLine = $lines | Where-Object { $_ -match '"type":\s*"result"' } | Select-Object -Last 1
        if (-not $resultLine) { throw "No result NDJSON line from frozen '$Cmd'" }
        $parsed = $resultLine | ConvertFrom-Json
        if (-not $parsed.ok) { throw "Frozen command '$Cmd' returned ok=false: $($parsed.error)" }
        return $parsed.data
    }

    $health = Invoke-Frozen "health" @{}
    if (-not $health.frozen) { throw "Expected health.frozen=true" }
    Write-Host "[SMOKE PASS] health (Python $($health.python_version), frozen=$($health.frozen))" -ForegroundColor Green

    $defs = Invoke-Frozen "defaults" @{}
    if (-not $defs.f4_preset) { throw "Expected defaults.f4_preset" }

    $lw = Invoke-Frozen "launch_window" @{
        orbit_history_csv = $defs.f4_preset.orbit_history_csv
        maneuver_strategy = $defs.f4_preset.maneuver_strategy
        launch_window_config = $defs.f4_preset.launch_window
        output_dir = $smokeOut
    }
    if ($lw.windows.Count -ne 4) { throw "Expected 4 F4 windows, got $($lw.windows.Count)" }
    Write-Host "[SMOKE PASS] launch_window (windows=$($lw.windows.Count), samples=$($lw.samples_count))" -ForegroundColor Green
}
finally {
    Pop-Location
    $env:PYTHONPATH = $prevPyPath
    $env:PYTHONHOME = $prevPyHome
    if (Test-Path $smokeCwd) { Remove-Item $smokeCwd -Recurse -Force -ErrorAction SilentlyContinue }
}

$totalBytes = (Get-ChildItem $EngineDist -Recurse -File | Measure-Object -Property Length -Sum).Sum
Write-Host ("=== Launch Window Engine Build Complete: {0:N1} MB in $EngineDist ===" -f ($totalBytes / 1MB)) -ForegroundColor Cyan
