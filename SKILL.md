---
name: agent-workbench-design
description: 企业级 Agent 业务工作台（MCP App / Web UI）的交互设计、状态机契约与静态验收技能。当需要新建、重构或评审面向非研发业务人员的 Agent 可视化工作台、设计 L1/L2/L3 三层视图、将技术工作流转译为业务语言、定义 7 态执行与人机协同状态机、或对工作台做静态门禁检查时使用。
metadata:
  author: "ryan.song"
  repository: "https://github.com/ryangucheng2022-sudo/agent-workbench-design"
---
# Agent Workbench Design | 企业级 Agent 业务工作台设计规范

> **核心信条**：**好的 Agent 架构面向专业能力，好的 Agent 工作台面向业务人员。建设者需要理解技术，使用者只需要理解业务。**

---

## 1. 六大设计原则

1. **业务场景化**：按使用者的工作任务组织入口，用户选择的是**业务场景**，Agent 调度的是专业能力；不要求用户理解或手动拼装 Skill/脚本。
2. **业务语言化**：默认界面使用业务人员熟悉的专业术语，严禁裸露技术标识符、脚本文件名或内部架构概念。
3. **技术封装化**：将指令预览、参数调试、DAG 拓扑与工具日志折叠或下沉至专家/开发视图，默认界面只回答「我要做什么 → 进展如何 → 需要我做什么 → 成果可信吗」。
4. **过程透明化**：工作进展、分析依据、数据来源与口径边界可逐层下钻审计，而不是用黑盒掩盖。
5. **人机协同化**：明确标出**需要人介入确认、补充或验收的事项**，不让业务人员猜下一步。
6. **成果可审计**：**执行成功不代表业务结果正确，业务结果正确也不代表已具备交付条件**；运行态、质检态与交付态必须严格分离。

---

## 2. 标准执行流程（按需读取参考手册）

### Step 1 — 确定信息架构与控件选型
执行前先读取 [references/ux-controls-and-layout.md](references/ux-controls-and-layout.md)：
- **容器适配**：Antigravity MCP App 主入口多在窄栏 `aux_pane`（420–650px），顶栏一级 Tab 控制在 **≤ 3 个**，配合右上角 `业务 (L1) / 审计 (L2) / 开发 (L3)` 三层视图切换。
- **形态选型**：
  - **多场景高频切换型**（如经营分析台）：采用 **4 块紧凑卡片**（`01 分析任务` → `02 分析进展` → `03 待我处理` → `04 交付成果`），高级项默认折叠。
  - **强前置依赖步骤型**（如管报 S04 核算）：采用 **三步向导**（选模块与期间 → 扫描工作目录与源表清单 → 执行与人工核对）。
- **控件分配**：2–4 项用分段按钮；3–8 项用卡片或标签按钮；≥10 项用快捷推荐 + 网格/下拉；文件路径用**服务端只读目录扫描 + 粘贴路径兜底**（禁止假 `<input type="file">`）。

### Step 2 — 映射业务语言与隔离技术词
执行前先读取 [references/business-glossary-rules.md](references/business-glossary-rules.md)：
- 建立「业务文案 ↔ 技术详情」双语映射，覆盖任务入口、阶段标题、环境体检（改称「数据与服务状态」）及异常告警。
- 在 HTML/DOM 中显式标注 `data-view-layer="l1"`、`data-view-layer="l2"`、`data-view-layer="l3"`，确保 `l1` 区域**零技术词泄漏**。

### Step 3 — 落地三层同源视图与 7 态状态机
执行前先读取 [references/state-machine-and-hitl.md](references/state-machine-and-hitl.md)：
- **三层视图共用同一份后端运行态 JSON**（逐层下钻，不建三套独立系统）：
  - **L1 业务工作视图（默认）**：业务任务、5 阶段业务进展、待我处理、交付成果与验收。
  - **L2 专业审计视图**：数据来源、口径规则与边界、质量检查逐项明细、异常事项。
  - **L3 技术调试视图**：底层工作流 DAG、节点检查器（Skill/脚本/耗时）、原始工具调用日志。
- **7 态标准枚举**（缺一不可）：`pending`（待执行）、`running`（进行中）、`waiting_human`（待人工确认）、`error`（执行异常）、`executed`（已执行，待质检）、`verified`（已校验）、`delivered`（已交付）。
- **双源状态真源**：必须结合 **Hook 被动观测** 与 **运行目录文件/质检回执（`qc_summary.json`）主动印证**；缺少质检回执时最高只到 `executed`，绝不能将 `Stop` 一刀切标为 `delivered`。
- **人机协同（HITL）**：将前置缺表、运行异常、`ask_question` 挂起与待验收统一收敛为结构化 `HumanActionItem`（含明确 `cta_label` 与可执行动作）。
- **问题闭环**：成果区的「问题反馈」直接落盘符合 `contracts/issue.schema.json` 的结构化 `ISSUE-*.json`。

### Step 4 — 静态门禁与 E2E 验收
构建单文件 HTML 后，必须运行本技能自带的静态门禁脚本并确保 **0 FAIL**：
```bash
python3 scripts/audit_workbench_ux.py --workbench-dir <workbench_dir>
```
随后运行对应插件或项目的单元测试与清单校验。

---

## 3. 自检负向扫描清单（交付前逐项拦截）

生成或修改工作台代码后，逐项核查以下反模式是否被完全消除：
- [ ] **L1 泄漏技术词**：`data-view-layer="l1"` 或默认可见业务区中出现 `ORCHESTRATOR`、`SOURCE`、`ENGINE`、`GATE`、`.py`、`svc-*` / `internal-*`、`DAG`、`Hook`、`MCP`、`Skill`、`Prompt`。
- [ ] **沙箱禁用 API**：前端出现 `localStorage`、`sessionStorage`、`IndexedDB`、外链 `http(s)://` `<script>`/`<link>`/`<img>`，或试图用 `<input type="file">` 读取本机绝对路径。
- [ ] **伪完成状态**：`Stop` 事件直接标为“已完成/已交付”，或缺少 `waiting_human` / `executed` / `verified` / `delivered` 区分。
- [ ] **模型工具膨胀**：向模型暴露超过 2 个工作台工具（其余面板交互必须设为 `visibility: ["app"]`）。
- [ ] **超 1 MiB 载荷**：在单次 `CallToolResult` 中塞入超大数据或大文件正文（应返回摘要或由 app-only 工具分批读取）。
