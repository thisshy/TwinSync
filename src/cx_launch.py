"""Start the installed Codex desktop application only after an explicit opt-in."""

import base64
import subprocess

import core as c

# The OpenSSH worker runs in session 0. Use the signed-in user's interactive token
# for a single launch. No password, persistent trigger or elevated privileges.
SCRIPT = r"""
$ErrorActionPreference='Stop'
$app=Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1
if (!$app -or $app.PackageFamilyName -ne 'OpenAI.Codex_2p2nqsd0c76g0') {exit 2}
$target='shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App'
$task='TwinSync-OpenCodex-'+[Guid]::NewGuid().ToString('N')
$registered=$false
try {
    if ((Get-Process -Id $PID).SessionId -ne 0) {
        Start-Process -FilePath "$env:WINDIR\explorer.exe" -ArgumentList $target
    } else {
        $who=[Security.Principal.WindowsIdentity]::GetCurrent().Name
        $u=New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
        $a=New-ScheduledTaskAction -Execute "$env:WINDIR\explorer.exe" -Argument $target
        $s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName $task -Action $a -Settings $s -Principal $u | Out-Null
        $registered=$true
        Start-ScheduledTask -TaskName $task
    }
    for ($i=0;$i -lt 36;$i++){
        Start-Sleep -Milliseconds 400
        if (Get-Process -Name ChatGPT,Codex -ErrorAction SilentlyContinue | Where-Object {$_.SessionId -ne 0 -and $_.Path -like "$($app.InstallLocation)\*"}) {exit 0}
    }
    exit 3
}finally{
    if ($registered){Unregister-ScheduledTask -TaskName $task -Confirm:$false}
}
"""


def reopen_codex():
    from cx_chats import running

    if running():
        return "已在运行"
    data = base64.b64encode(SCRIPT.encode("utf-16-le")).decode()
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", data],
        creationflags=c.FLAGS,
        capture_output=True,
        timeout=45,
    )
    if result.returncode == 2:
        raise RuntimeError("未找到已安装的 Codex App")
    if result.returncode:
        raise RuntimeError("未确认窗口已打开，请在该端检查桌面或手动启动")
    return "已打开"
