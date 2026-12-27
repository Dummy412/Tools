from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional


CREATE_NO_WINDOW = 0x08000000

DISK_SCAN_SECONDS = 35.0
ENV_SCAN_SECONDS = 10.0


def app_data_dir() -> Path:
    base = os.environ.get("SHUNSHOU_DATA_DIR")
    if base:
        return Path(base)
    return Path(os.environ.get("APPDATA", str(Path.home()))) / "ShunshouToolbox"


def _gb(value: float, digits: int = 1) -> str:
    if value >= 100:
        return f"{value:.0f} GB"
    return f"{value:.{digits}f} GB"


def _bytes_gb(value: int) -> float:
    return value / (1024 ** 3)


def _run_text(args: list[str], timeout: float = 5.0) -> str:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        text = result.stdout.decode("utf-8", errors="replace").strip()
        if not text:
            text = result.stderr.decode("utf-8", errors="replace").strip()
        return text
    except (OSError, subprocess.SubprocessError):
        return ""


def _dir_size(root: Path, seconds: float) -> tuple[int, bool]:
    """Return (bytes, partial). Skips reparse points and swallows access errors."""
    deadline = time.monotonic() + max(0.5, seconds)
    total = 0
    partial = False
    stack = [str(root)]
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    while stack:
        if time.monotonic() >= deadline:
            partial = True
            break
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if getattr(info, "st_file_attributes", 0) & reparse_flag:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += info.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total, partial


def _disk_roots() -> list[tuple[str, Path]]:
    home = Path.home()
    return [
        ("桌面", home / "Desktop"),
        ("下载", home / "Downloads"),
        ("文档", home / "Documents"),
        ("AppData\\Local", home / "AppData" / "Local"),
        ("AppData\\Roaming", home / "AppData" / "Roaming"),
        ("ProgramData", Path("C:/ProgramData")),
        ("Windows Temp", Path("C:/Windows/Temp")),
        ("Windows 更新缓存", Path("C:/Windows/SoftwareDistribution/Download")),
        ("Program Files", Path("C:/Program Files")),
        ("Program Files (x86)", Path("C:/Program Files (x86)")),
    ]


def scan_disk(progress: Optional[Callable[[str, str], None]] = None) -> dict:
    usage = shutil.disk_usage("C:\\")
    if progress:
        progress("磁盘", "读取 C 盘容量")
    top_dirs = []
    started = time.monotonic()
    for label, path in _disk_roots():
        if not path.exists():
            continue
        remaining = DISK_SCAN_SECONDS - (time.monotonic() - started)
        if remaining <= 0.4:
            top_dirs.append({"name": label, "path": str(path), "bytes": 0, "partial": True, "skipped": True})
            continue
        if progress:
            progress("磁盘", f"扫描 {label}")
        size, partial = _dir_size(path, min(6.0, remaining))
        top_dirs.append(
            {
                "name": label,
                "path": str(path),
                "bytes": size,
                "partial": partial,
                "skipped": False,
            }
        )
    top_dirs.sort(key=lambda item: item["bytes"], reverse=True)
    return {
        "total_bytes": usage.total,
        "free_bytes": usage.free,
        "used_bytes": usage.used,
        "total_gb": round(_bytes_gb(usage.total), 1),
        "free_gb": round(_bytes_gb(usage.free), 1),
        "used_pct": round(usage.used / usage.total * 100, 1) if usage.total else 0,
        "top_dirs": top_dirs,
        "scan_seconds": round(time.monotonic() - started, 1),
    }


def _venv_roots() -> list[Path]:
    home = Path.home()
    return [
        home / "Documents",
        home / "Desktop",
        home / "AppData" / "Local" / "my_ai_assistant",
    ]


