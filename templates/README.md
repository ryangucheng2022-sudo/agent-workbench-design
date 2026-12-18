# Agent Workbench Templates（骨架与契约说明）

本目录用于存放经双工作台（`analytics-workbench` 与 `finance-workbench`）实盘验证后沉淀的公共工作台骨架与 JSON 契约。

## 1. 质检回执最小契约 (`qc_summary.json`)

各业务脚本或 `excel_qc.py` 在交付目录可选输出 `qc_summary.json`，工作台据此将任务状态从 `executed` 晋升为 `verified`：

```json
{
  "schema_version": "1.0.0",
  "status": "PASS",
  "checked_at": "2026-12-08T10:30:00+08:00",
  "checks": [
    {
      "name": "数据口径与勾稽检查",
      "status": "PASS",
      "detail": "跨维度汇总残差 < 1.0 K元，单位 K元/K颗 标注完整"
    },
    {
      "name": "Excel 格式与公式检查",
      "status": "PASS",
      "detail": "excel_qc.py 全绿，含口径说明 Sheet"
    }
  ],
  "anomalies": []
}
```

## 2. 跨工作台单一事实源（SSOT）共享模块

经 `analytics-workbench` 与 `finance-workbench` 双工作台实盘验证后，以下实时 Trace 与 Agent ROI 模块已抽离至本目录统一维护，禁止在下游副本分叉修改：

- [`trace_reader.py`](./trace_reader.py)：Transcript + Hook 实时读取、`build_agent_trace` 与 `build_period_roi` 聚合引擎（支持 `include_period_roi` / `include_sessions` 按需裁剪）；
- [`trace_panel.ts`](./trace_panel.ts)：L3 「Agent 执行 Trace & ROI」前端控制器（`createTracePanelController`，带 `sessions`/`period_roi` 周期缓存与 `12` 次/约 15 秒全量刷新）。

同步与门禁校验命令：

```bash
python3 scripts/sync_workbench_shared.py --sync
python3 scripts/sync_workbench_shared.py --check
```
