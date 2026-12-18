# agent-workbench-design

[English](README.md)

面向企业级 AI Agent 业务工作台（MCP App / Web UI）的**交互设计规范、L1/L2/L3 三层同源视图、7 态人机协同（HITL）状态机契约与静态门禁审计工具链**。

> **核心信条**：**好的 Agent 架构面向专业能力，好的 Agent 工作台面向业务人员。建设者需要理解技术，使用者只需要理解业务。**

## 解决的核心问题

1. **L1 默认业务区零技术词泄漏**：业务人员只看「分析任务 → 进展 → 待我处理 → 交付成果与验收」，不暴露脚本名（`.py`）、`DAG`、`MCP`、`Hook`、`Skill` 或内部能力 ID。`scripts/audit_workbench_ux.py` 通过 HTML 解析与 Python AST 静态扫描自动拦截泄漏。
2. **严格区分「已执行 / 已校验 / 已交付」的 7 态状态机**：禁止仅凭工具停止（`Stop`）就标为「已交付」；必须结合被动事件与 `qc_summary.json` / 人工验收回执双源印证。
3. **MCP App 沙箱与模型工具预算门禁**：拦截 `localStorage`/`sessionStorage`/`indexedDB`/外链 CDN 资源/假文件上传，约束单文件 HTML 体积与模型可见工具数（`<= 2` 个，面板交互工具声明为 `visibility: ["app"]`）。
4. **可复用 Trace 与 Agent ROI 模块（`templates/`）**：提供只读对话 Trace & ROI 解析器（`trace_reader.py`）、L3 前端面板控制器（`trace_panel.ts`）、`qc_summary.schema.json` 及跨工作台 SSOT 同步脚本（`sync_workbench_shared.py`）。

## 快速使用

```bash
# 对工作台目录运行 7 项静态门禁审计
python3 scripts/audit_workbench_ux.py --workbench-dir /path/to/workbench

# 校验多个工作台之间共享 Trace 模块的 SHA-256 一致性
python3 scripts/sync_workbench_shared.py --check --repos-root /path/to/repos --config mappings.json

# 运行离线单元测试（纯 Python 标准库）
python3 -m unittest discover -s tests -v
```

## 开源协议

MIT License，详见 [LICENSE](LICENSE)。
