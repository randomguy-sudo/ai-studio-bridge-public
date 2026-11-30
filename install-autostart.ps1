# Optional: start the bridge automatically when you log in to Windows (a per-user Scheduled Task; no admin).
# Remove it again with:  .\install-autostart.ps1 -Remove
param([switch]$Remove)
$name = 'AI Studio Bridge'
if ($Remove) { Unregister-ScheduledTask -TaskName $name -Confirm:$false; "Removed scheduled task '$name'."; exit }
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $root `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$root\start-bridge.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
"Registered '$name': the bridge starts at logon (unless emergency-stopped)."
