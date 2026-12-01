# M7 终局验收报告（2026-12-01）

> 依据：`docs/roadmap.md` Milestone 7、`schemas/testing/redteam_and_boundary_acceptance_spec.yaml`、`CLAUDE.md` v3.0 红线。
> 运行环境：OrbStack + CambriX（PG 18.7 / Redis 8.12 / MySQL 8.4.13 / Doris 4.1.5 / Gravitino 1.3.1 / Python 3.13）。

## 1. L2 300 条分层独立 Oracle

- 数据集：10 个 `TIER_A_CERTIFIED` 指标 × 30 条问法 = **300 条**（确定性 seed 生成，`tests/fixtures/l2_eval_questions.json`）。
- 期望值：只来自 `databot_seed/oracle.py` 的内存源数据，零经过 Data_Bot。
- 执行路径：`IntentEngine` → `CompileInput.from_pipeline` → `SemanticCompiler` → `ExecutionGateway`（与在线问数同一条 Gate/RLS/QCRG 主干）。
- 结果：**300/300 通过，accuracy = 100%，Wilson 95% 置信下界 = 98.74%**（硬门禁 ≥95.0%）。
- 报告：`artifacts/l2/l2_accuracy_report.json`（运行 `uv run pytest tests/l2_oracle/test_l2_accuracy.py -m cambrix -s` 生成）。

### metric × intent 矩阵（通过/总数）

| 指标 | METRIC_QUERY | MULTI_DIM_DRILL_DOWN | WHAT_IF | GUIDED |
| :--- | ---: | ---: | ---: | ---: |
| `sales/net_revenue@v1` | 22/22 | 4/4 | — | — |
| `sales/payment_collected@v1` | 24/24 | 4/4 | — | — |
| `monetization/net_revenue@v2` | 26/26 | — | — | — |
| `finance/net_revenue@v1` | 26/26 | — | — | — |
| `finance/unperformed_deferred_revenue@v1` | 28/28 | — | — | — |
| `finance/prior_deferred_revenue_released@v1` | 28/28 | — | — | — |
| `sales/channel_rebate_accrued@v1` | 28/28 | — | — | — |
| `finance/vat_tax_deduction@v1` | 28/28 | — | — | — |
| `finance/bad_debt_provision@v1` | 28/28 | — | — | — |
| `sales/sku_inventory_units@v1` | 28/28 | — | — | — |
| 同词异义（`净收入` 三类口径） | 6/6 | — | — | — |
| 健康度 DAG（What-If） | — | — | 10/10 | — |
| 引导式发现 | — | — | — | 10/10 |

> 每个指标块内还包含环比、未锁账 `DATA_NOT_READY`、同名口径歧义、引导与 What-If 切片，因此单指标块内 `METRIC_QUERY` 数少于 30。

## 2. L4 性能基线（真实 CambriX）

| 场景 | 硬门禁 | 实测 P95 |
| :--- | :--- | ---: |
| KPI 卡片 50 并发 | < 100ms | **33.3ms** |
| 每日快照 50 并发 | < 120ms | **30.2ms** |
| L0 缓存 50 并发 | < 200ms | **19.7ms** |
| L1 冷查（12 个唯一查询） | < 3.5s | **32.7ms** |

运行：`uv run pytest tests/l4_chaos/test_l4_performance.py -m cambrix -s`。

## 3. 5 项 Chaos 演练

| 故障 | 断言 | 结果 |
| :--- | :--- | :--- |
| 停 Redis | 问数仍返回正确值；凭证含 `CACHE_AND_SF_BYPASSED`；FSM 终态正常 | ✅ |
| 停 Gravitino | 自检显式报错；在线问数仍 100% 正确（Git YAML 为语义 SSOT） | ✅ |
| LLM 503 | Stage A 回落确定性规则；无 500、无 error 帧；数值正确 | ✅ |
| 插件抛异常 | `[P3]` FAIL_OPEN → 纯表格；凭证含 `VIZ_FALLBACK_TABLE_ONLY` | ✅ |
| Doris 查询超时 | 1ms 超时触发物理 KILL；`TIMEOUT` + `EXECUTION_ABORTED`；`active_connection_ids=∅`；随后正常查询成功 | ✅ |

运行：`uv run pytest tests/l4_chaos/test_l4_chaos.py -m cambrix -s`。

## 4. Web 引导工作台

- 入口：`http://127.0.0.1:8000/console/`（FastAPI 静态挂载，`/` 自动重定向）。
- 实现：零构建原生 ES Module（`index.html` + `api.js` + `store.js` + `ui.js` + `app.js`），无打包、无 CDN；ECharts 本地 vendored。
- 视图：
  - **智能问数**：6 步白盒推导链、阈值 / 同词异义澄清（答案在同一条提问内续跑）、表格 + ECharts（`dataBinding` + `table_payload` 注入真实行）、三级数字凭证与降级码、取消、结果反馈、步级纠偏；
  - **运行诊断**：车道、Gate 1–4、引擎、行数、缓存、耗时、`trace_id` 复制；执行账本收口竞态自动重读；
  - **KPI 看板**：快照值、认证等级、水位、刷新；
  - **认证技能**：槽位展示、时间窗调整、真实 Doris 子计划执行与逐子计划凭证；
  - **订阅快照**：运行、查询、7 天回填；
  - **纠偏治理**：规则列表、提名、门禁、四眼签发、回滚；个人记忆预热。
