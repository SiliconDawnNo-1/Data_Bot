# Web 引导工作台交互模型（v1，2026-12）

> 真源：`web_console/` 实现 + `docs/architecture/04-functional-modules-and-verification.md` §1.3 REST/SSE 契约。
> 本文只描述**前端交互模型与 API 映射**；阈值、RLS、Gate 与凭证规则仍以 `config/*.yaml` 与 Core 实现为准。

## 1. 目标与非目标

**目标**：让非技术业务用户完成一条可复核的问数闭环——提问 → 澄清 → 白盒推导 → 结果 → 凭证 → 反馈 / 纠偏；同时让 KPI、认证技能、订阅与治理能力在同一工作台内可达。

**非目标（v1）**：

- 不提供自由 SQL / 表名 / 物理字段编辑；
- 不在前端计算指标、权限或认证等级；
- 不提供 KPI 卡片与订阅的 DSL 创建器（二者需要 `CanonicalQueryPlan`，由预置配置或带 DSL 的创建接口生成）；
- 不持久化浏览器会话（刷新后清空；执行账本与凭证仍在服务端）；
- 不实现按维度自动分组归因（依赖生产侧 grouped replay SPI，见 M7 残余风险）。

## 2. 信息架构

```
左侧 Rail（身份 / 能力 / 记忆）
        │
        ├── 智能问数：Thread（一次提问）→ Run（一次执行）→ 6 步推导 → 结果 / 凭证
        ├── KPI 看板：快照卡片 + 刷新
        ├── 认证技能：技能列表 → 会话 → 槽位 → 真实子计划执行
        ├── 订阅快照：订阅 → 运行 / 快照 / 回填
        └── 纠偏治理：规则 → 提名 → 门禁 → 四眼签发 / 回滚

右侧 Inspector（桌面常驻 / 移动抽屉）：本次运行、trace、白盒诊断、反馈、纠偏入口
```

**领域模型**（`web_console/store.js`）：

- `Thread`：用户的一次提问，包含 `runs[]`；澄清答案复用同一 `thread` 追加新 `Run`，因此在视觉与语义上都属于同一条提问。
- `Run`：一次 SSE 执行，持有 `steps`、`table`、`chartSpec`、`attribution`、`receipt`、`clarification`、`error`、`done`。
- `Step`：6 步之一（`UNDERSTAND` / `ONTOLOGY_LOCK` / `FILTER_SECURITY` / `PLAN_PRUNE` / `VERIFY` / `RECEIPT`），保留 `plain_summary`、`duration_ms`、`technical_payload` 与 `editable_for_correction`。
- 所有 SSE 帧经 `applyFrame(run, frame)` 落入状态，再由渲染层读取状态；DOM 不作为真源。

## 3. 视图与 API 映射

| 视图 | 交互 | 端点 |
| :--- | :--- | :--- |
| 智能问数 | 提问、取消、澄清、诊断、反馈、纠偏 | `POST /api/v1/chat/queries`（SSE）、`POST /executions/{id}/cancel`、`GET /executions/{id}`、`POST /executions/{id}/feedback`、`POST /executions/{id}/corrections` |
| KPI 看板 | 快照读取、单卡 / 全量刷新 | `GET /api/v1/kpi-cards`、`POST /api/v1/kpi-cards/{id}/refresh` |
| 认证技能 | 列表、会话、槽位提交、执行 | `GET /api/v1/skills`、`POST /skills/{id}/sessions`、`POST /skills/sessions/{id}/slots`、`POST /skills/sessions/{id}/execute` |
| 订阅快照 | 列表、运行、快照、回填 | `GET/POST /api/v1/subscriptions/kpi`、`POST /{id}/run`、`GET /{id}/snapshots?biz_date=`、`POST /{id}/backfill` |
| 纠偏治理 | 规则、提名、门禁、签发、回滚 | `GET /api/v1/corrections/rules`、`POST /rules/{id}/nominate`、`POST /approvals/{id}/gates|signoff|rollback` |
| 全局 | 身份、能力、推荐问法、个人记忆预热 | `GET /workbench/bootstrap`、`GET /memory/context-pack`、`POST /memory/prewarm` |

### 3.1 问数链路

1. 用户 Enter / 点击发送 → 新 `Thread` + 新 `Run`，建立 SSE。
2. `trace_step` 帧更新 6 步状态；`RUNNING` 只是心跳，不覆盖已 `DONE` 的摘要；每步保留技术细节折叠。
3. `clarification_card`：按 `reason_code` 展示业务含义；选项回填规则：
   - `metric_uri` → `{metric_uri}`；
   - `UNDEFINED_THRESHOLD_CONSTANT` → `{threshold_value}`（支持自定义数值）；
   - 其他可映射 `slot_value` → `{domain_id}`；
   - 无法回填的“改写问法” → 聚焦输入框并带上原问句，不伪造答案。
