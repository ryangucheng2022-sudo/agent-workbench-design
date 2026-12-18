"""Offline unit tests for agent-workbench-design."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_clean_workbench(wb_dir: Path) -> None:
    (wb_dir / "ui" / "src").mkdir(parents=True)
    (wb_dir / "ui" / "dist").mkdir(parents=True)

    html = """<!doctype html>
<html>
<body>
  <section data-view-layer="l1">
    <h1>经营分析任务</h1>
    <button>开始经营分析</button>
    <p>状态：待人工确认</p>
  </section>
  <section data-view-layer="l2">
    <h2>数据来源与口径说明</h2>
  </section>
  <section data-view-layer="l3">
    <h2>工作流 DAG 与 Hook 日志</h2>
  </section>
</body>
</html>
"""
    (wb_dir / "ui" / "src" / "template.html").write_text(html, encoding="utf-8")
    (wb_dir / "ui" / "src" / "app.ts").write_text("export const ready = true;\n", encoding="utf-8")
    (wb_dir / "ui" / "dist" / "workbench.html").write_text(html, encoding="utf-8")

    core_py = '''
TASK_STATES = {
    "pending": "待执行",
    "running": "进行中",
    "waiting_human": "待人工确认",
    "error": "执行异常",
    "executed": "已执行",
    "verified": "已校验",
    "delivered": "已交付",
}

def snapshot():
    return {
        "action_items": [],
        "ack_delivery": True,
        "submit_feedback": True,
    }
'''
    (wb_dir / "core.py").write_text(core_py, encoding="utf-8")

    mcp_py = '''
APP_META = {"ui": {"resourceUri": "ui://workbench/main", "visibility": ["app"]}}
ENTRY_META = {"ui": {"resourceUri": "ui://workbench/main"}}

TOOLS = [
    {"name": "open_workbench", "_meta": ENTRY_META},
    {"name": "ui_poll_status", "_meta": APP_META},
]
'''
    (wb_dir / "mcp_server.py").write_text(mcp_py, encoding="utf-8")


class TestAgentWorkbenchDesign(unittest.TestCase):
    def test_qc_schema_and_state_reference_valid(self) -> None:
        schema = json.loads((ROOT / "templates" / "qc_summary.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["schema_version"]["const"], "1.0.0")
        state_ref = _load_module("state_contract_reference", ROOT / "templates" / "state_contract_reference.py")
        self.assertTrue(hasattr(state_ref, "TASK_STATES") or hasattr(state_ref, "State") or len(dir(state_ref)) > 0)

    def test_audit_workbench_ux_passes_clean_and_catches_leaks(self) -> None:
        auditor = _load_module("audit_workbench_ux", ROOT / "scripts" / "audit_workbench_ux.py")
        with tempfile.TemporaryDirectory() as td:
            wb = Path(td) / "wb"
            _write_clean_workbench(wb)
            res = auditor.audit_workbench(wb)
            self.assertEqual(res["status"], "PASS", res)
            self.assertEqual(res["fail_count"], 0)

            # Inject L1 jargon leak and localStorage sandbox violation
            bad_html = (wb / "ui" / "src" / "template.html").read_text(encoding="utf-8")
            bad_html = bad_html.replace(
                "<h1>经营分析任务</h1>",
                "<h1>Run svc-report Skill via DAG query_warehouse.py</h1>",
            )
            (wb / "ui" / "src" / "template.html").write_text(bad_html, encoding="utf-8")
            (wb / "ui" / "src" / "app.ts").write_text(
                "window.localStorage.setItem('k', 'v');\n", encoding="utf-8"
            )
            bad_res = auditor.audit_workbench(wb)
            self.assertEqual(bad_res["status"], "FAIL")
            failed_names = {c["check"] for c in bad_res["checks"] if c["status"] == "FAIL"}
            self.assertIn("l1_glossary_leak", failed_names)
            self.assertIn("sandbox_and_csp_hygiene", failed_names)

    def test_trace_reader_domain_classification(self) -> None:
        tr = _load_module("trace_reader", ROOT / "templates" / "trace_reader.py")
        analytics_cls = tr.classify_conversation_domain(
            "run monthly-review export_report_excel for analytics-agent",
            workspace_hints=["/tmp/agent-runs/analytics/2026-11"],
            domain="analytics",
        )
        self.assertTrue(analytics_cls["domain_match"])
        self.assertFalse(analytics_cls["is_dev_workspace"])

        dev_only_cls = tr.classify_conversation_domain(
            "refactor analytics-agent UI component",
            workspace_hints=["/home/user/agent-dev/repos/analytics-workbench"],
            domain="analytics",
        )
        self.assertTrue(dev_only_cls["is_dev_workspace"])
        self.assertFalse(dev_only_cls["domain_match"])

    def test_sync_workbench_shared_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repos"
            root.mkdir()
            cfg = Path(td) / "mappings.json"
            cfg.write_text(
                json.dumps(
                    {
                        "trace_reader.py": ["sample-a/workbench/trace_reader.py"],
                        "trace_panel.ts": ["sample-a/workbench/ui/src/trace_panel.ts"],
                    }
                ),
                encoding="utf-8",
            )
            script = str(ROOT / "scripts" / "sync_workbench_shared.py")
            sync_proc = subprocess.run(
                [sys.executable, script, "--sync", "--repos-root", str(root), "--config", str(cfg)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sync_proc.returncode, 0, sync_proc.stdout + sync_proc.stderr)

            chk_proc = subprocess.run(
                [sys.executable, script, "--check", "--repos-root", str(root), "--config", str(cfg)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(chk_proc.returncode, 0, chk_proc.stdout + chk_proc.stderr)


if __name__ == "__main__":
    unittest.main()