- **浏览器冒烟验证**：`uv run --with playwright python scripts/verify_web_console.py --base <url>`，真实引擎 + 系统 Chrome，桌面 1440 / 移动 390，**20/20 通过**，无 console error；截图与 `summary.json` 见 `artifacts/frontend-refactor/verify/`。
- 一键演示：`u_exec_ceo` × “2026年11月财务口径净收入”（未锁账 → `PARTIAL_NOT_READY`，空值不是 0）。
- 交互模型、API 映射与 v1 边界见 [`docs/architecture/05-web-console-ux.md`](../architecture/05-web-console-ux.md)。

## 5. 第 6 个可选服务

```bash
cd deploy/orbstack
docker compose -f docker-compose.cambrix.yml --profile engine up -d --build
./scripts/verify-stack.sh
```

- `cambrix-engine` 容器健康（`/healthz` + `/console/`），实测内存 **71.77 MiB / 512 MiB**；
- 容器内经 Compose 网络直连 PG / Redis / MySQL / Doris / Gravitino；
- `verify-stack.sh` 覆盖 5 组件 + 可选 engine 共 **28/28 通过**；
- LLM 密钥只经 `DATABOT_LLM_API_KEY` 注入，不写入镜像。

## 6. 本次验收捕获并修复的缺陷

| 级别 | 缺陷 | 修复 | 回归 |
| :--- | :--- | :--- | :--- |
| **P0** | `canonical_plan_hash` 只覆盖 DSL 骨架；“按大区”与“按行业”复用同一个 `db_1` 维度引用 → L0 缓存键相同 → 返回错误切片 | `safe_result_key` 叠加解析后 SQL + 参数哈希（`services/core/semantic_compiler/models.py`） | `test_safe_result_key_includes_resolved_dimension_identity` + L2 钻取 8/8 |
| P2 | 显式传 `clarification_answers=None` 触发 `AttributeError` | `or {}` 归一化 | `test_explicit_none_clarification_answers_behaves_like_omitted` |
| **P1** | MOM 环比前期区间被 `min(day, 28)` 截断：11 月→10 月只算到 10/28，漏 10/29–10/31（商业化 11 月环比 prior 少 1.13M） | `_add_months` 增加月末对齐，整月窗口回退到目标月最后一天 | `test_mom_shift_uses_full_prior_month_with_month_end_alignment` + L2 时间对比全绿 |
| **P1** | `python -m services` 的 lifespan 路径在 app 创建后才构建服务，扩展路由从未挂载 → 真实运行下 KPI/技能/纠偏 REST 全部 404 | `build_runtime(app=...)` 补挂 `extension_routers`（幂等标记） | `test_runtime_router_mount.py` + 容器实机技能全链路 |
| P2 | 技能会话二次提交槽位会丢失 `reference_date` | 保留已有 reference date | L3 技能 REST 用例 |
| P2 | Oracle 分组未显式套用强制过滤条件 | 与编译器同口径过滤 `is_deleted / order_env / approval_status` | L1 数据集 + L2 全量 |
| **P1** | LLM 槽位抽取把域词 / 时间词误判为过滤字段或客群（“财务口径”“月份”），简单问数偶发假澄清 | `_merge_slots` 只保留本体白名单内的指标 / 维度 / 客群与非时间过滤；时间过滤由 Step 1 锚点承载 | `test_llm_cannot_invent_time_or_unknown_filter_fields` / `test_llm_cannot_invent_segment_or_dimension_terms` |
| P2 | KPI 看板响应只有快照，没有卡片标题与主指标，业务用户无法识别卡片 | `KpiCardSnapshotView` 增加 `title / metric_uri / domain_id` | L1 契约 + KPI 实栈回归 |
| P2 | 前端直接把 `chart_spec` 当完整 option 渲染，缺少真实行数据，图表只有坐标轴 | 按 `dataBinding` 将 `table_payload.rows` 注入 ECharts `dataset` | `scripts/verify_web_console.py` 图表 `rows=2` 断言 |

## 7. 残余风险与 v1 边界（显式记录，不静默）

1. **本地 readiness 快照**：`SemanticCompiler` 默认使用 `seed_readiness_snapshot()`，与 CambriX 种子 PG
   `meta_dataset_partition_watermark` 的逐项状态一致（含库存 30 个日分区）。生产部署必须注入
   PG-backed `ReadinessSnapshot`；当前 PG 种子未写入库存每日水位，直接切换会导致库存误判
   `DATA_NOT_READY`，故 v1 保留确定性快照并在生产接入时补齐。
2. **Gravitino 不在在线查询路径**：Git YAML 是语义 SSOT；停 Gravitino 只影响自检与运维告警，
   在线问数不降级（Chaos 已断言）。
3. **技能分组归因行**：v1 技能剧本是标量两期；`/attribute` 接受调用方提供的按维度切片行，
   沙箱算子保持确定性 `EXPLORATORY`。自动按维度分组执行需生产侧补齐 grouped replay SPI。
4. **异步运维组件**：`[P5]` 定时 worker 与 `C6` `information_schema`/cron 装配仍属 Stage C 运维接入，
   默认关闭/不空转。
