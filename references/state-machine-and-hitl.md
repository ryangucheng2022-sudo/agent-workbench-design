# 7 态状态机、双源真源与人机协同（HITL）协议

## 1. 标准 7 态状态机

| 状态枚举 (`state`) | 中文标签 | 业务含义 | 合法前置状态 |
|---|---|---|---|
| `pending` | 待执行 | 任务或阶段尚未开始 | 初始态 |
| `running` | 进行中 | Agent 正在执行当前阶段 | `pending`, `waiting_human`, `error` |
| `waiting_human` | 待人工确认 | 缺少外部台账、遇到 `ask_question` 或需要业务确认口径 | `pending`, `running`, `executed` |
| `error` | 执行异常 | 工具报错、数仓断连或质检失败阻断 | `running`, `executed` |
| `executed` | 已执行 | 报告/底稿已生成，但尚未获得质检通过回执 | `running` |
| `verified` | 已校验 | 质检脚本或 `qc_summary.json` 明确返回 PASS/WARN（无 FAIL） | `executed`, `running` |
| `delivered` | 已交付 | 成果齐套且经过业务人员验收确认（或已签发） | `verified`, `executed` |

> **铁律**：`Stop` 事件只能证明本轮工具调用结束，**严禁在无质检回执时直接将状态设为 `delivered` 或 `verified`**。

## 2. 双源状态真源

1. **被动 Hook 观测（实时过程）**：
   - `PreToolUse` → `running`；
   - 检测到 `ask_question` / 人工询问 → `waiting_human`；
   - `PostToolUse` 带 `error` → `error`；
   - `PostToolUse` 质检脚本成功（如 `excel_qc.py`、`verify_ppt.py`）→ 标记 `qc_observed = True`。
2. **主动目录证据与质检回执（客观结果）**：
   - 扫描目标运行目录文件（`.xlsx`, `.pptx`, `.html`, `.pdf`）；
   - 读取可选 `qc_summary.json`（若 `status == "PASS"` → `verified`；`status == "FAIL"` → `error` 并生成 `HumanActionItem`）；
   - 读取 `delivery_acks`（人工确认验收记录）→ `delivered`。

## 3. L1 / L2 / L3 同源数据结构

后端一次返回完整工作流快照，前端按视图层裁剪渲染：
- `overall_state` / `overall_state_label`：7 态全局状态；
- `business_stages[]`（L1）：5 个业务阶段 `{ id, title, subtitle, state, state_label, summary, progress_pct }`；
- `action_items[]`（L1/L2）：待我处理清单（见第 4 节）；
- `deliverable_cards[]`（L1/L2）：`{ id, title, purpose, format, state, state_label, path, uri, qc_status }`；
- `audit_summary`（L2）：`{ data_sources[], caliber_rules[], qc_checks[], anomalies[] }`；
- `lanes[] / nodes[] / edges[]`（L3）：底层 5 泳道 DAG、Skill/脚本名、耗时 `total_ms` 与原始事件。

## 4. `HumanActionItem`（待我处理）契约

```json
{
  "id": "act_missing_sales_sheet",
  "phase": "data_prep",
  "severity": "warn",
  "title": "请确认销售预测台账版本",
  "description": "当前目录未检测到最新在线导出台账，可一键同步或使用最近归档快照继续。",
  "blocking": false,
  "action_type": "confirm_or_attach",
  "cta_label": "使用归档快照继续",
  "cta_prompt": "请使用最近归档的销售预测台账快照继续 2026-11 月度经营分析。"
}
```

## 5. 验收与问题反馈闭环

- 业务人员点击「确认成果可用」调用 `<domain>_ui_ack_delivery`（如经营分析 `analytics_ui_ack_delivery`、管报核算 `finance_ui_ack_delivery`）→ 写入 `PLUGIN_DATA`（及可选目录 `delivery_ack.json`）→ 状态跃迁为 `delivered`。
- 业务人员点击「反馈口径或报告问题」调用 `<domain>_ui_submit_feedback`（如 `analytics_ui_submit_feedback` / `finance_ui_submit_feedback`）→ 落盘符合 `contracts/issue.schema.json` 的 `ISSUE-YYYYMMDD-NNN.json` 至 `~/Documents/Agent-Runs/runtime-issues/`。
