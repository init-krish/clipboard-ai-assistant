$ErrorActionPreference = "Stop"

$RepoZipUrl = "https://github.com/init-krish/clipboard-ai-assistant/archive/refs/heads/main.zip"
$InstallDir = Join-Path $env:LOCALAPPDATA "ClipboardAIAssistant"
$ZipPath = Join-Path $env:TEMP "clipboard-ai-assistant.zip"
$ExtractTemp = Join-Path $env:TEMP "clipboard-ai-assistant-extract"

Write-Host "Installing Clipboard AI Assistant to $InstallDir ..." -ForegroundColor Cyan

# Ensure Python 3 is available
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
        Write-Host "Python 3 not found. Installing Python 3.12 via winget..." -ForegroundColor Yellow
        winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        $PyCmd = Find-Python
    }
}

if (-not $PyCmd) {
    Write-Error "Python 3.10+ is required. Install Python from https://www.python.org/downloads/ and re-run."
    exit 1
}

# Download latest release zip
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -Uri $RepoZipUrl -OutFile $ZipPath -UseBasicParsing

if (Test-Path $ExtractTemp) { Remove-Item -Recurse -Force $ExtractTemp }
Expand-Archive -Path $ZipPath -DestinationPath $ExtractTemp -Force
$ExtractedRoot = Get-ChildItem -Path $ExtractTemp -Directory | Select-Object -First 1

if (-not (Test-Path $InstallDir)) {
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
}

# Preserve existing config.json if present
Copy-Item -Path (Join-Path $ExtractedRoot.FullName "main.py") -Destination (Join-Path $InstallDir "main.py") -Force
Copy-Item -Path (Join-Path $ExtractedRoot.FullName "requirements.txt") -Destination (Join-Path $InstallDir "requirements.txt") -Force
Copy-Item -Path (Join-Path $ExtractedRoot.FullName "config.example.json") -Destination (Join-Path $InstallDir "config.example.json") -Force

Remove-Item -Force $ZipPath -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force $ExtractTemp -ErrorAction SilentlyContinue

# Create virtual environment and install dependencies
$VenvDir = Join-Path $InstallDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvPythonW = Join-Path $VenvDir "Scripts\pythonw.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating Python virtual environment..." -ForegroundColor Cyan
    if ($PyCmd.Count -gt 1) {
        & $PyCmd[0] $PyCmd[1] -m venv $VenvDir
    } else {
        & $PyCmd[0] -m venv $VenvDir
    }
}

Write-Host "Installing dependencies..." -ForegroundColor Cyan
& $VenvPython -m pip install --upgrade pip -q
& $VenvPython -m pip install -r (Join-Path $InstallDir "requirements.txt") -q

# Write config.json if keys were supplied via env var or prompt
$ConfigPath = Join-Path $InstallDir "config.json"
$RawKeys = $env:GROQ_API_KEYS
if (-not $RawKeys) { $RawKeys = $env:GROQ_API_KEY }

if (-not $RawKeys -and -not (Test-Path $ConfigPath)) {
    try {
        $RawKeys = Read-Host "Paste your Groq API key(s) comma-separated (or press Enter to configure in Settings window)"
    } catch {
        $RawKeys = ""
    }
}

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
            enable_copy_trigger = $true
            enable_hotkey_trigger = $true
            enable_mouse_gesture = $true
            hotkey = "q+w"
            hotkey_mode = "vision"
        }
        $ConfigObj | ConvertTo-Json -Depth 4 | Set-Content -Path $ConfigPath -Encoding UTF8
    }
}

# Stop any older running instance from this folder
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$InstallDir*main.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

# Start detached in background so PowerShell can be closed immediately
$Launcher = if (Test-Path $VenvPythonW) { $VenvPythonW } else { $VenvPython }
Start-Process -FilePath $Launcher -ArgumentList "`"$(Join-Path $InstallDir 'main.py')`"" -WorkingDirectory $InstallDir -WindowStyle Hidden

Write-Host "Started in background! Look for the AI icon in your Windows System Tray." -ForegroundColor Green
Write-Host "You can close PowerShell now. Default hotkey: Q+W" -ForegroundColor Gray
