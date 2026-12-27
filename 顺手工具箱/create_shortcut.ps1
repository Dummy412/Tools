$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Join-Path $root '顺手工具箱.exe'
if (-not (Test-Path -LiteralPath $target)) {
    Write-Host "找不到 顺手工具箱.exe，请把本文件放在 exe 同一个文件夹里。"
    exit 1
}
$desktop = [Environment]::GetFolderPath('Desktop')
$link = Join-Path $desktop '顺手工具箱.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $target
$shortcut.WorkingDirectory = $root
$shortcut.IconLocation = "$target,0"
$shortcut.Description = '顺手工具箱'
$shortcut.Save()
Write-Host "已创建桌面快捷方式：$link"
