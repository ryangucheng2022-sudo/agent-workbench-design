# agent-workbench-design

[中文文档](README.zh-CN.md)

UX architecture specification, **3-layer progressive disclosure model (L1 Business / L2 Audit / L3 Developer)**, **7-state HITL lifecycle contract**, and **static AST/HTML sandbox auditor** for building enterprise AI Agent workbenches (MCP Apps / Web UI).

> Core Principle: **Great agent architectures serve capabilities; great agent workbenches serve business users. Builders understand the tech; users only need to understand the business.**

## What This Toolkit Solves

1. **Zero Technical Jargon Leakage on L1**: Business users see tasks, progress, required actions, and verified deliverables — never raw script names (`*.py`), `DAG`, `MCP`, `Hook`, `Skill`, or internal service IDs. `scripts/audit_workbench_ux.py` statically scans both `template.html` (`data-view-layer="l1"`) and `core.py` AST constants.
2. **Honest 7-State Machine (`pending` → `running` → `waiting_human` / `error` → `executed` → `verified` → `delivered`)**: Separates *process stopped* from *QC verified* (`qc_summary.json`) and *human accepted* (`delivery_ack`). Never marks an unverified stop as `delivered`.
3. **MCP App Sandbox & Tool Budget Hygiene**: Enforces no `localStorage`/`sessionStorage`/`indexedDB`/external CDN tags, `< 10 MiB` single-file dist HTML, and `<= 2` model-visible tools (with interactive UI tools marked `visibility: ["app"]`).
4. **Shared Runtime Trace & ROI Templates (`templates/`)**: Includes `trace_reader.py` (Antigravity `transcript.jsonl` + Hook trace parser with latency/token/ROI aggregation), `trace_panel.ts`, `state_contract_reference.py`, `qc_summary.schema.json`, and `scripts/sync_workbench_shared.py`.

## Repository Structure

```text
agent-workbench-design/
├── SKILL.md                             # Main UX design spec & 4-step workflow
├── references/
│   ├── ux-controls-and-layout.md        # Narrow pane layouts, controls, server-side file pickers
│   ├── business-glossary-rules.md       # Business-to-tech terminology mapping & DOM layer tags
│   └── state-machine-and-hitl.md        # 7-state FSM, dual source-of-truth & HITL schema
├── scripts/
│   ├── audit_workbench_ux.py            # 7-check static HTML + AST UX/sandbox/MCP auditor
│   └── sync_workbench_shared.py         # SSOT hash checker & sync tool for shared trace modules
├── templates/
│   ├── l3_canvas_layout_spec.md         # Non-crowded DAG layout baseline metrics
│   ├── qc_summary.schema.json           # Verification receipt JSON Schema
│   ├── state_contract_reference.py      # Minimal 7-state Python reference
│   ├── trace_reader.py                  # Transcript & Hook trace/ROI parser
│   └── trace_panel.ts                   # L3 Trace & ROI frontend controller
└── tests/
    └── test_workbench_kit.py            # Offline unit tests
```

## Quick Start

```bash
# Audit an existing workbench directory
python3 scripts/audit_workbench_ux.py --workbench-dir /path/to/workbench

# Sync or verify shared trace modules across your workbench repos
python3 scripts/sync_workbench_shared.py --check --repos-root /path/to/repos --config mappings.json

# Run self-tests (Python 3.10+, stdlib only)
python3 -m unittest discover -s tests -v
```

## License

MIT License — see [LICENSE](LICENSE).
