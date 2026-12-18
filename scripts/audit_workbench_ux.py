#!/usr/bin/env python3
"""Static UX, glossary-leakage, 7-state, and MCP App sandbox auditor for Agent workbenches."""
from __future__ import annotations

import argparse
import ast
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

L1_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("大写技术层标签(ORCHESTRATOR/SOURCE/ENGINE/GATE)", re.compile(r"\b(?:ORCHESTRATOR|SOURCE|ENGINE|GATE)\b")),
    ("Python 脚本文件名(.py)", re.compile(r"\b[a-zA-Z0-9_]+\.py\b")),
    ("内部技能标识符(internal-*/svc-*/ops-*/agent-*)", re.compile(r"\b(?:internal|svc|ops|agent)-[a-z0-9-]+\b")),
    ("英文研发术语(DAG/Hook/MCP/Skill/Prompt)", re.compile(r"\b(?:DAG|Hook|MCP|Skill|Prompt)\b", re.IGNORECASE)),
    ("研发流程词(泳道/门禁/路由/契约)", re.compile(r"(?:泳道|门禁|路由|契约)")),
]

REQUIRED_SEVEN_STATES = (
    "pending",
    "running",
    "waiting_human",
    "error",
    "executed",
    "verified",
    "delivered",
)

SANDBOX_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("localStorage", re.compile(r"\blocalStorage\b")),
    ("sessionStorage", re.compile(r"\bsessionStorage\b")),
    ("indexedDB", re.compile(r"\bindexedDB\b")),
    ("input[type=file]", re.compile(r"<input\b[^>]*type=[\"']file[\"']", re.IGNORECASE)),
]

EXTERNAL_RESOURCE_RE = re.compile(
    r"<(?:script|link|img|iframe)\b[^>]*(?:src|href)=[\"']https?://",
    re.IGNORECASE,
)


