from __future__ import annotations

import base64
import json
import subprocess
from typing import Optional


CREATE_NO_WINDOW = 0x08000000

POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$items = @()
Get-ScheduledTask | ForEach-Object {
    $task = $_
    $info = $task | Get-ScheduledTaskInfo
    $lastRun = ''
    $nextRun = ''
    if ($info.LastRunTime) { $lastRun = $info.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss') }
    if ($info.NextRunTime) { $nextRun = $info.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss') }
    $action = (($task.Actions | ForEach-Object {
        $line = [string]$_.Execute
        if ($_.Arguments) { $line += ' ' + [string]$_.Arguments }
        $line
    }) -join ' | ')
    $items += [pscustomobject]@{
        Name       = [string]$task.TaskName
        Path       = [string]$task.TaskPath
        State      = [string]$task.State
        LastRun    = $lastRun
        LastResult = [int64]$info.LastTaskResult
        NextRun    = $nextRun
        Author     = [string]$task.Author
        Action     = $action
    }
}
ConvertTo-Json -InputObject @($items) -Depth 3 -Compress
"""


def _run_powershell(script: str, timeout: int = 25) -> tuple[int, str, str]:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    stdout = result.stdout.decode("utf-8", errors="replace").strip()
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    return result.returncode, stdout, stderr


def list_tasks() -> list[dict]:
    code, stdout, stderr = _run_powershell(POWERSHELL_SCRIPT)
    if code != 0 and not stdout:
        raise RuntimeError(stderr or f"PowerShell 退出码 {code}")
    if not stdout:
        return []
    data = json.loads(stdout)
    if isinstance(data, dict):
        data = [data]
    tasks = []
    for item in data:
        tasks.append(
            {
                "name": str(item.get("Name") or ""),
                "path": str(item.get("Path") or "\\"),
                "state": str(item.get("State") or ""),
                "last_run": str(item.get("LastRun") or ""),
                "last_result": int(item.get("LastResult") or 0),
                "next_run": str(item.get("NextRun") or ""),
                "author": str(item.get("Author") or ""),
                "action": str(item.get("Action") or ""),
            }
        )
    tasks.sort(key=lambda t: (t["next_run"] or "9999", t["name"].lower()))
    return tasks


def result_text(code: int) -> str:
    if code == 0:
        return "成功"
    if code == 267009:
        return "运行中"
    if code == 267011:
        return "尚未运行"
    if code == 267014:
        return "已终止"
    return f"0x{code & 0xFFFFFFFF:X}"


def result_ok(code: int) -> bool:
    return code in (0, 267009, 267011)


def state_text(state: str) -> str:
    mapping = {
        "ready": "就绪",
        "running": "运行中",
        "disabled": "已禁用",
        "queued": "排队中",
        "unknown": "未知",
    }
    return mapping.get((state or "").strip().lower(), state or "—")


def is_disabled(state: str) -> bool:
    return (state or "").strip().lower() in ("disabled", "已禁用", "禁用")


def is_running(state: str) -> bool:
    return (state or "").strip().lower() in ("running", "正在运行", "运行中")


def _task_full_name(task: dict) -> str:
    path = task["path"]
    if not path.endswith("\\"):
        path += "\\"
    return f"{path}{task['name']}"


def run_task(task: dict) -> tuple[bool, str]:
    full = _task_full_name(task)
    result = subprocess.run(
        ["schtasks", "/Run", "/TN", full],
        capture_output=True,
        creationflags=CREATE_NO_WINDOW,
    )
    text = (result.stdout or b"").decode("mbcs", errors="replace") + (result.stderr or b"").decode(
        "mbcs", errors="replace"
    )
    return result.returncode == 0, text.strip() or f"退出码 {result.returncode}"


def set_enabled(task: dict, enabled: bool) -> tuple[bool, str]:
    full = _task_full_name(task)
    flag = "/ENABLE" if enabled else "/DISABLE"
    result = subprocess.run(
        ["schtasks", "/Change", "/TN", full, flag],
        capture_output=True,
        creationflags=CREATE_NO_WINDOW,
    )
    text = (result.stdout or b"").decode("mbcs", errors="replace") + (result.stderr or b"").decode(
        "mbcs", errors="replace"
    )
    return result.returncode == 0, text.strip() or f"退出码 {result.returncode}"


def open_task_scheduler() -> Optional[str]:
    try:
        subprocess.Popen(["taskschd.msc"], shell=True)
        return None
    except OSError as exc:
        return str(exc)

