#!/usr/bin/env python3
"""Read-only Antigravity transcript.jsonl & Hook trace parser for Agent workbenches.

Reconstructs authentic Agent execution trees with:
- In-process (mtime_ns, size) caching for <5ms polling latency
- True live session following (_raw_active_cid + freshest transcript file)
- Real-time ticking durations for running/inflight spans
- Per-session & rolling-period (1/7/30 days) Agent ROI breakdown by model, tokens, latency, and deliverables
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any, Callable

DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"

_SECRET_RE = re.compile(
    r"""(?i)\b(password|passwd|pwd|secret|token|authorization|bearer|api_key|apikey|csrf_token)\b(\s*[:=]\s*["']?)([^\s"',;}{]+)"""
)
_TS_CREATED_RE = re.compile(r"^Created At:\s*([^\r\n]+)", re.MULTILINE)
_TS_COMPLETED_RE = re.compile(r"^Completed At:\s*([^\r\n]+)", re.MULTILINE)
_EXIT_CODE_RE = re.compile(r"Command exited with code (\d+)")
_SUBAGENT_CID_RE = re.compile(r'"conversationId"\s*:\s*"([a-zA-Z0-9_-]+)"')
_SKILL_PATH_RE = re.compile(r"/skills/([^/]+)/SKILL\.md$", re.IGNORECASE)
_RULE_PATH_RE = re.compile(r"/rules/([^/]+\.md)$", re.IGNORECASE)
_DELIV_PATH_RE = re.compile(
    r"""(?:file://)?((?:~|/|\./|\.\./)[^\s"'`<>|;]+?\.(?:xlsx|pptx|html|pdf))""",
    re.IGNORECASE,
)

_DEV_MAINT_PATH_MARKERS = (
    "agent-dev/repos/",
    "agent-dev/worktrees/",
    "/workbench/",
    "/tests/",
    "changelog.md",
    "readme.md",
    "plugin.json",
    "hooks.json",
)

DEFAULT_DOMAIN_SIGNALS: dict[str, tuple[str, ...]] = {
    "analytics": (
        "agent-runs/analytics",
        "analytics-agent",
        "svc-org-review",
        "svc-financial-analysis",
        "svc-cust-review",
        "svc-prod-innovation",
        "svc-ops-",
        "open_analytics_workbench",
        "monthly-review",
        "quarterly-review",
        "export_report_excel",
        "render_report_ppt",
        "build_warehouse_sql",
    ),
    "finance": (
        "agent-runs/finance",
        "finance-agent",
        "pnl-accounting",
        "cost-accounting",
        "expense-accounting",
        "inventory-accounting",
        "revenue-cost-accounting",
        "pl-consolidation",
        "open_finance_workbench",
        "run_close.py",
        "consolidate_pl.py",
        "stage1_collect",
        "stage2_allocation",
        "stage3_allocate",
        "stage4_audit",
        "calc_formula",
        "build_analysis",
        "build_provision",
    ),
}

# In-process caches keyed by file path & (mtime_ns, size)
_SESSION_META_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
_TRANSCRIPT_PARSE_CACHE: dict[tuple[str, int, int, int, bool], dict[str, Any]] = {}
_CACHE_MAX_ENTRIES = 128


def resolve_brain_dir(explicit: Path | str | None = None) -> Path:
    if explicit is not None:
        return Path(explicit).expanduser()
    env_dir = os.environ.get("ANTIGRAVITY_BRAIN_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return DEFAULT_BRAIN_DIR


def _now_iso_str() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def _redact(text: str) -> str:
    if not text:
        return ""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


def _trunc(text: str, limit: int) -> str:
    cleaned = _redact(str(text or "").strip())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"


def _parse_iso_ms(raw: str | None) -> int | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return int(parsed.timestamp() * 1000)
    except Exception:
        return None


def _unwrap_arg_val(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


def _clean_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, str):
        parsed = _unwrap_arg_val(raw_args)
        raw_args = parsed if isinstance(parsed, dict) else {"raw": raw_args}
    if not isinstance(raw_args, dict):
        return {}
    return {k: _unwrap_arg_val(v) for k, v in raw_args.items()}


def _is_dev_deliverable_path(fpath: str) -> bool:
    low = (fpath or "").lower()
    if not low or "agent-runs/" in low:
        return False
    return any(m in low for m in _DEV_MAINT_PATH_MARKERS)


def _extract_business_deliverables_from_tool(tname: str, args: dict[str, Any]) -> list[str]:
    tlow = (tname or "").lower()
    found: list[str] = []
    if tlow in {"write_file", "edit_file", "write_to_file", "replace_file_content"}:
        fp = str(args.get("Path") or args.get("TargetFile") or args.get("AbsolutePath") or args.get("path") or "").strip()
        if fp and Path(fp).suffix.lower() in {".xlsx", ".pptx", ".html", ".pdf"} and not _is_dev_deliverable_path(fp):
            found.append(Path(fp).name)
    elif tlow == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        for m in _DELIV_PATH_RE.findall(cmd):
            if not _is_dev_deliverable_path(m):
                found.append(Path(m).name)
    return found


def classify_conversation_domain(
    text_sample: str,
    workspace_hints: list[str] | None = None,
    domain: str = "analytics",
    domain_signals: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    low = (text_sample or "").lower()
    ws_low = " ".join(str(x or "").lower() for x in (workspace_hints or []))
    combined = f"{low}\n{ws_low}"

    signal_map = domain_signals or DEFAULT_DOMAIN_SIGNALS
    normalized_domain = {"ba": "analytics", "ma": "finance"}.get(domain, domain)
    signals = signal_map.get(domain) or signal_map.get(normalized_domain) or ()
    matched = [s for s in signals if s in combined]

    has_dev_repo = "agent-dev/repos/" in combined or "/documents/agent-dev" in ws_low
    has_runs_dir = f"agent-runs/{normalized_domain}" in combined or f"agent-runs/{domain}" in combined
    is_dev_only = has_dev_repo and not has_runs_dir and not any(
        k in combined
        for k in (
            "monthly-review",
            "export_report_excel",
            "render_report_ppt",
            "run_close",
            "stage1_collect",
            "calc_formula",
            "build_provision",
        )
    )
    domain_match = bool(matched) and not is_dev_only
    return {
        "domain_match": domain_match,
        "is_dev_workspace": is_dev_only,
        "matched_signals": matched[:6],
    }


def _classify_tool_span(tool_name: str, args: dict[str, Any]) -> tuple[str, str, str]:
    tname = (tool_name or "").strip()
    tlow = tname.lower()
    cmd = str(args.get("CommandLine") or args.get("command") or "")
    fpath = str(args.get("Path") or args.get("TargetFile") or args.get("AbsolutePath") or args.get("path") or "")

    if tlow in {"read_file", "view_file"}:
        m_skill = _SKILL_PATH_RE.search(fpath)
        if m_skill:
            return "skill", f"加载技能：{m_skill.group(1)}", _trunc(fpath, 220)
        m_rule = _RULE_PATH_RE.search(fpath)
        if m_rule:
            return "skill", f"加载规则：{m_rule.group(1)}", _trunc(fpath, 220)
        base = Path(fpath).name if fpath else "文件"
        return "file", f"读取：{base}", _trunc(fpath, 220)

    if tlow in {"write_file", "edit_file", "write_to_file", "replace_file_content"}:
        base = Path(fpath).name if fpath else "文件"
        return "file", f"写入/编辑：{base}", _trunc(fpath, 220)

    if tlow == "invoke_subagent":
        role = str(args.get("Role") or args.get("TypeName") or "Subagent")
        tname_sub = str(args.get("TypeName") or "")
        title = f"子代理：{role}" + (f" ({tname_sub})" if tname_sub and tname_sub != role else "")
        return "subagent", title, _trunc(str(args.get("Prompt") or ""), 200)

    if tlow == "ask_question":
        qs = args.get("questions")
        q_title = ""
        if isinstance(qs, list) and qs and isinstance(qs[0], dict):
            q_title = str(qs[0].get("question") or "")
        return "hitl", "人工确认 (ask_question)", _trunc(q_title, 220)

    if tlow in {"update_focus", "update_steps"}:
        if tlow == "update_focus":
            return "meta", f"焦点：{str(args.get('focus') or '')[:60]}", _trunc(str(args.get("focus") or ""), 180)
        steps = args.get("steps")
        cnt = len(steps) if isinstance(steps, list) else 0
        return "meta", f"更新进度清单 ({cnt} 步)", _trunc(json.dumps(steps, ensure_ascii=False) if steps else "", 220)

    if tlow == "run_command":
        first_line = (cmd.strip().splitlines() or [""])[0]
        short = first_line[:68] + ("…" if len(first_line) > 68 else "")
        return "command", f"命令：{short or 'shell'}", _trunc(cmd, 240)

    if tlow == "call_mcp_tool" or tlow.startswith("mcp_"):
        srv = str(args.get("ServerName") or "")
        mtool = str(args.get("ToolName") or "")
        if tlow.startswith("mcp_") and not srv:
            parts = tname.split("_", 2)
            srv = parts[1] if len(parts) > 1 else tname
            mtool = parts[2] if len(parts) > 2 else ""
        label = f"MCP：{srv}/{mtool}".strip("/")
        summary_obj = args.get("Arguments") or args.get("query") or args.get("sql") or args
        summary = summary_obj if isinstance(summary_obj, str) else json.dumps(summary_obj, ensure_ascii=False)
        return "sql_mcp", label, _trunc(summary, 240)

    if "search" in tlow:
        q = str(args.get("query") or args.get("pattern") or "")
        return "other", f"检索：{tname}", _trunc(q or json.dumps(args, ensure_ascii=False), 220)

    return "other", tname or "未知工具", _trunc(json.dumps(args, ensure_ascii=False) if args else "", 220)


def _strip_generic_header(content: str) -> tuple[int | None, int | None, str]:
    if not content:
        return None, None, ""
    m_c = _TS_CREATED_RE.search(content)
    m_d = _TS_COMPLETED_RE.search(content)
    created_ms = _parse_iso_ms(m_c.group(1)) if m_c else None
    completed_ms = _parse_iso_ms(m_d.group(1)) if m_d else None

    lines = content.splitlines()
    body_start = 0
    for idx, ln in enumerate(lines[:5]):
        if ln.startswith("Created At:") or ln.startswith("Completed At:"):
            body_start = idx + 1
        elif idx == body_start:
            break
    body = "\n".join(lines[body_start:]).strip()
    return created_ms, completed_ms, body


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except Exception:
                    continue
    except Exception:
        return []
    return rows


def _extract_user_title(rows: list[dict[str, Any]]) -> str:
    for r in rows:
        if r.get("type") == "USER_INPUT":
            c = str(r.get("content") or "").strip()
            if c:
                first = next((ln.strip() for ln in c.splitlines() if ln.strip()), "")
                return _trunc(first, 80)
    return ""


def _merge_model_stats(dst: dict[str, dict[str, int]], src: dict[str, dict[str, int]]) -> None:
    for m, st in src.items():
        cur = dst.setdefault(m, {"turns": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0})
        cur["turns"] += int(st.get("turns") or 0)
        cur["input_tokens"] += int(st.get("input_tokens") or 0)
        cur["cache_read_tokens"] += int(st.get("cache_read_tokens") or 0)
        cur["output_tokens"] += int(st.get("output_tokens") or 0)


def _format_model_rows(model_stats: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    total_non_cache = sum(int(v["input_tokens"]) + int(v["output_tokens"]) for v in model_stats.values())
    rows: list[dict[str, Any]] = []
    for m, st in model_stats.items():
        in_tok = int(st["input_tokens"])
        cache_tok = int(st["cache_read_tokens"])
        out_tok = int(st["output_tokens"])
        denom_cache = in_tok + cache_tok
        cache_hit_pct = round((cache_tok / denom_cache) * 100.0, 1) if denom_cache > 0 else 0.0
        non_cache = in_tok + out_tok
        share_pct = round((non_cache / total_non_cache) * 100.0, 1) if total_non_cache > 0 else (round(100.0 / len(model_stats), 1) if model_stats else 0.0)
        rows.append({
            "model": m,
            "turns": int(st["turns"]),
            "input_tokens": in_tok,
            "cache_read_tokens": cache_tok,
            "output_tokens": out_tok,
            "cache_hit_pct": cache_hit_pct,
            "share_pct": share_pct,
        })
    rows.sort(key=lambda r: (r["input_tokens"] + r["output_tokens"], r["turns"]), reverse=True)
    return rows


def _get_session_file_meta(lp: Path) -> dict[str, Any]:
    """Read & cache lightweight session metadata + model/token/deliverable stats keyed by (mtime_ns, size)."""
    try:
        st = lp.stat()
        mtime_ns = int(st.st_mtime_ns)
        size = int(st.st_size)
        mtime_ms = int(st.st_mtime * 1000)
        mtime_iso = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).astimezone().isoformat(timespec="seconds")
    except OSError:
        return {}

    key = str(lp)
    cached = _SESSION_META_CACHE.get(key)
    if cached and cached[0] == mtime_ns and cached[1] == size:
        return cached[2]

    rows = _read_jsonl_rows(lp)
    title = ""
    has_subagent = False
    tool_count = 0
    error_count = 0
    sample_chunks: list[str] = []
    model_stats: dict[str, dict[str, int]] = {}
    deliverables: list[str] = []
    seen_deliv: set[str] = set()
    first_ms: int | None = None
    last_ms: int | None = None

    for idx_r, r in enumerate(rows):
        rtype = r.get("type")
        r_ms = _parse_iso_ms(r.get("created_at"))
        if r_ms is not None:
            if first_ms is None or r_ms < first_ms:
                first_ms = r_ms
            if last_ms is None or r_ms > last_ms:
                last_ms = r_ms

        if idx_r < 20 or idx_r >= len(rows) - 20:
            sample_chunks.append(json.dumps(r, ensure_ascii=False)[:500])

        if rtype == "USER_INPUT" and not title:
            first = next((x.strip() for x in str(r.get("content") or "").splitlines() if x.strip()), "")
            title = _trunc(first, 64)
        elif rtype == "PLANNER_RESPONSE":
            m = str(r.get("model") or "unknown").strip() or "unknown"
            mst = model_stats.setdefault(m, {"turns": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0})
            mst["turns"] += 1
            mst["input_tokens"] += int(r.get("input_tokens") or 0)
            mst["cache_read_tokens"] += int(r.get("cache_read_tokens") or 0)
            mst["output_tokens"] += int(r.get("output_tokens") or 0)
            for tc in (r.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                tool_count += 1
                tname = str(tc.get("name") or "")
                if tname == "invoke_subagent":
                    has_subagent = True
                args = _clean_args(tc.get("args") or tc.get("arguments"))
                for dname in _extract_business_deliverables_from_tool(tname, args):
                    if dname not in seen_deliv:
                        seen_deliv.add(dname)
                        deliverables.append(dname)
        elif rtype == "GENERIC":
            if str(r.get("status") or "").upper() == "ERROR":
                error_count += 1

    meta = {
        "title": title,
        "mtime_ms": mtime_ms,
        "mtime_iso": mtime_iso,
        "tool_count": tool_count,
        "error_count": error_count,
        "has_subagent": has_subagent,
        "sample_text": "\n".join(sample_chunks),
        "model_stats": model_stats,
        "deliverables": deliverables,
        "duration_ms": max(0, last_ms - first_ms) if (first_ms is not None and last_ms is not None) else 0,
    }
    if len(_SESSION_META_CACHE) >= _CACHE_MAX_ENTRIES:
        _SESSION_META_CACHE.clear()
    _SESSION_META_CACHE[key] = (mtime_ns, size, meta)
    return meta


def _parse_transcript_core(
    cid: str,
    brain_dir: Path,
    translator: Callable[[str, dict[str, Any], str], dict[str, Any]] | None,
    depth: int,
    max_depth: int,
    visited: set[str],
    max_spans: int,
) -> dict[str, Any]:
    log_path = brain_dir / cid / ".system_generated" / "logs" / "transcript.jsonl"
    if not log_path.is_file():
        return {
            "exists": False,
            "title": "",
            "turns": [],
            "skills_loaded": [],
            "rules_loaded": [],
            "subagent_count": 0,
            "error_count": 0,
            "tool_count": 0,
            "tool_duration_ms": 0,
            "deliverables": [],
            "model_stats": {},
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "output_tokens": 0,
            "model": "",
            "trace_start_ms": None,
            "trace_end_ms": None,
            "domain_text": "",
        }

    try:
        st = log_path.stat()
        cache_key = (str(log_path), int(st.st_mtime_ns), int(st.st_size), max_spans, translator is not None)
    except OSError:
        cache_key = None

    if cache_key is not None and depth == 0 and cache_key in _TRANSCRIPT_PARSE_CACHE:
        return copy.deepcopy(_TRANSCRIPT_PARSE_CACHE[cache_key])

    rows = _read_jsonl_rows(log_path)
    if not rows:
        return {
            "exists": False,
            "title": "",
            "turns": [],
            "skills_loaded": [],
            "rules_loaded": [],
            "subagent_count": 0,
            "error_count": 0,
            "tool_count": 0,
            "tool_duration_ms": 0,
            "deliverables": [],
            "model_stats": {},
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "output_tokens": 0,
            "model": "",
            "trace_start_ms": None,
            "trace_end_ms": None,
            "domain_text": "",
        }

    title = _extract_user_title(rows)
    turns: list[dict[str, Any]] = []
    skills_loaded: list[str] = []
    rules_loaded: list[str] = []
    deliverables: list[str] = []
    seen_skills: set[str] = set()
    seen_rules: set[str] = set()
    seen_deliv: set[str] = set()
    domain_samples: list[str] = []
    model_stats: dict[str, dict[str, int]] = {}
    last_model = ""
    total_in_tok = 0
    total_cache_tok = 0
    total_out_tok = 0
    subagent_count = 0
    error_count = 0
    tool_count = 0
    tool_duration_ms = 0
    trace_start_ms: int | None = None
    trace_end_ms: int | None = None

    def _bump_range(ts_ms: int | None) -> None:
        nonlocal trace_start_ms, trace_end_ms
        if ts_ms is None:
            return
        if trace_start_ms is None or ts_ms < trace_start_ms:
            trace_start_ms = ts_ms
        if trace_end_ms is None or ts_ms > trace_end_ms:
            trace_end_ms = ts_ms

    n_rows = len(rows)
    turn_no = 0
    idx = 0
    while idx < n_rows:
        row = rows[idx]
        rtype = row.get("type")
        row_ms = _parse_iso_ms(row.get("created_at"))
        _bump_range(row_ms)

        if rtype == "USER_INPUT":
            domain_samples.append(str(row.get("content") or "")[:400])
            idx += 1
            continue

        if rtype == "SYSTEM_MESSAGE":
            domain_samples.append(str(row.get("content") or "")[:300])
            idx += 1
            continue

        if rtype != "PLANNER_RESPONSE":
            idx += 1
            continue

        turn_no += 1
        model = str(row.get("model") or "").strip()
        if model:
            last_model = model
        m_key = model or "unknown"
        in_tok = int(row.get("input_tokens") or 0)
        cache_tok = int(row.get("cache_read_tokens") or 0)
        out_tok = int(row.get("output_tokens") or 0)
        total_in_tok += in_tok
        total_cache_tok += cache_tok
        total_out_tok += out_tok

        mst = model_stats.setdefault(m_key, {"turns": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0})
        mst["turns"] += 1
        mst["input_tokens"] += in_tok
        mst["cache_read_tokens"] += cache_tok
        mst["output_tokens"] += out_tok

        tcs = row.get("tool_calls") or []
        if not isinstance(tcs, list):
            tcs = []

        generics: list[dict[str, Any]] = []
        scan = idx + 1
        while scan < n_rows and len(generics) < len(tcs):
            nxt = rows[scan]
            nt = nxt.get("type")
            if nt in {"PLANNER_RESPONSE", "USER_INPUT"}:
                break
            if nt == "GENERIC":
                generics.append(nxt)
            scan += 1

        spans: list[dict[str, Any]] = []
        for tc_i, tc in enumerate(tcs):
            if not isinstance(tc, dict):
                continue
            tool_count += 1
            tname = str(tc.get("name") or "")
            args = _clean_args(tc.get("args") or tc.get("arguments"))
            category, span_title, args_summary = _classify_tool_span(tname, args)

            for dname in _extract_business_deliverables_from_tool(tname, args):
                if dname not in seen_deliv:
                    seen_deliv.add(dname)
                    deliverables.append(dname)

            if category == "skill":
                fpath = str(args.get("Path") or args.get("TargetFile") or args.get("path") or "")
                ms = _SKILL_PATH_RE.search(fpath)
                mr = _RULE_PATH_RE.search(fpath)
                if ms and ms.group(1) not in seen_skills:
                    seen_skills.add(ms.group(1))
                    skills_loaded.append(ms.group(1))
                elif mr and mr.group(1) not in seen_rules:
                    seen_rules.add(mr.group(1))
                    rules_loaded.append(mr.group(1))

            domain_samples.append(f"{tname} {args_summary}")

            gen = generics[tc_i] if tc_i < len(generics) else None
            gen_status = str((gen or {}).get("status") or "").upper()
            gen_content = str((gen or {}).get("content") or "")
            c_ms, d_ms, body = _strip_generic_header(gen_content)
            if c_ms is None:
                c_ms = row_ms
            if d_ms is None and gen is not None:
                d_ms = _parse_iso_ms(gen.get("created_at"))
            _bump_range(c_ms)
            _bump_range(d_ms)

            duration_ms: int | None = None
            if c_ms is not None and d_ms is not None and d_ms >= c_ms:
                duration_ms = d_ms - c_ms
                if category != "meta":
                    tool_duration_ms += duration_ms

            exit_code: int | None = None
            m_exit = _EXIT_CODE_RE.search(body)
            if m_exit:
                try:
                    exit_code = int(m_exit.group(1))
                except Exception:
                    exit_code = None

            has_err = (
                gen_status == "ERROR"
                or (exit_code is not None and exit_code != 0)
                or "Encountered error" in body[:180]
                or "Traceback (most recent call last)" in body[:300]
            )
            if gen is None:
                span_status = "running" if (idx >= n_rows - 2 and depth == 0) else "unknown"
            elif has_err:
                span_status = "error"
                error_count += 1
            elif gen_status == "DONE":
                span_status = "done"
            else:
                span_status = "running"

            err_msg = _trunc(body, 220) if has_err else ""
            tr_info = {"label": span_title, "node_id": ""}
            if translator is not None:
                try:
                    tr_info = translator(tname, args, err_msg)
                except Exception:
                    tr_info = {"label": span_title, "node_id": ""}

            span_obj: dict[str, Any] = {
                "id": f"d{depth}-t{turn_no}-s{tc_i + 1}",
                "turn_no": turn_no,
                "step_index": row.get("step_index"),
                "tool": tname,
                "category": category,
                "title": span_title,
                "biz_label": str(tr_info.get("label") or span_title),
                "mapped_node_id": str(tr_info.get("node_id") or ""),
                "status": span_status,
                "exit_code": exit_code,
                "start_ms": c_ms,
                "end_ms": d_ms,
                "duration_ms": duration_ms,
                "args_summary": args_summary,
                "result_preview": _trunc(body, 300),
                "source": "transcript",
                "children": [],
                "subagent_meta": None,
            }

            if category == "subagent":
                subagent_count += 1
                domain_samples.append(body[:300])
                m_cid = _SUBAGENT_CID_RE.search(body)
                child_cid = m_cid.group(1) if m_cid else ""
                child_meta: dict[str, Any] = {
                    "role": str(args.get("Role") or ""),
                    "type_name": str(args.get("TypeName") or ""),
                    "child_cid": child_cid,
                    "child_tool_count": 0,
                    "child_duration_ms": 0,
                    "child_status": "unknown",
                }
                if child_cid and depth < max_depth and child_cid not in visited:
                    visited.add(child_cid)
                    child_res = _parse_transcript_core(
                        child_cid,
                        brain_dir,
                        translator=translator,
                        depth=depth + 1,
                        max_depth=max_depth,
                        visited=visited,
                        max_spans=25,
                    )
                    if child_res["exists"]:
                        child_spans = [sp for ct in child_res["turns"] for sp in ct["spans"]]
                        span_obj["children"] = child_spans[:25]
                        child_meta["child_tool_count"] = child_res["tool_count"]
                        if child_res["trace_start_ms"] is not None and child_res["trace_end_ms"] is not None:
                            child_meta["child_duration_ms"] = max(0, child_res["trace_end_ms"] - child_res["trace_start_ms"])
                        child_meta["child_status"] = "error" if child_res["error_count"] > 0 else "done"
                        for sk in child_res["skills_loaded"]:
                            if sk not in seen_skills:
                                seen_skills.add(sk)
                                skills_loaded.append(sk)
                        for dl in child_res["deliverables"]:
                            if dl not in seen_deliv:
                                seen_deliv.add(dl)
                                deliverables.append(dl)
                        # Roll subagent token & model cost into parent session ROI
                        _merge_model_stats(model_stats, child_res["model_stats"])
                        total_in_tok += int(child_res["input_tokens"])
                        total_cache_tok += int(child_res["cache_read_tokens"])
                        total_out_tok += int(child_res["output_tokens"])
                        tool_duration_ms += int(child_res["tool_duration_ms"])
                span_obj["subagent_meta"] = child_meta

            spans.append(span_obj)

        if spans or row.get("thinking"):
            turns.append({
                "turn_no": turn_no,
                "step_index": row.get("step_index"),
                "model": model,
                "created_at": row.get("created_at") or "",
                "input_tokens": in_tok,
                "cache_read_tokens": cache_tok,
                "output_tokens": out_tok,
                "thinking": _trunc(str(row.get("thinking") or ""), 240),
                "spans": spans,
            })

        idx = scan

    if max_spans > 0:
        kept_turns: list[dict[str, Any]] = []
        acc = 0
        for t in reversed(turns):
            cnt = sum(1 + len(sp.get("children") or []) for sp in t["spans"])
            if acc + cnt > max_spans and kept_turns:
                break
            kept_turns.append(t)
            acc += cnt
        turns = list(reversed(kept_turns))

    res = {
        "exists": True,
        "title": title,
        "turns": turns,
        "skills_loaded": skills_loaded,
        "rules_loaded": rules_loaded,
        "subagent_count": subagent_count,
        "error_count": error_count,
        "tool_count": tool_count,
        "tool_duration_ms": tool_duration_ms,
        "deliverables": deliverables,
        "model_stats": model_stats,
        "input_tokens": total_in_tok,
        "cache_read_tokens": total_cache_tok,
        "output_tokens": total_out_tok,
        "model": last_model,
        "trace_start_ms": trace_start_ms,
        "trace_end_ms": trace_end_ms,
        "domain_text": "\n".join(domain_samples),
    }
    if cache_key is not None and depth == 0:
        if len(_TRANSCRIPT_PARSE_CACHE) >= _CACHE_MAX_ENTRIES:
            _TRANSCRIPT_PARSE_CACHE.clear()
        _TRANSCRIPT_PARSE_CACHE[cache_key] = copy.deepcopy(res)
    return res


def list_trace_sessions(
    domain: str,
    brain_dir: Path | str | None = None,
    runtime_convs: dict[str, Any] | None = None,
    limit: int = 30,
    domain_only: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    bdir = resolve_brain_dir(brain_dir)
    rt_convs = runtime_convs or {}
    candidates: list[dict[str, Any]] = []

    log_files: list[Path] = []
    if bdir.is_dir():
        log_files = sorted(
            bdir.glob("*/.system_generated/logs/transcript.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:60]

    seen_cids: set[str] = set()
    for lp in log_files:
        cid = lp.parents[2].name
        seen_cids.add(cid)
        meta = _get_session_file_meta(lp)
        rt = rt_convs.get(cid) or {}
        ws_hints = [str(rt.get("workspace") or "")]
        cls = classify_conversation_domain(meta.get("sample_text", ""), ws_hints, domain=domain)
        rt_hits = int(rt.get("domain_hits") or 0)
        dom_match = cls["domain_match"] or (rt_hits > 0 and not cls["is_dev_workspace"])

        candidates.append({
            "id": cid,
            "title": meta.get("title") or _trunc(str(rt.get("last_user_input") or ""), 64) or f"会话 {cid[:8]}",
            "updated_at": rt.get("updated_at") or meta.get("mtime_iso") or "",
            "mtime_ms": int(meta.get("mtime_ms") or 0),
            "status": rt.get("status") or "idle",
            "task_state": rt.get("task_state") or "pending",
            "tool_count": int(meta.get("tool_count") or 0),
            "error_count": int(meta.get("error_count") or 0),
            "has_subagent": bool(meta.get("has_subagent")),
            "domain_match": dom_match,
            "is_dev_workspace": cls["is_dev_workspace"],
            "model_stats": meta.get("model_stats") or {},
            "deliverables": meta.get("deliverables") or [],
            "duration_ms": int(meta.get("duration_ms") or 0),
            "source": "transcript",
        })

    for cid, rt in rt_convs.items():
        if cid in seen_cids or not isinstance(rt, dict):
            continue
        ws_hints = [str(rt.get("workspace") or "")]
        ev_text = " ".join(str(e.get("detail") or "") for e in (rt.get("events") or [])[-10:])
        cls = classify_conversation_domain(f"{rt.get('last_user_input', '')} {ev_text}", ws_hints, domain=domain)
        dom_match = cls["domain_match"] or int(rt.get("domain_hits") or 0) > 0
        upd_ms = _parse_iso_ms(rt.get("updated_at")) or 0
        candidates.append({
            "id": cid,
            "title": _trunc(str(rt.get("last_user_input") or ""), 64) or f"实时会话 {cid[:8]}",
            "updated_at": rt.get("updated_at") or "",
            "mtime_ms": upd_ms,
            "status": rt.get("status") or "idle",
            "task_state": rt.get("task_state") or "pending",
            "tool_count": len(rt.get("events") or []),
            "error_count": 0,
            "has_subagent": False,
            "domain_match": dom_match,
            "is_dev_workspace": cls["is_dev_workspace"],
            "model_stats": {},
            "deliverables": [],
            "duration_ms": 0,
            "source": "hooks_only",
        })

    candidates.sort(key=lambda s: str(s.get("updated_at") or ""), reverse=True)

    if not domain_only:
        return candidates[:limit], False

    matched = [c for c in candidates if c["domain_match"]]
    if matched:
        return matched[:limit], False
    return candidates[: min(5, limit)], True


def build_period_roi(
    domain: str,
    brain_dir: Path | str | None = None,
    runtime_convs: dict[str, Any] | None = None,
    days: int = 7,
    domain_only: bool = False,
    _precomputed_sessions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Aggregate rolling N-day Agent input/output ROI from cached session metadata."""
    if _precomputed_sessions is not None:
        sessions = _precomputed_sessions
    else:
        sessions, _ = list_trace_sessions(
            domain=domain,
            brain_dir=brain_dir,
            runtime_convs=runtime_convs,
            limit=60,
            domain_only=False,
        )
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    cutoff_ms = now_ms - max(1, int(days)) * 86_400_000

    agg_models: dict[str, dict[str, int]] = {}
    sess_cnt = 0
    dom_sess_cnt = 0
    total_tools = 0
    err_tools = 0
    total_deliv = 0
    total_dur_ms = 0

    for s in sessions:
        s_ms = int(s.get("mtime_ms") or _parse_iso_ms(s.get("updated_at")) or 0)
        if s_ms < cutoff_ms:
            continue
        if domain_only and not s.get("domain_match"):
            continue
        sess_cnt += 1
        if s.get("domain_match"):
            dom_sess_cnt += 1
        total_tools += int(s.get("tool_count") or 0)
        err_tools += int(s.get("error_count") or 0)
        total_deliv += len(s.get("deliverables") or [])
        total_dur_ms += int(s.get("duration_ms") or 0)
        _merge_model_stats(agg_models, s.get("model_stats") or {})

    model_rows = _format_model_rows(agg_models)
    tot_in = sum(r["input_tokens"] for r in model_rows)
    tot_cache = sum(r["cache_read_tokens"] for r in model_rows)
    tot_out = sum(r["output_tokens"] for r in model_rows)
    tot_turns = sum(r["turns"] for r in model_rows)
    denom_cache = tot_in + tot_cache
    cache_hit_pct = round((tot_cache / denom_cache) * 100.0, 1) if denom_cache > 0 else 0.0
    ok_rate = round(((total_tools - err_tools) / total_tools) * 100.0, 1) if total_tools > 0 else 100.0

    return {
        "days": int(days),
        "session_count": sess_cnt,
        "domain_session_count": dom_sess_cnt,
        "total_turns": tot_turns,
        "total_tools": total_tools,
        "error_tools": err_tools,
        "tool_success_rate_pct": ok_rate,
        "total_deliverables": total_deliv,
        "total_input_tokens": tot_in,
        "total_cache_read_tokens": tot_cache,
        "total_output_tokens": tot_out,
        "cache_hit_pct": cache_hit_pct,
        "avg_tokens_per_session": int(round((tot_in + tot_out) / sess_cnt)) if sess_cnt > 0 else 0,
        "avg_duration_ms": int(round(total_dur_ms / sess_cnt)) if sess_cnt > 0 else 0,
        "models": model_rows,
    }


def _build_flow_groups(turns: list[dict[str, Any]], user_title: str) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    if user_title:
        groups.append({
            "group_id": "g_user",
            "turn_no": 0,
            "kind": "user",
            "title": "用户任务输入",
            "subtitle": _trunc(user_title, 48),
            "status": "done",
            "duration_ms": 0,
            "span_ids": [],
            "items": [],
        })

    for t in turns:
        meaningful = [sp for sp in t["spans"] if sp["category"] != "meta"]
        if not meaningful:
            continue

        cats = {sp["category"] for sp in meaningful}
        if "subagent" in cats:
            kind = "subagent"
        elif "hitl" in cats:
            kind = "hitl"
        elif cats == {"skill"}:
            kind = "skill"
        elif "sql_mcp" in cats and len(meaningful) == 1:
            kind = "sql_mcp"
        else:
            kind = "batch"

        statuses = {sp["status"] for sp in meaningful}
        st = "error" if "error" in statuses else ("running" if "running" in statuses else "done")

        durs = [int(sp["duration_ms"]) for sp in meaningful if sp.get("duration_ms") is not None]
        dur_ms = max(durs) if len(meaningful) > 1 and durs else (sum(durs) if durs else 0)

        if len(meaningful) == 1:
            title = meaningful[0]["title"]
        elif kind == "subagent":
            sub_cnt = sum(1 for sp in meaningful if sp["category"] == "subagent")
            title = f"Turn {t['turn_no']} · 并行调度 ({len(meaningful)} 项 / {sub_cnt} 子代理)"
        else:
            title = f"Turn {t['turn_no']} · 并行工具调用 ({len(meaningful)} 项)"

        groups.append({
            "group_id": f"g_t{t['turn_no']}",
            "turn_no": t["turn_no"],
            "kind": kind,
            "title": title,
            "subtitle": ", ".join(sp["tool"] for sp in meaningful[:3]) + ("…" if len(meaningful) > 3 else ""),
            "status": st,
            "duration_ms": dur_ms,
            "span_ids": [sp["id"] for sp in meaningful],
            "items": [
                {
                    "id": sp["id"],
                    "title": sp["title"],
                    "category": sp["category"],
                    "status": sp["status"],
                    "duration_ms": sp.get("duration_ms"),
                }
                for sp in meaningful[:6]
            ],
        })
    return groups


def _make_hook_span(
    span_id: str,
    turn_no: int,
    step_index: int | None,
    tname: str,
    title: str,
    biz_label: str,
    status: str,
    start_ms: int | None,
    end_ms: int | None,
    duration_ms: Any,
    args_summary: str,
    result_preview: str,
    source: str,
    mapped_node_id: str = "",
) -> dict[str, Any]:
    low = tname.lower()
    cat = "hitl" if low == "ask_question" else ("subagent" if low == "invoke_subagent" else "command")
    return {
        "id": span_id,
        "turn_no": turn_no,
        "step_index": step_index,
        "tool": tname,
        "category": cat,
        "title": title,
        "biz_label": biz_label,
        "mapped_node_id": mapped_node_id,
        "status": status,
        "exit_code": None,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "duration_ms": duration_ms,
        "args_summary": _trunc(args_summary, 200),
        "result_preview": _trunc(result_preview, 240),
        "source": source,
        "children": [],
        "subagent_meta": None,
    }


def build_agent_trace(
    conversation_id: str | None,
    domain: str,
    brain_dir: Path | str | None = None,
    runtime_snapshot: dict[str, Any] | None = None,
    translator: Callable[[str, dict[str, Any], str], dict[str, Any]] | None = None,
    domain_only: bool = True,
    max_depth: int = 2,
    follow_live: bool = False,
    roi_days: int = 7,
    include_period_roi: bool = True,
    include_sessions: bool = True,
) -> dict[str, Any]:
    """Build complete Agent trace + ROI payload combining cached transcript.jsonl and live Hook telemetry."""
    bdir = resolve_brain_dir(brain_dir)
    rt_snap = runtime_snapshot or {}
    rt_convs: dict[str, Any] = {}
    if isinstance(rt_snap.get("active"), dict) and rt_snap["active"].get("id"):
        rt_convs[str(rt_snap["active"]["id"])] = rt_snap["active"]
    if isinstance(rt_snap.get("_raw_convs"), dict):
        rt_convs.update(rt_snap["_raw_convs"])

    # Single-pass scan shared across session dropdown, live follow-up, and rolling period ROI.
    all_sessions, _ = list_trace_sessions(
        domain=domain,
        brain_dir=bdir,
        runtime_convs=rt_convs,
        limit=60,
        domain_only=False,
    )
    if not domain_only:
        sessions, fallback_all = [dict(s) for s in all_sessions[:30]], False
    else:
        matched_sessions = [s for s in all_sessions if s.get("domain_match")]
        if matched_sessions:
            sessions, fallback_all = [dict(s) for s in matched_sessions[:30]], False
        else:
            sessions, fallback_all = [dict(s) for s in all_sessions[:5]], True

    rt_active_cid = str(rt_snap.get("_raw_active_cid") or rt_snap.get("active_conversation_id") or "").strip()
    now_ms_wall = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)

    def _is_live_conv(cobj: Any) -> bool:
        if not isinstance(cobj, dict):
            return False
        if cobj.get("status") == "running" or bool(cobj.get("inflight")):
            return True
        upd_ms = _parse_iso_ms(cobj.get("updated_at"))
        return upd_ms is not None and (now_ms_wall - upd_ms) <= 180_000

    for s in sessions:
        rt_s = rt_convs.get(s["id"])
        s["is_active_live"] = bool(s["id"] == rt_active_cid and _is_live_conv(rt_s))

    raw_cid = str(conversation_id or "").strip()
    if raw_cid == "__auto__":
        raw_cid = ""

    cid = raw_cid
    if not cid:
        if follow_live:
            freshest_file_s = all_sessions[0] if all_sessions else None
            freshest_ms = int((freshest_file_s or {}).get("mtime_ms") or 0)
            hook_live_cands = [
                (k, v) for k, v in rt_convs.items() if isinstance(v, dict) and _is_live_conv(v)
            ]
            if rt_active_cid and _is_live_conv(rt_convs.get(rt_active_cid)):
                hook_ms = _parse_iso_ms(rt_convs[rt_active_cid].get("updated_at")) or 0
                if freshest_file_s and (now_ms_wall - freshest_ms) <= 180_000 and freshest_ms > hook_ms + 5000:
                    cid = freshest_file_s["id"]
                else:
                    cid = rt_active_cid
            elif hook_live_cands:
                cid, _ = max(hook_live_cands, key=lambda kv: str(kv[1].get("updated_at") or ""))
            elif freshest_file_s and (now_ms_wall - freshest_ms) <= 180_000:
                cid = freshest_file_s["id"]

        if not cid and sessions:
            cid = str(sessions[0]["id"])
        elif not cid and rt_active_cid:
            cid = rt_active_cid

    if cid and not any(s["id"] == cid for s in sessions):
        found_s = next((s for s in all_sessions if s["id"] == cid), None)
        if found_s:
            found_copy = dict(found_s)
            found_copy["is_active_live"] = _is_live_conv(rt_convs.get(cid))
            sessions.insert(0, found_copy)

    parsed = (
        _parse_transcript_core(
            cid,
            bdir,
            translator=translator,
            depth=0,
            max_depth=max_depth,
            visited={cid},
            max_spans=120,
        )
        if cid
        else {"exists": False}
    )

    rt_active = rt_convs.get(cid) if cid else None
    if rt_active is None and isinstance(rt_snap.get("active"), dict) and rt_snap["active"].get("id") == cid:
        rt_active = rt_snap["active"]

    turns: list[dict[str, Any]] = parsed.get("turns", []) if parsed.get("exists") else []
    skills_loaded: list[str] = parsed.get("skills_loaded", []) if parsed.get("exists") else []
    rules_loaded: list[str] = parsed.get("rules_loaded", []) if parsed.get("exists") else []
    deliverables: list[str] = list(parsed.get("deliverables", [])) if parsed.get("exists") else []
    model_stats: dict[str, dict[str, int]] = dict(parsed.get("model_stats", {})) if parsed.get("exists") else {}
    subagent_count = int(parsed.get("subagent_count", 0)) if parsed.get("exists") else 0
    error_count = int(parsed.get("error_count", 0)) if parsed.get("exists") else 0
    tool_count = int(parsed.get("tool_count", 0)) if parsed.get("exists") else 0
    tool_duration_ms = int(parsed.get("tool_duration_ms", 0)) if parsed.get("exists") else 0
    trace_start_ms = parsed.get("trace_start_ms") if parsed.get("exists") else None
    trace_end_ms = parsed.get("trace_end_ms") if parsed.get("exists") else None

    # Update live ticking duration for any running transcript span
    for t in turns:
        for sp in t["spans"]:
            if sp["status"] == "running" and sp.get("start_ms"):
                sp["end_ms"] = now_ms_wall
                sp["duration_ms"] = max(0, now_ms_wall - int(sp["start_ms"]))
                if trace_end_ms is None or now_ms_wall > trace_end_ms:
                    trace_end_ms = now_ms_wall

    # Merge live inflight & recent post-transcript Hook events
    has_live_inflight = False
    has_recent_hooks = False
    if isinstance(rt_active, dict):
        transcript_end_ms = trace_end_ms or 0
        if parsed.get("exists") and rt_active.get("events"):
            recent_spans: list[dict[str, Any]] = []
            for idx_ev, ev in enumerate(rt_active.get("events") or [], start=1):
                if ev.get("event") in {"SessionStart", "Stop", "PreToolUse"}:
                    continue
                ev_ms = _parse_iso_ms(ev.get("time"))
                if ev_ms is None:
                    continue
                if (now_ms_wall - ev_ms) <= 120_000 and ev_ms > (transcript_end_ms + 500):
                    tname = str(ev.get("tool") or ev.get("event") or "tool")
                    dur = ev.get("duration_ms")
                    s_ms = (ev_ms - int(dur)) if dur is not None else ev_ms
                    if trace_start_ms is None or s_ms < trace_start_ms:
                        trace_start_ms = s_ms
                    if trace_end_ms is None or ev_ms > trace_end_ms:
                        trace_end_ms = ev_ms
                    st_ev = str(ev.get("status") or "done")
                    if st_ev == "error":
                        error_count += 1
                    recent_spans.append(_make_hook_span(
                        span_id=f"hk-recent-{idx_ev}",
                        turn_no=len(turns) + 1,
                        step_index=None,
                        tname=tname,
                        title=str(ev.get("label") or tname),
                        biz_label=str(ev.get("label") or tname),
                        status=st_ev,
                        start_ms=s_ms,
                        end_ms=ev_ms,
                        duration_ms=dur,
                        args_summary=str(ev.get("detail") or ""),
                        result_preview=str(ev.get("error") or "Hook 实时采集（等待日志落盘）"),
                        source="hook_recent",
                        mapped_node_id=str(ev.get("node_id") or ""),
                    ))
            if recent_spans:
                has_recent_hooks = True
                turns.append({
                    "turn_no": len(turns) + 1,
                    "step_index": None,
                    "model": parsed.get("model") or "",
                    "created_at": _now_iso_str(),
                    "input_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "thinking": "",
                    "spans": recent_spans,
                })
                tool_count += len(recent_spans)

        inflight = rt_active.get("inflight") or {}
        rt_upd_ms = _parse_iso_ms(rt_active.get("updated_at"))
        rt_fresh = rt_active.get("status") == "running" and (rt_upd_ms is None or (now_ms_wall - rt_upd_ms) <= 300_000)
        if isinstance(inflight, dict) and inflight and rt_fresh:
            now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
            live_spans: list[dict[str, Any]] = []
            for tc_id, meta in inflight.items():
                if not isinstance(meta, dict):
                    continue
                tname = str(meta.get("tool") or "tool")
                started_ts = float(meta.get("started_ts") or 0)
                s_ms = int(started_ts * 1000) if started_ts > 0 else now_ms
                if started_ts > 0 and (now_ms - s_ms) > 300_000:
                    continue
                if trace_start_ms is None or s_ms < trace_start_ms:
                    trace_start_ms = s_ms
                if trace_end_ms is None or now_ms > trace_end_ms:
                    trace_end_ms = now_ms
                live_spans.append(_make_hook_span(
                    span_id=f"live-{tc_id}",
                    turn_no=len(turns) + 1,
                    step_index=None,
                    tname=tname,
                    title=f"正在执行：{tname}",
                    biz_label=str(meta.get("label") or f"正在执行 {tname}"),
                    status="running",
                    start_ms=s_ms,
                    end_ms=now_ms,
                    duration_ms=max(0, now_ms - s_ms),
                    args_summary=str(meta.get("detail") or ""),
                    result_preview="实时 Hook 观测中（尚未写入结束日志）",
                    source="hook_live",
                ))
            if live_spans:
                has_live_inflight = True
                turns.append({
                    "turn_no": len(turns) + 1,
                    "step_index": None,
                    "model": parsed.get("model") or "",
                    "created_at": _now_iso_str(),
                    "input_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "thinking": "",
                    "spans": live_spans,
                })
                tool_count += len(live_spans)

        if not parsed.get("exists") and rt_active.get("events"):
            hook_spans: list[dict[str, Any]] = []
            for idx_ev, ev in enumerate(rt_active["events"], start=1):
                if ev.get("event") in {"SessionStart", "Stop"}:
                    continue
                tname = str(ev.get("tool") or ev.get("event") or "tool")
                ev_ms = _parse_iso_ms(ev.get("time"))
                dur = ev.get("duration_ms")
                end_ms = (ev_ms + int(dur)) if (ev_ms is not None and dur is not None) else ev_ms
                if ev_ms is not None and (trace_start_ms is None or ev_ms < trace_start_ms):
                    trace_start_ms = ev_ms
                if end_ms is not None and (trace_end_ms is None or end_ms > trace_end_ms):
                    trace_end_ms = end_ms
                st_ev = str(ev.get("status") or "done")
                if st_ev == "error":
                    error_count += 1
                hook_spans.append(_make_hook_span(
                    span_id=f"hk-{idx_ev}",
                    turn_no=1,
                    step_index=idx_ev,
                    tname=tname,
                    title=str(ev.get("label") or tname),
                    biz_label=str(ev.get("label") or tname),
                    status=st_ev,
                    start_ms=ev_ms,
                    end_ms=end_ms,
                    duration_ms=dur,
                    args_summary=str(ev.get("detail") or ""),
                    result_preview=str(ev.get("error") or ""),
                    source="hooks",
                    mapped_node_id=str(ev.get("node_id") or ""),
                ))
            if hook_spans:
                turns = [{
                    "turn_no": 1,
                    "step_index": 1,
                    "model": "",
                    "created_at": str(rt_active.get("updated_at") or ""),
                    "input_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "thinking": "",
                    "spans": hook_spans,
                }]
                tool_count = len(hook_spans)

    if trace_start_ms is not None:
        if trace_end_ms is None or trace_end_ms < trace_start_ms:
            trace_end_ms = trace_start_ms
        total_span_window = max(1, trace_end_ms - trace_start_ms)
        for t in turns:
            for sp in t["spans"]:
                s_ms = sp.get("start_ms")
                sp["offset_ms"] = max(0, s_ms - trace_start_ms) if s_ms is not None else 0
                dur = sp.get("duration_ms")
                sp["offset_pct"] = round(min(100.0, (sp["offset_ms"] / total_span_window) * 100.0), 2)
                sp["width_pct"] = round(
                    max(1.2, min(100.0 - sp["offset_pct"], ((dur or 0) / total_span_window) * 100.0)),
                    2,
                )
    else:
        for t in turns:
            for sp in t["spans"]:
                sp["offset_ms"] = 0
                sp["offset_pct"] = 0.0
                sp["width_pct"] = 4.0

    if parsed.get("exists") and (has_live_inflight or has_recent_hooks or rt_active):
        source = "transcript+hooks"
    elif parsed.get("exists"):
        source = "transcript"
    elif turns:
        source = "hooks_only"
    else:
        source = "empty"

    rt_task_state = str((rt_active or {}).get("task_state") or "")
    rt_status = str((rt_active or {}).get("status") or "")
    rt_upd_ms2 = _parse_iso_ms((rt_active or {}).get("updated_at")) if isinstance(rt_active, dict) else None
    rt_is_running = bool(
        isinstance(rt_active, dict)
        and rt_status == "running"
        and (rt_upd_ms2 is None or (now_ms_wall - rt_upd_ms2) <= 300_000)
    )
    if rt_task_state == "waiting_human":
        overall_status = "waiting_human"
    elif has_live_inflight or rt_is_running or any(sp["status"] == "running" for t in turns for sp in t["spans"]):
        overall_status = "running"
    elif error_count > 0 or rt_status == "error":
        overall_status = "error"
    elif turns:
        overall_status = "done"
    else:
        overall_status = "idle"

    title = (
        (parsed.get("title") if parsed.get("exists") else "")
        or str((rt_active or {}).get("last_user_input") or "")
        or (f"会话 {cid[:8]}" if cid else "暂无会话记录")
    )
    cls_info = classify_conversation_domain(
        f"{parsed.get('domain_text', '')}\n{title}",
        [str((rt_active or {}).get("workspace") or "")],
        domain=domain,
    )
    total_duration_ms = max(0, trace_end_ms - trace_start_ms) if (trace_start_ms is not None and trace_end_ms is not None) else 0

    # Session ROI & Rolling-Period ROI
    tot_in = int(parsed.get("input_tokens") or 0)
    tot_cache = int(parsed.get("cache_read_tokens") or 0)
    tot_out = int(parsed.get("output_tokens") or 0)
    denom_cache = tot_in + tot_cache
    cache_hit_pct = round((tot_cache / denom_cache) * 100.0, 1) if denom_cache > 0 else 0.0
    ok_rate = round(((tool_count - error_count) / tool_count) * 100.0, 1) if tool_count > 0 else 100.0
    deliv_cnt = len(deliverables)
    tokens_per_deliv = int(round((tot_in + tot_out) / deliv_cnt)) if deliv_cnt > 0 else None

    roi = {
        "models": _format_model_rows(model_stats),
        "total_input_tokens": tot_in,
        "total_cache_read_tokens": tot_cache,
        "total_output_tokens": tot_out,
        "cache_hit_pct": cache_hit_pct,
        "tool_duration_ms": tool_duration_ms,
        "wall_duration_ms": total_duration_ms,
        "deliverable_count": deliv_cnt,
        "deliverables": deliverables[:12],
        "tool_success_rate_pct": ok_rate,
        "tokens_per_deliverable": tokens_per_deliv,
    }
    period_roi = (
        build_period_roi(
            domain=domain,
            brain_dir=bdir,
            runtime_convs=rt_convs,
            days=int(roi_days or 7),
            domain_only=domain_only,
            _precomputed_sessions=all_sessions,
        )
        if include_period_roi
        else None
    )

    clean_sessions = (
        [
            {
                "id": s["id"],
                "title": s["title"],
                "updated_at": s["updated_at"],
                "status": s["status"],
                "task_state": s["task_state"],
                "tool_count": s["tool_count"],
                "has_subagent": s["has_subagent"],
                "domain_match": s["domain_match"],
                "is_dev_workspace": s["is_dev_workspace"],
                "is_active_live": s.get("is_active_live", False),
                "source": s["source"],
            }
            for s in sessions
        ]
        if include_sessions
        else None
    )

    return {
        "conversation_id": cid,
        "title": _trunc(title, 80),
        "domain_match": cls_info["domain_match"] or bool(rt_active and int(rt_active.get("domain_hits") or 0) > 0),
        "is_dev_workspace": cls_info["is_dev_workspace"],
        "fallback_all": fallback_all,
        "follow_live": bool(follow_live),
        "synced_at": _now_iso_str(),
        "source": source,
        "status": overall_status,
        "summary": {
            "model": parsed.get("model") or "",
            "turn_count": len(turns),
            "tool_count": tool_count,
            "error_count": error_count,
            "subagent_count": subagent_count,
            "skills_loaded": skills_loaded,
            "rules_loaded": rules_loaded,
            "total_duration_ms": total_duration_ms,
        },
        "roi": roi,
        "period_roi": period_roi,
        "sessions": clean_sessions,
        "flow_groups": _build_flow_groups(turns, title),
        "turns": turns,
    }
