$ErrorActionPreference = "SilentlyContinue"
$InstallDir = Join-Path $env:LOCALAPPDATA "ClipboardAIAssistant"

Get-Process -Name "ClipboardAIAssistant" | Stop-Process -Force
Get-CimInstance Win32_Process |
    Where-Object { $_.CommandLine -like "*$InstallDir*" -or $_.CommandLine -like "*ClipboardAIAssistant*main.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

Start-Sleep -Milliseconds 300

Remove-Item -Recurse -Force $InstallDir, (Join-Path $env:TEMP "clipboard-ai-assistant.zip"), (Join-Path $env:TEMP "clipboard-ai-assistant-extract")

Write-Host "Clipboard AI Assistant stopped and removed from $InstallDir." -ForegroundColor Green
