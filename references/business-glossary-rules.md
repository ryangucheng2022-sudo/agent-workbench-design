# 业务语言与技术语言映射规范

## 1. 核心术语映射表（L1 必须使用左侧业务术语）

### 1.1 跨工作台通用映射

| 业务术语（L1 默认展示） | 技术术语（仅限 L2/L3 或后端代码） |
|---|---|
| 业务工作台入口 | 工作台资源挂载 (`ui://...` / `ENTRYPOINT_TOOL_META`) |
| 任务确认 | 意图与前置检查 (`ORCHESTRATOR`) |
| 数据可用性检查 | 环境与数仓就绪检查 (`node_env_gate`) |
| 数据准备 / 源表扫描 | 多源数据接入 (`SOURCE`) |
| 质量检查 / 结果校验 | 质量门禁校核 (`GATE`) |
| 报告 / 底稿交付 | 多端产物交付 (`delivery`) |
| 历史与成果 | 执行日志与产物 (`runtime`) |
| 服务状态 / 数据与服务状态 | 环境体检 (`doctor`) |

### 1.2 经营分析工作台映射示例

| 业务术语（L1 默认展示） | 技术术语（仅限 L2/L3 或后端代码） |
|---|---|
| 经营分析任务 | 分析场景与期间参数 |
| 常用分析场景 | 快捷场景预设 |
| 分析类型 | 任务模式 (`org_report` / `special_topic` / `quick_query`) |
| 查看发给助手的完整要求（高级） | 标准指令预览 (`promptPreview`) |
| 任务确认 | 意图与门禁 / 多维意图路由 (`analytics-orchestrator`) |
| 经营数据准备 | 多源数据接入 (`SOURCE`) |
| 获取经营数据 | 企业数据仓库抽数 (`query_warehouse.py`) |
| 补充业务台账 | 外部台账与上游契约 (`node_src_ext`) |
| 专项经营分析 | 专业分析引擎 (`ENGINE`) |
| 财务经营分析 | 财务经营与 PVM 引擎 (`svc-financial-analysis`) |
| 客户经营分析 | 客户管理与 4Q 引擎 (`svc-cust-review`) |
| 产品创新分析 | 产品创新与研发引擎 (`svc-prod-innovation`) |
| 运营管理分析 | 运营管理引擎 (`svc-ops-*`) |
| 渠道与对标分析 | 渠道与友商对标 (`svc-channel-analysis`) |
| 经营结果与质量检查 | 质量门禁校核 (`GATE`) |
| 数据口径与勾稽检查 | 口径与勾稽一致性门禁 (`audit_knowledge.py`) |
| 报表格式与排版检查 | Excel & PPT 自动化质检 (`excel_qc.py`) |
| 经营报告编制 | 多端产物交付 (`delivery`) |
| 开始经营分析 | 在当前对话启动 |

## 2. DOM 分层标记约定

- 所有仅面向业务审计（L2）的容器必须标记 `data-view-layer="l2"`；
- 所有面向开发者调试（L3）的容器（如工作流 DAG 画布、节点检查器、原始参数日志、IT 排查命令）必须标记 `data-view-layer="l3"`；
- 所有默认业务区（L1）或无 `data-view-layer` 的可见静态文本，以及动态注入 L1 的阶段/状态文案（如 `TASK_STATES` / `BUSINESS_STAGE_ORDER`），严禁出现以下词元（由 `audit_workbench_ux.py` 自动扫描拦截）：
  - `ORCHESTRATOR`、`SOURCE`、`ENGINE`、`GATE`
  - `\.py\b`（如 `doctor.py`、`excel_qc.py`、`query_warehouse.py`）
  - `\b(?:internal|svc|ops|agent)-[a-z0-9-]+\b`（如 `svc-org-review`、`ops-cost-engine`、`internal-skill-architect`）
  - `\bDAG\b`、`Hook`、`MCP`、`Skill`、`Prompt`（不区分大小写）
  - `泳道`、`门禁`、`路由`、`契约`（L1 标题、按钮及状态描述中禁止使用）
