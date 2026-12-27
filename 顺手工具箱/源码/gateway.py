from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path


def _read_lan_key() -> str:
    path = magpie_config_dir() / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return str(data.get("lanKey") or "")
    except (OSError, json.JSONDecodeError):
        return ""


def _open_models(url: str, timeout: float, auth: bool) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "ShunshouToolbox/1.0"})
    if auth:
        key = _read_lan_key()
        if key:
            request.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw.decode("utf-8", errors="replace"))


def check_models_endpoint(url: str, timeout: float = 4.0) -> dict:
    started = time.perf_counter()
    result = {
        "url": url,
        "ok": False,
        "latency_ms": None,
        "models": [],
        "model_count": None,
        "error": "",
        "checked_at": datetime.now().strftime("%H:%M:%S"),
    }
    try:
        try:
            data = _open_models(url, timeout, auth=False)
        except urllib.error.HTTPError as exc:
            if exc.code != 401:
                raise
            data = _open_models(url, timeout, auth=True)
        result["latency_ms"] = round((time.perf_counter() - started) * 1000)
        models = data.get("data") if isinstance(data, dict) else None
        if isinstance(models, list):
            ids = []
            for item in models:
                if isinstance(item, dict):
                    ids.append(str(item.get("id") or item.get("name") or ""))
                else:
                    ids.append(str(item))
            result["models"] = sorted({model for model in ids if model})
            result["model_count"] = len(result["models"])
            result["ok"] = True
        else:
            result["error"] = "返回 JSON 中没有 data 列表"
    except urllib.error.HTTPError as exc:
        result["latency_ms"] = round((time.perf_counter() - started) * 1000)
        result["error"] = f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        result["latency_ms"] = round((time.perf_counter() - started) * 1000)
        result["error"] = str(exc)
    return result


def magpie_config_dir() -> Path:
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".config" / "magpie"


def config_files() -> list[dict]:
    folder = magpie_config_dir()
    files = []
    for name in ("settings.json", "gateway.json"):
        path = folder / name
        info = {"name": name, "path": str(path), "exists": path.exists(), "mtime": "", "size": 0}
        if path.exists():
            try:
                stat = path.stat()
                info["mtime"] = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                info["size"] = stat.st_size
            except OSError:
                pass
        files.append(info)
    return files


def check_all(timeout: float = 4.0) -> dict:
    gateway = check_models_endpoint("http://127.0.0.1:3425/v1/models", timeout)
    proxy = check_models_endpoint("http://127.0.0.1:3499/v1/models", timeout)
    gateway_set = set(gateway.get("models") or [])
    proxy_set = set(proxy.get("models") or [])
    comparison = {
        "missing_in_proxy": sorted(gateway_set - proxy_set),
        "extra_in_proxy": sorted(proxy_set - gateway_set),
    }
    return {
        "gateway": gateway,
        "proxy": proxy,
        "comparison": comparison,
        "configs": config_files(),
    }


def report_text(report: dict) -> str:
    lines = []
    for key, label in (("gateway", "magpie 网关 3425"), ("proxy", "自愈代理 3499")):
        item = report["gateway"] if key == "gateway" else report["proxy"]
        state = "正常" if item["ok"] else "异常"
        latency = f"{item['latency_ms']} ms" if item["latency_ms"] is not None else "—"
        lines.append(
            f"{label}：{state}｜延迟 {latency}｜模型 {item['model_count'] if item['model_count'] is not None else '—'}"
        )
        if item["error"]:
            lines.append(f"  错误：{item['error']}")
    comparison = report["comparison"]
    if comparison["missing_in_proxy"]:
        lines.append(f"代理缺少 {len(comparison['missing_in_proxy'])} 个模型：" + ", ".join(comparison["missing_in_proxy"][:10]))
    if comparison["extra_in_proxy"]:
        lines.append(f"代理多出 {len(comparison['extra_in_proxy'])} 个模型：" + ", ".join(comparison["extra_in_proxy"][:10]))
    if not comparison["missing_in_proxy"] and not comparison["extra_in_proxy"]:
        lines.append("两层模型目录一致。")
    lines.append("")
    for item in report["configs"]:
        lines.append(
            f"配置 {item['name']}：{'存在' if item['exists'] else '不存在'}"
            + (f"｜{item['mtime']}｜{item['size']:,} B" if item["exists"] else "")
        )
    lines.append(f"体检时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    return "\n".join(lines)

