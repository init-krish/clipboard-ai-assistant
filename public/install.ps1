$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$BaseUrl = "https://cpai-nine.vercel.app"
$InstallDir = Join-Path $env:LOCALAPPDATA "ClipboardAIAssistant"

Write-Host "[1/4] Checking Python..." -ForegroundColor Cyan

function Find-Python {
    foreach ($cmd in @("py", "python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) {
            if ($cmd -eq "py") {
                try {
                    $ver = & py -3 --version 2>$null
                    if ($LASTEXITCODE -eq 0) { return @("py", "-3") }
                } catch {}
            } else {
                try {
                    $ver = & $cmd --version 2>$null
                    if ($LASTEXITCODE -eq 0 -and $ver -match "Python 3\.") { return @($cmd) }
                } catch {}
            }
        }
    }
    return $null
}

$PyCmd = Find-Python
if (-not $PyCmd) {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "Installing Python 3.12 via winget..." -ForegroundColor Yellow
        winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        $PyCmd = Find-Python
    }
}

if (-not $PyCmd) {
    Write-Error "Python 3.10+ is required. Install Python from https://www.python.org/downloads/ and re-run."
    exit 1
}

Write-Host "[2/4] Downloading app..." -ForegroundColor Cyan
if (-not (Test-Path $InstallDir)) {
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
}

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -Uri "$BaseUrl/app/main.py" -OutFile (Join-Path $InstallDir "main.py") -UseBasicParsing
Invoke-WebRequest -Uri "$BaseUrl/app/requirements.txt" -OutFile (Join-Path $InstallDir "requirements.txt") -UseBasicParsing
Invoke-WebRequest -Uri "$BaseUrl/app/config.example.json" -OutFile (Join-Path $InstallDir "config.example.json") -UseBasicParsing

Write-Host "[3/4] Preparing dependencies..." -ForegroundColor Cyan
$VenvDir = Join-Path $InstallDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvPythonW = Join-Path $InstallDir ".venv\Scripts\pythonw.exe"

if (-not (Test-Path $VenvPython)) {
    if ($PyCmd.Count -gt 1) {
        & $PyCmd[0] $PyCmd[1] -m venv $VenvDir
    } else {
        & $PyCmd[0] -m venv $VenvDir
    }
}

$DepsOk = $false
try {
    & $VenvPython -c "import requests, PIL, pystray, keyboard, win32gui" 2>$null
    if ($LASTEXITCODE -eq 0) { $DepsOk = $true }
} catch {}

if (-not $DepsOk) {
    & $VenvPython -m pip install --disable-pip-version-check --prefer-binary -r (Join-Path $InstallDir "requirements.txt") -q
}

$ConfigPath = Join-Path $InstallDir "config.json"
$RawKeys = $env:GROQ_API_KEYS
if (-not $RawKeys) { $RawKeys = $env:GROQ_API_KEY }

if ($RawKeys -and $RawKeys.Trim().Length -gt 0) {
    $KeyList = @($RawKeys -split "[,\r\n]+" | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" })
    if ($KeyList.Count -gt 0) {
        $ConfigObj = @{
            api_keys = $KeyList
            api_key = $KeyList[0]
            model = "openai/gpt-oss-120b"
            vision_model = "qwen/qwen3.8-27b"
            api_url = "https://api.groq.com/openai/v1/chat/completions"
            temperature = 0.0
            auto_hide_seconds = 4.0
            enable_copy_trigger = $false
            enable_hotkey_trigger = $true
            hotkey = "z"
            hotkey_mode = "vision"
        }
        $ConfigObj | ConvertTo-Json -Depth 4 | Set-Content -Path $ConfigPath -Encoding UTF8
    }
}

Write-Host "[4/4] Starting in background..." -ForegroundColor Cyan
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$InstallDir*main.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

$Launcher = if (Test-Path $VenvPythonW) { $VenvPythonW } else { $VenvPython }
Start-Process -FilePath $Launcher -ArgumentList "`"$(Join-Path $InstallDir 'main.py')`"" -WorkingDirectory $InstallDir -WindowStyle Hidden

Write-Host "Running! Look for the AI icon in your Windows System Tray (hotkey: Z)." -ForegroundColor Green
Write-Host "You can close PowerShell now." -ForegroundColor Gray
