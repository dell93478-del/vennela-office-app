# Creates or updates the "Vennela Office App" Windows task that keeps the app running.
# Run once:  powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
# Starts at logon AND checks every 5 minutes, so if the runner is ever killed
# (sleep, an update, a crash) the app comes back within 5 minutes.
$root = Split-Path -Parent $PSScriptRoot
$action = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $root `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$root\scripts\run_server.ps1`""
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$every5 = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "Vennela Office App" -Action $action -Trigger $atLogon, $every5 `
    -Settings $settings -Principal $principal -Force | Out-Null
"Task 'Vennela Office App' installed: starts at logon and checks every 5 minutes."
