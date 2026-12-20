# Starts Gemini Computer Use automatically when you sign in to Windows.
# Creates a Task Scheduler task "Gemini Computer Use" (current user, no admin rights)
# that runs start.ps1 -Background 20 seconds after sign-in, with no window.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_autostart.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_autostart.ps1 -Remove

param([switch]$Remove)

$ErrorActionPreference = "Stop"
$name = "Gemini Computer Use"

if ($Remove) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    "Removed the task `"$name`"."
    return
}

$start = Join-Path (Split-Path -Parent $PSScriptRoot) "start.ps1"
if (-not (Test-Path $start)) { throw "start.ps1 not found next to the scripts folder." }

$action = New-ScheduledTaskAction -Execute "conhost.exe" `
    -Argument "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$start`" -Background"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$trigger.Delay = "PT20S"
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
"Created the task `"$name`". It starts at your next sign-in; to start it now:"
"  Start-ScheduledTask -TaskName `"$name`""