def scan_env(progress: Optional[Callable[[str, str], None]] = None) -> dict:
    python_path = shutil.which("python") or ""
    python_version = _run_text([python_path, "--version"]) if python_path else ""
    py_lines = _run_text(["py", "-0p"], timeout=4.0) if shutil.which("py") else ""
    if progress:
        progress("环境", "统计 venv")
    venv_total = 0
    venv_broken = 0
    broken_samples: list[str] = []
    started = time.monotonic()
    truncated = False
    skip_dirs = {"node_modules", ".git", "__pycache__", "site-packages", "dist", "build", ".cache", ".pytest_cache"}
    for root in _venv_roots():
        if not root.exists():
            continue
        for current, dirs, files in os.walk(root):
            if time.monotonic() - started > ENV_SCAN_SECONDS:
                truncated = True
                break
            dirs[:] = [name for name in dirs if name.lower() not in skip_dirs]
            if "pyvenv.cfg" not in files:
                continue
            venv_total += 1
            cfg = Path(current) / "pyvenv.cfg"
            home_line = ""
            try:
                for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.lower().startswith("home"):
                        home_line = line.split("=", 1)[1].strip() if "=" in line else ""
                        break
            except OSError:
                home_line = ""
            if not home_line or not Path(home_line).exists():
                venv_broken += 1
                if len(broken_samples) < 5:
                    broken_samples.append(current)
        if truncated:
            break
    py_default = ""
    for line in py_lines.splitlines():
        if "*" in line:
            left, right = line.split("*", 1)
            version = left.replace("-V:", "").strip()
            path = right.strip().splitlines()[0] if right.strip() else ""
            py_default = f"{version} → {path}" if path else version
            break
    return {
        "python_path": python_path or "未找到",
        "python_version": python_version or "未知",
        "py_default": py_default or "—",
        "venv_total": venv_total,
        "venv_broken": venv_broken,
        "broken_samples": broken_samples,
        "truncated": truncated,
    }


def scan_tasks() -> dict:
    try:
        import scheduled

        tasks = scheduled.list_tasks()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "total": 0, "non_ms": 0, "failed": 0, "disabled": 0, "failures": []}
    non_ms_tasks = [task for task in tasks if not task["path"].lower().startswith("\\microsoft")]
    failed_tasks = [
        task
        for task in non_ms_tasks
        if not scheduled.result_ok(task["last_result"]) and not scheduled.is_disabled(task["state"])
    ]
    return {
        "error": "",
        "total": len(tasks),
        "non_ms": len(non_ms_tasks),
        "failed": len(failed_tasks),
        "disabled": sum(1 for task in tasks if scheduled.is_disabled(task["state"])),
        "failures": [
            {
                "name": task["name"],
                "path": task["path"],
                "state": task["state"],
                "result": scheduled.result_text(task["last_result"]),
            }
            for task in failed_tasks[:5]
        ],
    }


def scan_gateway() -> dict:
    try:
        import gateway

        report = gateway.check_all()
    except Exception as exc:  # noqa: BLE001
        return {
            "error": str(exc),
            "gateway_ok": False,
            "gateway_models": None,
            "gateway_latency": None,
            "proxy_ok": False,
            "proxy_error": str(exc),
        }
    gateway_report = report["gateway"]
    proxy_report = report["proxy"]
    return {
        "error": "",
        "gateway_ok": bool(gateway_report["ok"]),
        "gateway_models": gateway_report["model_count"],
        "gateway_latency": gateway_report["latency_ms"],
        "gateway_error": gateway_report["error"],
        "proxy_ok": bool(proxy_report["ok"]),
        "proxy_error": proxy_report["error"],
    }


