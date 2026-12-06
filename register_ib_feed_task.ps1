# register_ib_feed_task.ps1
#
# Registers the 0DTE-IBFeed scheduled task: runs `python -u ib_feed.py` from the
# project folder at logon and restarts it on failure (ib_feed.py,
# docs/superpowers/specs/2026-12-06-ib-quote-feed-design.md).
#
# Unlike the other 0DTE tasks (reregister_tasks.ps1, S4U, elevated to register)
# this one runs only while you are logged on (InteractiveToken). IB Gateway is a
# desktop app that needs you logged on anyway, so nothing is lost, and it can be
# registered from a normal PowerShell. Safe to re-run: it replaces the task.

$ErrorActionPreference = 'Stop'

$root   = 'C:\Users\slavk\OneDrive\Documents\Projects\0DTE'
$python = 'C:\Users\slavk\.pyenv\pyenv-win\versions\3.13.2\python.exe'
$userId = "$env:USERDOMAIN\$env:USERNAME"

$xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>0DTE IBKR quote feed (read-only, needs IB Gateway logged in)</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>$userId</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <MultipleInstancesPolicy>StopExisting</MultipleInstancesPolicy>
    <RestartOnFailure>
      <Count>5</Count>
      <Interval>PT1M</Interval>
    </RestartOnFailure>
    <StartWhenAvailable>true</StartWhenAvailable>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Triggers>
    <LogonTrigger>
      <UserId>$userId</UserId>
    </LogonTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>$python</Command>
      <Arguments>-u ib_feed.py</Arguments>
      <WorkingDirectory>$root</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

if (Get-ScheduledTask -TaskName '0DTE-IBFeed' -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName '0DTE-IBFeed' -ErrorAction SilentlyContinue
}
Register-ScheduledTask -TaskName '0DTE-IBFeed' -Xml $xml -Force | Out-Null
Start-ScheduledTask -TaskName '0DTE-IBFeed'
Start-Sleep -Seconds 3
Get-ScheduledTask -TaskName '0DTE-IBFeed' | Select-Object TaskName, State | Format-Table -AutoSize
