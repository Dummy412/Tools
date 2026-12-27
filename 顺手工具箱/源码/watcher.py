from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional


CREATE_NO_WINDOW = 0x08000000


def _run_hidden(args: list[str], timeout: int = 8) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def process_running(name: str) -> bool:
    name = (name or "").strip()
    if not name:
        return False
    image = name if name.lower().endswith(".exe") else f"{name}.exe"
    try:
        result = _run_hidden(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"])
        text = result.stdout.decode("mbcs", errors="replace")
        for row in csv.reader(io.StringIO(text)):
            if row and row[0].strip().lower() == image.lower():
                return True
    except (OSError, subprocess.SubprocessError):
        return False
    return False


def latest_file_in_folder(folder: Path, max_files: int = 600, max_seconds: float = 2.5) -> Optional[float]:
    newest: Optional[float] = None
    started = time.monotonic()
    seen = 0
    stack = [(folder, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    seen += 1
                    if seen > max_files or time.monotonic() - started > max_seconds:
                        return newest
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < 2:
                                stack.append((Path(entry.path), depth + 1))
                        elif entry.is_file(follow_symlinks=False):
                            mtime = entry.stat(follow_symlinks=False).st_mtime
                            if newest is None or mtime > newest:
                                newest = mtime
                    except OSError:
                        continue
        except OSError:
            continue
    return newest


def path_latest_mtime(path: Path) -> Optional[float]:
    try:
        if path.is_file():
            return path.stat().st_mtime
        if path.is_dir():
            return latest_file_in_folder(path)
    except OSError:
        return None
    return None


def fmt_age(seconds: float) -> str:
    if seconds < 0:
        return "刚刚"
    if seconds < 60:
        return f"{int(seconds)} 秒前"
    if seconds < 3600:
        return f"{int(seconds // 60)} 分钟前"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} 小时前"
    return f"{seconds / 86400:.1f} 天前"


class WatcherService:
    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.items: list[dict] = []
        self.load()

    def load(self) -> None:
        if self.config_path.exists():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self.items = [self._normalize(item) for item in data]
                    return
            except (OSError, json.JSONDecodeError):
                pass
        self.items = self.default_items()
        self.save()

    def save(self) -> None:
        temp = self.config_path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(self.items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp, self.config_path)

    @staticmethod
    def _normalize(item: dict) -> dict:
        return {
            "id": item.get("id") or uuid.uuid4().hex,
            "name": str(item.get("name") or "未命名看守"),
            "path": str(item.get("path") or ""),
            "fallback_path": str(item.get("fallback_path") or ""),
            "process": str(item.get("process") or ""),
            "stale_minutes": int(item.get("stale_minutes") or 30),
            "enabled": bool(item.get("enabled", True)),
            "notes": str(item.get("notes") or ""),
        }

    @staticmethod
    def default_items() -> list[dict]:
        local = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
        monitor = local / "ahs_iphonex_monitor"
        return [
            {
                "id": uuid.uuid4().hex,
                "name": "爱回收价格监控",
                "path": str(monitor / "runs_api.csv"),
                "fallback_path": str(monitor / "runs_api.csv.alt"),
                "process": "",
                "stale_minutes": 30,
                "enabled": True,
                "notes": "每 15 分钟跑一次；超过 30 分钟没更新要留意。",
            },
            {
                "id": uuid.uuid4().hex,
                "name": "爱回收兜底日志",
                "path": str(monitor / "runs_api.csv.alt"),
                "fallback_path": "",
                "process": "",
                "stale_minutes": 180,
                "enabled": True,
                "notes": "主 CSV 被 Excel/WPS 占用时，结果会写到这里。",
            },
        ]

    def add(self, item: dict) -> None:
        self.items.append(self._normalize(item))
        self.save()

    def update(self, index: int, item: dict) -> None:
        self.items[index] = self._normalize(item)
        self.save()

    def remove(self, index: int) -> None:
        if 0 <= index < len(self.items):
            self.items.pop(index)
            self.save()

    def check(self, item: dict) -> dict:
        now = time.time()
        path = Path(item["path"]) if item.get("path") else None
        fallback_path = Path(item["fallback_path"]) if item.get("fallback_path") else None
        process = item.get("process", "")
        stale_minutes = max(1, int(item.get("stale_minutes", 30)))
        path_exists = bool(path and path.exists())
        mtime = path_latest_mtime(path) if path_exists else None
        age = (now - mtime) if mtime else None
        fallback_mtime = (
            path_latest_mtime(fallback_path)
            if fallback_path and fallback_path.exists()
            else None
        )
        fallback_age = (now - fallback_mtime) if fallback_mtime else None
        running = process_running(process) if process else None

        status = "ok"
        label = "正常"
        detail = ""

        if path and not path_exists:
            status, label = "error", "路径不存在"
            detail = str(path)
        elif mtime is None and not process:
            status, label = "error", "无法读取"
            detail = "文件或目录不可访问"
        elif process and not running:
            status, label = "ended", "进程已结束"
            detail = f"未找到进程 {process}"
        elif age is not None and age > stale_minutes * 60:
            if fallback_age is not None and fallback_age < age and fallback_age <= stale_minutes * 60:
                status, label = "fallback", "主日志停滞"
                detail = "主日志可能被 Excel/WPS 占用，兜底日志仍在更新"
            else:
                status, label = "stale", "停滞"
                detail = f"超过 {stale_minutes} 分钟没有更新"
                if running:
                    detail += "（进程仍在，但没有输出）"
        elif running:
            status, label = "running", "运行中"
            detail = f"进程 {process} 正在运行"
        else:
            status, label = "active", "活跃"
            detail = "最近有更新"

        return {
            "status": status,
            "label": label,
            "detail": detail,
            "exists": path_exists,
            "mtime": mtime,
            "age_seconds": age,
            "age_text": fmt_age(age) if age is not None else "—",
            "fallback_age": fallback_age,
            "process_running": running,
            "checked_at": datetime.now().strftime("%H:%M:%S"),
        }

    @staticmethod
    def tail(path: Path, lines: int = 30, max_bytes: int = 300_000) -> str:
        try:
            if path.is_dir():
                files = sorted(
                    [p for p in path.iterdir() if p.is_file()],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )[:12]
                out = []
                for file in files:
                    stat = file.stat()
                    stamp = datetime.fromtimestamp(stat.st_mtime).strftime("%m-%d %H:%M")
                    out.append(f"{stamp}  {file.name}  ({stat.st_size:,} B)")
                return "\n".join(out) if out else "（目录为空）"
            with open(path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - max_bytes), os.SEEK_SET)
                data = handle.read()
            for encoding in ("utf-8-sig", "gb18030", "utf-8"):
                try:
                    text = data.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                text = data.decode("utf-8", errors="replace")
            all_lines = text.splitlines()
            return "\n".join(all_lines[-lines:]) if all_lines else "（文件为空）"
        except OSError as exc:
            return f"读取失败：{exc}"