def _load_previous() -> Optional[dict]:
    path = app_data_dir() / "health_last.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _save_snapshot(report: dict) -> None:
    folder = app_data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "health_last.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def _score(disk: dict, env: dict, tasks: dict, gateway_report: dict) -> tuple[int, str, list[str]]:
    score = 100
    warnings: list[str] = []
    if disk["total_gb"]:
        free_pct = disk["free_gb"] / disk["total_gb"] * 100
        if free_pct < 8:
            score -= 30
            warnings.append("C 盘可用空间低于 8%")
        elif free_pct < 15:
            score -= 15
            warnings.append("C 盘可用空间低于 15%")
        elif free_pct < 25:
            score -= 6
            warnings.append("C 盘空间偏紧")
    if env["venv_broken"]:
        score -= min(20, env["venv_broken"] * 4)
        warnings.append(f"{env['venv_broken']} 个 venv 已失效")
    if tasks["failed"]:
        score -= min(20, tasks["failed"] * 4)
        warnings.append(f"{tasks['failed']} 个计划任务结果异常")
    if not gateway_report["gateway_ok"]:
        score -= 20
        warnings.append("magpie 3425 网关不可用")
    if not gateway_report["proxy_ok"]:
        score -= 4
        warnings.append("3499 自愈代理未启动")
    score = max(0, min(100, score))
    level = "良好" if score >= 90 else ("留意" if score >= 75 else "需处理")
    return score, level, warnings


def collect(progress: Optional[Callable[[str, str], None]] = None) -> dict:
    if progress:
        progress("准备", "读取上次基线")
    previous = _load_previous()
    disk = scan_disk(progress)
    env = scan_env(progress)
    if progress:
        progress("任务", "读取计划任务")
    tasks = scan_tasks()
    if progress:
        progress("网关", "检查 3425 / 3499")
    gateway_report = scan_gateway()
    score, level, warnings = _score(disk, env, tasks, gateway_report)
    changes = {"has_previous": bool(previous)}
    if previous:
        changes.update(
            {
                "disk_free_delta_gb": round(disk["free_gb"] - float(previous.get("disk_free_gb", disk["free_gb"])), 1),
                "venv_delta": env["venv_total"] - int(previous.get("venv_total", env["venv_total"])),
                "broken_delta": env["venv_broken"] - int(previous.get("venv_broken", env["venv_broken"])),
                "task_failed_delta": tasks["failed"] - int(previous.get("task_failed", tasks["failed"])),
            }
        )
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": datetime.now().strftime("%Y-%m-%d"),
        "score": score,
        "level": level,
        "warnings": warnings,
        "disk": disk,
        "env": env,
        "tasks": tasks,
        "gateway": gateway_report,
        "changes": changes,
        "disk_free_gb": disk["free_gb"],
        "venv_total": env["venv_total"],
        "venv_broken": env["venv_broken"],
        "task_failed": tasks["failed"],
    }
    _save_snapshot(report)
    return report


def report_text(report: dict) -> str:
    disk = report["disk"]
    env = report["env"]
    tasks = report["tasks"]
    gateway_report = report["gateway"]
    lines = [
        f"本机周检卡 · {report['date']}",
        f"总评：{report['score']} / 100 · {report['level']} · {len(report['warnings'])} 项关注",
        "",
        "【磁盘】",
        f"C 盘：{_gb(disk['free_gb'])} 可用 / 共 {_gb(disk['total_gb'])}（已用 {disk['used_pct']}%）",
    ]
    for item in disk["top_dirs"][:6]:
        suffix = "（部分）" if item.get("partial") and not item.get("skipped") else ""
        lines.append(f"- {item['name']}: {_gb(_bytes_gb(item['bytes']))}{suffix}")
    lines.extend(
        [
            "",
            "【环境】",
            f"python：{env['python_path']}",
            f"版本：{env['python_version']}    py 默认：{env['py_default']}",
            f"venv：{env['venv_total']} 个 / 失效 {env['venv_broken']} 个"
            + ("（扫描已截断）" if env.get("truncated") else ""),
        ]
    )
    for item in env["broken_samples"]:
        lines.append(f"- 失效：{item}")
    lines.extend(
        [
            "",
            "【任务】",
            f"计划任务：{tasks['total']} 个 / 非微软 {tasks['non_ms']} 个 / 非微软失败 {tasks['failed']} 个",
        ]
    )
    for item in tasks["failures"]:
        lines.append(f"- {item['name']}: {item['result']}（{item['state']}）")
    lines.extend(
        [
            "",
            "【网关】",
            f"3425：{'正常' if gateway_report['gateway_ok'] else '异常'}"
            f" / {gateway_report['gateway_models'] if gateway_report['gateway_models'] is not None else '—'} 个模型"
            f" / {gateway_report['gateway_latency'] if gateway_report['gateway_latency'] is not None else '—'} ms",
            f"3499：{'正常' if gateway_report['proxy_ok'] else '未启动'}"
            + (f"（{gateway_report['proxy_error'][:60]}）" if gateway_report['proxy_error'] else ""),
            "",
            "【本周变化】",
        ]
    )
    changes = report["changes"]
    if not changes["has_previous"]:
        lines.append("首次基线，下次体检开始显示变化。")
    else:
        lines.append(f"可用空间：{changes['disk_free_delta_gb']:+.1f} GB")
        lines.append(f"venv：{changes['venv_delta']:+d} 个 / 失效 {changes['broken_delta']:+d} 个")
        lines.append(f"失败任务：{changes['task_failed_delta']:+d} 个")
    if report["warnings"]:
        lines.extend(["", "【重点关注】"] + [f"- {item}" for item in report["warnings"]])
    lines.extend(["", f"检查时间：{report['generated_at']} · 只读检查"])
    return "\n".join(lines)