4. 选择后旧卡片标记“已选择”，同一 `Thread` 追加新 `Run`，复用 `session_id` 以继承黑板书上下文（服务端仍做权限继承校验）。
5. `table_payload` → 表格；`chart_spec` + `table_payload` → ECharts `dataset`（后端只给编码骨架，前端注入真实行）；`data_receipt` → 凭证；`done` / `error` → 终态。
6. 结果反馈写 `ux_query_feedback`；纠偏弹窗只提交结构化补丁 AST，安全边界由后端 `FAIL_CLOSED` 复核。

### 3.2 认证技能

- `GET /skills` 给出可见技能与 `executable`；`executable=false` 的技能按钮禁用并说明待生产侧接入。
- 会话 → 空槽位提交（预填默认值）→ `READY` → 执行真实 Doris 子计划，结果按 `plan.sub_plans` 顺序标注“基线期 / 本期”。
- 可调整槽位仅开放 `time_window`（近 7 天 vs 前一周 / 近 30 天 vs 前 30 天 / 上月）；重新提交槽位会清空旧结果，避免“新参数配旧结果”。
- 每个子计划展示独立凭证（认证等级、RLS、凭证 ID、耗时、降级码）。

## 4. 展示规则（业务可信度）

- **空值不是 0**：`null` / `DATA_NOT_READY` 在表格显示 `—` 与“未就绪”状态，并给出未锁账 / 水位未到的解释。
- **认证等级**：`CERTIFIED` 已认证、`EXPLORATORY` 探索性、`PARTIAL_NOT_READY` 部分未就绪；含义文案集中在 `web_console/ui.js`，不得在渲染处另写。
- **降级码**：`degradations[]` 以技术码 + 中文解释成对展示；原始 JSON 可展开。
- **标识本地化**：维度码 `CN_EAST` → 华东；指标 URI → “部门 · 指标”；大数值图表轴用“万 / 亿”，表格保留完整数值。
- **表格导出**：客户端 CSV（UTF-8 BOM），导出原始值，便于复核；不经过服务端。
- **诊断竞态**：`done` 到达后 GET 执行账本可能仍是 `RUNNING`；前端自动重读最多 4 次，并在“终态/车道”处显示收口提示，绝不把旧快照当最终诊断。

## 5. 响应式与可访问性

- 桌面（>1360px）：三栏常驻；Inspector 展示当前选中运行。
- 中屏（≤1360px）：Inspector 变为右侧抽屉，`诊断` 打开、遮罩 / `Esc` 关闭。
- 移动（≤840px）：Rail 变为顶部身份 + 可换行导航；6 步链 2 列；输入区吸底；无横向滚动。
- 键盘：`Enter` 发送、`Shift+Enter` 换行、`⌘/Ctrl+K` 聚焦、`Esc` 关闭弹窗/抽屉；IME 合成期间不发送。
- 状态通过 `aria-live` 与 `role=status` 提示；按钮具备可读名称。

## 6. 验证与产物

```bash
uv run --with playwright python scripts/verify_web_console.py --base http://127.0.0.1:8000
```

- 真实引擎 + 系统 Chrome（`channel=chrome`），桌面 1440 / 移动 390；
- 覆盖：Bootstrap/RLS、白盒链、部分未就绪空值、真实图表数据、阈值澄清续跑、诊断、反馈、纠偏模板、KPI、技能、订阅、治理、移动抽屉与无横向滚动、console error = 0；
- 截图与 `summary.json`：`artifacts/frontend-refactor/verify/`；
- L1 静态契约：`tests/l1_unit/test_web_console.py`（模块可服务、9 类 SSE 帧名存在、无 CDN）。

## 7. 契约补充与 v1 边界

- `contracts/extension_dto.py::KpiCardSnapshotView` 增加 `title / metric_uri / domain_id`（可空串默认），使看板能展示业务标题与指标；`GET /kpi-cards` 与刷新响应同步返回。
- KPI 卡片 / 订阅创建需要 `CanonicalQueryPlan`，v1 前端只读 + 刷新 / 运行；创建入口留待 DSL 编辑器或预置配置。
- 技能归因仅展示脚本执行结果；按维度自动分组归因需生产侧 grouped replay SPI。
- 主动洞察（`[P5]`）v1 不暴露 REST，前端不展示对应的空壳入口。
