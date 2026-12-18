#!/usr/bin/env python3
"""Reference 7-state constants and atomic qc_summary.json upsert helper."""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from typing import Any

TASK_STATES: dict[str, dict[str, str]] = {
    "pending": {"label": "待执行", "desc": "任务尚未开始"},
    "running": {"label": "进行中", "desc": "助手正在处理当前任务"},
    "waiting_human": {"label": "待人工确认", "desc": "需要业务人员补充资料、确认口径或验收"},
    "error": {"label": "执行异常", "desc": "存在影响任务推进的异常"},
    "executed": {"label": "已执行", "desc": "处理完成，待核对质量检查"},
    "verified": {"label": "已校验", "desc": "已通过数据口径与报表质量检查"},
    "delivered": {"label": "已交付", "desc": "成果已生成并通过验收确认"},
}


def upsert_qc_summary(
    target_json: Path,
    check_id: str,
    name: str,
    status: str,
    detail: str,
    anomalies: list[str] | None = None,
    artifact_path: str = "",
) -> dict[str, Any]:
    """Atomically upsert a QC check entry into qc_summary.json."""
    target_json.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if target_json.is_file():
        try:
            loaded = json.loads(target_json.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}

    checks = [c for c in (existing.get("checks") or []) if isinstance(c, dict) and c.get("id") != check_id]
    norm_st = status.upper()
    if norm_st not in {"PASS", "WARN", "FAIL"}:
        norm_st = "WARN"
    checks.append({
        "id": check_id,
        "name": name,
        "status": norm_st,
        "detail": detail,
        "artifact": artifact_path,
        "anomalies": list(anomalies or []),
    })
    all_st = {str(c.get("status") or "").upper() for c in checks}
    overall = "FAIL" if "FAIL" in all_st else ("WARN" if "WARN" in all_st else "PASS")
    merged_anom: list[str] = []
    for c in checks:
        for a in c.get("anomalies") or []:
            if a and a not in merged_anom:
                merged_anom.append(str(a))

    payload = {
        "schema_version": "1.0.0",
        "checked_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
        "status": overall,
        "checks": checks,
        "anomalies": merged_anom,
    }
    fd, tmp_name = tempfile.mkstemp(prefix=".qc_summary_", suffix=".tmp", dir=str(target_json.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, target_json)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
    return payload