def report_markdown(report: dict) -> str:
    text = report_text(report)
    lines = ["# 本机周检卡", ""]
    for line in text.splitlines():
        if line.startswith("【") and line.endswith("】"):
            lines.append("## " + line.strip("【】"))
        elif line.startswith("- "):
            lines.append(line)
        elif line.strip():
            lines.append(line)
        else:
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _card_font(size: int, bold: bool = False):
    from PIL import ImageFont

    path = r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc"
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def render_card(report: dict, path: str | Path) -> Path:
    from PIL import Image, ImageDraw

    width, height = 1200, 760
    image = Image.new("RGB", (width, height), "#F5F7F9")
    draw = ImageDraw.Draw(image)
    teal = "#0F3D4A"
    accent = "#0E7490"
    text_color = "#1F2937"
    muted = "#6B7280"
    line_color = "#E2E8F0"

    # header
    draw.rectangle([0, 0, width, 148], fill=teal)
    draw.text((44, 30), "本机周检卡", font=_card_font(34, True), fill="#FFFFFF")
    draw.text((46, 80), f"{report['date']} · 只读检查 · 顺手工具箱", font=_card_font(14), fill="#A5D8E4")
    draw.rounded_rectangle([1010, 26, 1156, 58], radius=16, fill="#155E75")
    draw.text((1083, 42), "READ ONLY", font=_card_font(11, True), fill="#A5D8E4", anchor="mm")

    # score block
    score = report["score"]
    level = report["level"]
    score_color = "#15803D" if score >= 90 else ("#B45309" if score >= 75 else "#B91C1C")
    draw.rounded_rectangle([44, 180, 250, 348], radius=18, fill="#FFFFFF", outline=line_color)
    draw.text((64, 202), "本周评分", font=_card_font(13), fill=muted)
    draw.text((64, 226), str(score), font=_card_font(54, True), fill=score_color)
    draw.text((150, 252), "/ 100", font=_card_font(16), fill=muted)
    draw.text((64, 304), level, font=_card_font(16, True), fill=score_color)
    draw.text((64, 326), f"{len(report['warnings'])} 项关注", font=_card_font(11), fill=muted)

    # four metric tiles
    disk = report["disk"]
    env = report["env"]
    tasks = report["tasks"]
    gateway_report = report["gateway"]
    tiles = [
        ("C 盘可用", _gb(disk["free_gb"]), f"共 {_gb(disk['total_gb'])} · 已用 {disk['used_pct']}%"),
        ("venv 环境", f"{env['venv_total']} 个", f"失效 {env['venv_broken']} 个 · Python {env['python_version']}"),
        ("计划任务", f"{tasks['total']} 个", f"失败 {tasks['failed']} · 非微软 {tasks['non_ms']}"),
        ("magpie 网关", "正常" if gateway_report["gateway_ok"] else "异常", f"3499 {'正常' if gateway_report['proxy_ok'] else '未启动'} · {gateway_report['gateway_models'] if gateway_report['gateway_models'] is not None else '—'} 模型"),
    ]
    for idx, (label, value, detail) in enumerate(tiles):
        x = 274 + idx * 226
        draw.rounded_rectangle([x, 180, x + 214, 348], radius=18, fill="#FFFFFF", outline=line_color)
        draw.text((x + 18, 202), label, font=_card_font(12), fill=muted)
        draw.text((x + 18, 230), value, font=_card_font(25, True), fill=text_color)
        draw.text((x + 18, 280), detail, font=_card_font(10), fill=muted)

    # left bottom: focus + disk top
    draw.text((44, 386), "重点关注", font=_card_font(18, True), fill=text_color)
    warnings = report["warnings"][:5]
    if not warnings:
        draw.text((46, 424), "暂无需要处理的项目。", font=_card_font(13), fill="#15803D")
    for idx, warning in enumerate(warnings):
        y = 426 + idx * 34
        draw.ellipse([48, y + 6, 60, y + 18], fill="#F59E0B")
        draw.text((72, y), warning, font=_card_font(13), fill=text_color)

    draw.text((44, 594), "磁盘热点", font=_card_font(18, True), fill=text_color)
    top_text = " · ".join(
        f"{item['name']} {_gb(_bytes_gb(item['bytes']))}" for item in disk["top_dirs"][:4]
    )
    draw.text((46, 628), top_text, font=_card_font(12), fill=muted)

    # right bottom: changes
    draw.text((638, 386), "本周变化", font=_card_font(18, True), fill=text_color)
    changes = report["changes"]
    if not changes["has_previous"]:
        change_lines = ["首次基线", "下次体检开始显示与上次的差异。"]
    else:
        change_lines = [
            f"C 盘可用：{changes['disk_free_delta_gb']:+.1f} GB",
            f"venv：{changes['venv_delta']:+d} 个（失效 {changes['broken_delta']:+d}）",
            f"失败任务：{changes['task_failed_delta']:+d} 个",
        ]
    for idx, line in enumerate(change_lines):
        draw.text((640, 426 + idx * 32), line, font=_card_font(13), fill=text_color)

    # right bottom: gateway detail
    draw.text((638, 520), "网关状态", font=_card_font(18, True), fill=text_color)
    draw.text(
        (640, 556),
        f"3425 {'正常' if gateway_report['gateway_ok'] else '异常'} · "
        f"{gateway_report['gateway_models'] if gateway_report['gateway_models'] is not None else '—'} 个模型 · "
        f"{gateway_report['gateway_latency'] if gateway_report['gateway_latency'] is not None else '—'} ms",
        font=_card_font(12),
        fill=muted,
    )
    draw.text(
        (640, 582),
        f"3499：{'正常' if gateway_report['proxy_ok'] else '未启动'}",
        font=_card_font(12),
        fill="#15803D" if gateway_report["proxy_ok"] else "#B45309",
    )

    # task failures
    draw.text((638, 626), "任务异常", font=_card_font(18, True), fill=text_color)
    failures = tasks.get("failures", [])[:2]
    if not failures:
        draw.text((640, 660), "非微软任务暂无明显异常。", font=_card_font(12), fill="#15803D")
    else:
        for idx, item in enumerate(failures):
            draw.text(
                (640, 660 + idx * 24),
                f"{item['name']}：{item['result']}（{item['state']}）",
                font=_card_font(11),
                fill="#B45309",
            )

    # footer line
    draw.line([44, 700, 1156, 700], fill=line_color, width=1)
    draw.text((44, 716), f"检查时间：{report['generated_at']}", font=_card_font(11), fill=muted)
    draw.text((1156, 716), "只读扫描 · 不删除 · 不修改", font=_card_font(11), fill=muted, anchor="ra")

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, "PNG")
    return target