class _L1TextExtractor(HTMLParser):
    """Extract visible static text outside <script>/<style> and outside data-view-layer='l2'|'l3'."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.layer_stack: list[tuple[str, str | None]] = []
        self.l1_chunks: list[str] = []
        self.layers_seen: set[str] = set()

    def _current_layer(self) -> str:
        for _, layer in reversed(self.layer_stack):
            if layer:
                return layer
        return "l1"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tlow = tag.lower()
        if tlow in {"script", "style"}:
            self.skip_depth += 1
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        layer = attr_map.get("data-view-layer")
        if layer:
            self.layers_seen.add(layer.lower())
        self.layer_stack.append((tlow, layer.lower() if layer else None))

    def handle_endtag(self, tag: str) -> None:
        tlow = tag.lower()
        if tlow in {"script", "style"} and self.skip_depth > 0:
            self.skip_depth -= 1
        for i in range(len(self.layer_stack) - 1, -1, -1):
            if self.layer_stack[i][0] == tlow:
                del self.layer_stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        txt = data.strip()
        if not txt:
            return
        if self._current_layer() == "l1":
            self.l1_chunks.append(txt)


def _str_const(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _collect_docstring_ids(tree: ast.AST) -> set[int]:
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.body:
                first = node.body[0]
                if isinstance(first, ast.Expr) and _str_const(first.value) is not None:
                    doc_ids.add(id(first.value))
    return doc_ids


def _collect_module_vars(tree: ast.Module) -> dict[str, ast.expr]:
    env: dict[str, ast.expr] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    env[tgt.id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            env[stmt.target.id] = stmt.value
    return env


def _collect_core_symbols_and_strings(tree: ast.AST) -> tuple[set[str], set[str]]:
    doc_ids = _collect_docstring_ids(tree)
    symbols: set[str] = set()
    strings: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        elif isinstance(node, ast.Name):
            symbols.add(node.id)
        elif isinstance(node, ast.Attribute):
            symbols.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            strings.add(node.value)
    return symbols, strings


def _extract_dynamic_l1_texts(module_vars: dict[str, ast.expr]) -> list[tuple[str, str]]:
    texts: list[tuple[str, str]] = []
    ts_expr = module_vars.get("TASK_STATES")
    if isinstance(ts_expr, ast.Dict):
        for k_node, v_node in zip(ts_expr.keys, ts_expr.values):
            state_key = _str_const(k_node)
            if state_key and isinstance(v_node, ast.Dict):
                for sub_k, sub_v in zip(v_node.keys, v_node.values):
                    sub_key = _str_const(sub_k)
                    sub_val = _str_const(sub_v)
                    if sub_key in {"label", "desc"} and sub_val:
                        texts.append((f"TASK_STATES.{state_key}.{sub_key}", sub_val))

    stage_expr = module_vars.get("BUSINESS_STAGE_ORDER")
    if isinstance(stage_expr, (ast.Tuple, ast.List)):
        for idx, elt in enumerate(stage_expr.elts):
            if isinstance(elt, (ast.Tuple, ast.List)) and len(elt.elts) >= 3:
                sid = _str_const(elt.elts[0]) or f"idx_{idx}"
                title = _str_const(elt.elts[1])
                subtitle = _str_const(elt.elts[2])
                if title:
                    texts.append((f"BUSINESS_STAGE_ORDER.{sid}.title", title))
                if subtitle:
                    texts.append((f"BUSINESS_STAGE_ORDER.{sid}.subtitle", subtitle))
    return texts


def _eval_meta_flags(
    expr: ast.expr | None,
    module_vars: dict[str, ast.expr],
    depth: int = 0,
) -> tuple[bool, bool]:
    """Return (is_app_only, has_resource_uri) from an AST _meta expression."""
    if expr is None or depth > 5:
        return False, False
    if isinstance(expr, ast.Name):
        target = module_vars.get(expr.id)
        return _eval_meta_flags(target, module_vars, depth + 1) if target is not None else (False, False)
    if not isinstance(expr, ast.Dict):
        return False, False

    is_app_only = False
    has_resource_uri = False
    for k_node, v_node in zip(expr.keys, expr.values):
        key = _str_const(k_node)
        if key == "resourceUri":
            has_resource_uri = True
        elif key == "visibility" and isinstance(v_node, (ast.List, ast.Tuple)):
            vis_vals = [_str_const(elt) for elt in v_node.elts]
            if vis_vals and all(v == "app" for v in vis_vals):
                is_app_only = True
        elif isinstance(v_node, (ast.Dict, ast.Name)):
            sub_app, sub_uri = _eval_meta_flags(v_node, module_vars, depth + 1)
            is_app_only = is_app_only or sub_app
            has_resource_uri = has_resource_uri or sub_uri
    return is_app_only, has_resource_uri


def _extract_mcp_tools(tree: ast.Module) -> list[tuple[str, bool, bool]]:
    """Extract (tool_name, is_app_only, has_resource_uri) via AST."""
    module_vars = _collect_module_vars(tree)
    tools: list[tuple[str, bool, bool]] = []

    def _consume_tool_list(seq: ast.List | ast.Tuple) -> None:
        for elt in seq.elts:
            if not isinstance(elt, ast.Dict):
                continue
            t_name = ""
            meta_expr: ast.expr | None = None
            for k_node, v_node in zip(elt.keys, elt.values):
                k = _str_const(k_node)
                if k == "name":
                    t_name = _str_const(v_node) or ""
                elif k in {"_meta", "meta"}:
                    meta_expr = v_node
            if t_name:
                is_app, has_uri = _eval_meta_flags(meta_expr, module_vars)
                tools.append((t_name, is_app, has_uri))

    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fname = stmt.name.lower()
            if "tools_def" in fname or "list_tools" in fname:
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Return) and isinstance(sub.value, (ast.List, ast.Tuple)):
                        _consume_tool_list(sub.value)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id.upper() in {"TOOLS", "TOOLS_DEFINITION"}:
                    if isinstance(stmt.value, (ast.List, ast.Tuple)):
                        _consume_tool_list(stmt.value)

    if not tools:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call):
                        func_name = ast.unparse(dec.func)
                        if "tool" in func_name.lower():
                            t_name = node.name
                            meta_expr = None
                            for kw in dec.keywords:
                                if kw.arg == "name":
                                    t_name = _str_const(kw.value) or t_name
                                elif kw.arg in {"meta", "_meta"}:
                                    meta_expr = kw.value
                            is_app, has_uri = _eval_meta_flags(meta_expr, module_vars)
                            tools.append((t_name, is_app, has_uri))
    return tools


def audit_workbench(workbench_dir: Path) -> dict[str, Any]:
    """Run all 7 deterministic UX & architecture checks on a workbench directory."""
    checks: list[dict[str, Any]] = []

    def add(cid: str, status: str, detail: str, evidence: list[str] | None = None) -> None:
        checks.append({
            "check": cid,
            "status": status,
            "detail": detail,
            "evidence": evidence or [],
        })

    template_path = workbench_dir / "ui" / "src" / "template.html"
    app_ts_path = workbench_dir / "ui" / "src" / "app.ts"
    dist_html_path = workbench_dir / "ui" / "dist" / "workbench.html"
    core_py_path = workbench_dir / "core.py"
    mcp_py_path = workbench_dir / "mcp_server.py"

    # 1. L1 glossary leak & 2. Three-layer views
    if not template_path.is_file():
        add("l1_glossary_leak", "FAIL", f"缺少前端模板文件: {template_path}")
        add("three_layer_views", "FAIL", f"缺少前端模板文件: {template_path}")
    else:
        tpl_text = template_path.read_text(encoding="utf-8")
        extractor = _L1TextExtractor()
        extractor.feed(tpl_text)
        l1_text = "\n".join(extractor.l1_chunks)

        leaks: list[str] = []
        for label, pat in L1_FORBIDDEN_PATTERNS:
            matches = sorted(set(pat.findall(l1_text)))
            if matches:
                leaks.append(f"{label}: {', '.join(matches[:6])}")

        if leaks:
            add("l1_glossary_leak", "FAIL", f"L1 默认业务区发现 {len(leaks)} 类技术术语泄漏", leaks)
        else:
            add("l1_glossary_leak", "PASS", "L1 默认业务区静态文本零技术词泄漏")

        missing_layers = [lyr for lyr in ("l1", "l2", "l3") if lyr not in extractor.layers_seen]
        if missing_layers:
            add(
                "three_layer_views",
                "FAIL",
                f"template.html 缺少三层视图标记 data-view-layer: {', '.join(missing_layers)}",
                sorted(extractor.layers_seen),
            )
        else:
            add("three_layer_views", "PASS", "已声明完整三层同源视图 (l1 / l2 / l3)")

    # 3. Seven-state contract, 4. HITL/delivery & 5. Dynamic L1 copy leak in core.py (AST)
    if not core_py_path.is_file():
        add("seven_state_contract", "FAIL", f"缺少后端核心文件: {core_py_path}")
        add("hitl_and_delivery", "FAIL", f"缺少后端核心文件: {core_py_path}")
        add("l1_dynamic_copy_leak", "FAIL", f"缺少后端核心文件: {core_py_path}")
    else:
        core_text = core_py_path.read_text(encoding="utf-8")
        try:
            core_tree = ast.parse(core_text)
        except SyntaxError as exc:
            add("seven_state_contract", "FAIL", f"core.py 存在语法错误: {exc}")
            add("hitl_and_delivery", "FAIL", f"core.py 存在语法错误: {exc}")
            add("l1_dynamic_copy_leak", "FAIL", f"core.py 存在语法错误: {exc}")
        else:
            core_vars = _collect_module_vars(core_tree)
            symbols, strings = _collect_core_symbols_and_strings(core_tree)

            ts_expr = core_vars.get("TASK_STATES")
            if isinstance(ts_expr, ast.Dict):
                ts_keys = {k for k in (_str_const(kn) for kn in ts_expr.keys) if k}
                missing_states = [st for st in REQUIRED_SEVEN_STATES if st not in ts_keys]
            else:
                missing_states = [st for st in REQUIRED_SEVEN_STATES if st not in strings]

            if missing_states:
                add("seven_state_contract", "FAIL", f"core.py 缺少标准 7 态定义: {', '.join(missing_states)}")
            else:
                add("seven_state_contract", "PASS", "core.py 已通过 AST 校验定义完整 7 态状态机")

            hitl_signals = ["action_items", "waiting_human", "ack_delivery", "submit_feedback"]
            tokens = symbols | strings
            missing_hitl = [sig for sig in hitl_signals if not any(sig in tok for tok in tokens)]
            if missing_hitl:
                add("hitl_and_delivery", "FAIL", f"core.py 缺少人机协同/验收闭环能力: {', '.join(missing_hitl)}")
            else:
                add("hitl_and_delivery", "PASS", "已具备待人工处理、成果验收与问题单闭环")

            dyn_texts = _extract_dynamic_l1_texts(core_vars)
            dyn_leaks: list[str] = []
            for loc, txt in dyn_texts:
                for label, pat in L1_FORBIDDEN_PATTERNS:
                    matches = sorted(set(pat.findall(txt)))
                    if matches:
                        dyn_leaks.append(f"{loc} -> {label}: {', '.join(matches[:4])}")
            if dyn_leaks:
                add("l1_dynamic_copy_leak", "WARN", f"动态 L1 阶段/状态文案发现 {len(dyn_leaks)} 处潜在技术词", dyn_leaks)
            elif dyn_texts:
                add("l1_dynamic_copy_leak", "PASS", f"已扫描 {len(dyn_texts)} 条动态 L1 阶段/状态文案，零技术词泄漏")
            else:
                add("l1_dynamic_copy_leak", "PASS", "未定义模块级 TASK_STATES/BUSINESS_STAGE_ORDER 文案表")

    # 6. Sandbox & CSP hygiene
    sandbox_issues: list[str] = []
    for p in (template_path, app_ts_path, dist_html_path):
        if not p.is_file():
            continue
        content = p.read_text(encoding="utf-8")
        if EXTERNAL_RESOURCE_RE.search(content):
            sandbox_issues.append(f"{p.name}: 存在外链 http(s):// 资源标签")
        for label, pat in SANDBOX_FORBIDDEN_PATTERNS:
            if pat.search(content):
                sandbox_issues.append(f"{p.name}: 使用了沙箱禁用 API ({label})")
        if p == dist_html_path and p.stat().st_size >= 10 * 1024 * 1024:
            sandbox_issues.append(f"{p.name}: 体积超过 10 MiB 上限")

    if not dist_html_path.is_file():
        sandbox_issues.append("缺少已构建的单文件产物 ui/dist/workbench.html")

    if sandbox_issues:
        add("sandbox_and_csp_hygiene", "FAIL", "MCP App 沙箱或 CSP 合规检查未通过", sandbox_issues)
    else:
        add("sandbox_and_csp_hygiene", "PASS", "通过 CSP、无外部资源、无 localStorage/假上传与 10 MiB 体积校验")

    # 7. Model tool budget in mcp_server.py (AST)
    if not mcp_py_path.is_file():
        add("model_tool_budget", "FAIL", f"缺少 MCP Server 文件: {mcp_py_path}")
    else:
        mcp_text = mcp_py_path.read_text(encoding="utf-8")
        try:
            mcp_tree = ast.parse(mcp_text)
        except SyntaxError as exc:
            add("model_tool_budget", "FAIL", f"mcp_server.py 存在语法错误: {exc}")
        else:
            tools = _extract_mcp_tools(mcp_tree)
            model_visible = [name for name, app_only, _ in tools if not app_only]
            app_only_tools = [name for name, app_only, _ in tools if app_only]
            has_uri_entry = any(has_uri for _, _, has_uri in tools)

            if not tools:
                add("model_tool_budget", "FAIL", "mcp_server.py 未解析到任何有效工具定义")
            elif not has_uri_entry:
                add("model_tool_budget", "FAIL", "mcp_server.py 未声明带 resourceUri 的入口工具")
            elif len(model_visible) > 2:
                add(
                    "model_tool_budget",
                    "FAIL",
                    f"模型可见工具数 {len(model_visible)} 超过上限 2 个",
                    model_visible,
                )
            elif len(app_only_tools) == 0:
                add("model_tool_budget", "WARN", f"模型可见工具 {len(model_visible)} 个，但未检测到 app-only 内部工具")
            else:
                add(
                    "model_tool_budget",
                    "PASS",
                    f"模型可见工具 {len(model_visible)} 个 ({', '.join(model_visible)}) <= 2，"
                    f"app-only 内部工具 {len(app_only_tools)} 个",
                )

    fail_count = sum(1 for c in checks if c["status"] == "FAIL")
    warn_count = sum(1 for c in checks if c["status"] == "WARN")
    pass_count = sum(1 for c in checks if c["status"] == "PASS")
    overall = "FAIL" if fail_count else ("WARN" if warn_count else "PASS")
    return {
        "status": overall,
        "workbench_dir": str(workbench_dir),
        "pass_count": pass_count,
        "warn_count": warn_count,
        "fail_count": fail_count,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit Agent workbench UX & architecture contracts")
    parser.add_argument("--workbench-dir", required=True, help="Path to plugin workbench/ directory")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args()

    report = audit_workbench(Path(args.workbench_dir).expanduser().resolve())
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"[WORKBENCH UX AUDIT] status={report['status']} "
            f"(PASS={report['pass_count']}, WARN={report['warn_count']}, FAIL={report['fail_count']})"
        )
        for c in report["checks"]:
            print(f"  [{c['status']}] {c['check']}: {c['detail']}")
            for ev in c.get("evidence") or []:
                print(f"      - {ev}")
    return 1 if report["fail_count"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
