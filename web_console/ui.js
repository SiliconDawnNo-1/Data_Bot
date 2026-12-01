/* DOM 与展示层工具：纯函数，不读网络、不持有业务状态。 */

export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key === "style" && typeof value === "object") Object.assign(node.style, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function clear(node) {
  node.replaceChildren();
}

export function disposeChart(chart) {
  try {
    chart?.dispose?.();
  } catch {
    /* 图表已销毁时忽略 */
  }
}

/* ------------------------------------------------------------------ */
/* Labels                                                             */
/* ------------------------------------------------------------------ */
export const DOMAIN_LABELS = {
  sales: "销售",
  monetization: "商业化",
  finance: "财务",
  ops: "运营",
  executive_cross_domain: "高管全域",
  default: "全域",
};

const METRIC_LABELS = {
  net_revenue: "净收入",
  payment_collected: "客户回款额",
  merchant_comprehensive_health_score: "客户综合健康分",
  gross_margin_rate: "毛利率",
  unperformed_deferred_revenue: "未履约递延收入",
  prior_deferred_revenue_released: "前期递延释放",
  channel_rebate_accrued: "渠道返点计提",
  vat_tax_deduction: "销项税抵扣",
  bad_debt_provision: "坏账准备",
  sku_inventory_units: "SKU 库存数量",
  new_customer_retention: "新客留存",
};

const COLUMN_LABELS = {
  metric_uri: "指标",
  metric_value: "数值",
  biz_date: "业务日",
  run_status: "运行状态",
  snapshot_ids: "快照数",
  watermark: "数据水位",
  value_0: "指标值",
  value: "数值",
  prior_value_0: "对比期",
  comparison_ratio_0: "环比",
  metric_status_0: "状态",
  sales_region: "销售大区",
  sales_region_code: "大区编码",
  region: "大区",
  region_code: "大区编码",
  industry: "行业",
  merchant_id: "商户",
  customer_id: "客户",
  stat_month: "月份",
  stat_date: "日期",
  accounting_period_month: "会计期间",
  baseline_score: "基线健康分",
  sim_score: "模拟健康分",
  delta: "变化",
  crossed: "跌破及格线",
  revenue_amt: "收入",
  gross_profit_amt: "毛利",
  subtask: "子任务",
};

const CODE_LABELS = {
  CN_EAST: "华东",
  CN_SOUTH: "华南",
  CN_NORTH: "华北",
  CN_WEST: "西部",
  CN_CENTRAL: "华中",
};

const STEP_META = {
  UNDERSTAND: { name: "理解意图", hint: "把自然语言问题拆成意图、时间锚点与主体。" },
  ONTOLOGY_LOCK: { name: "锁定口径", hint: "把“净收入”等业务词锁定到唯一认证指标口径。" },
  FILTER_SECURITY: { name: "权限注入", hint: "按你的组织与密级注入行级权限，不改写你的问题。" },
  PLAN_PRUNE: { name: "编译剪枝", hint: "编译为确定性 SQL，并检查物化视图能否安全复用。" },
  VERIFY: { name: "执行校验", hint: "真实执行并完成四道校验，给出认证等级。" },
  RECEIPT: { name: "签发凭证", hint: "签发可复核的规格/结果指纹与数据水位。" },
};

const CERTIFICATION_TEXT = {
  CERTIFIED: {
    label: "已认证",
    meaning: "指标已认证，本次结果达到认证交付条件，可直接用于对外汇报。",
    className: "ok",
  },
  EXPLORATORY: {
    label: "探索性",
    meaning: "结果可用，但未满足认证条件（如冷启动或沙箱推断），汇报时请标注“探索性”。",
    className: "warn",
  },
  PARTIAL_NOT_READY: {
    label: "部分未就绪",
    meaning: "部分指标数据未就绪（如财务未锁账），未就绪处为空值，禁止当作 0。",
    className: "bad",
  },
};

const DEGRADATION_TEXT = {
  DATA_NOT_READY: "有指标未就绪（未锁账 / 水位未到），该处按空值返回，不是 0。",
  CACHE_AND_SF_BYPASSED: "缓存或并发锁不可用，本次已直连引擎执行。",
  VIZ_FALLBACK_TABLE_ONLY: "图表不可用，已退回纯表格。",
  COLD_START: "首个查询冷启动，未纳入认证样本。",
  GATE4_SKIPPED_NON_SCALAR: "非标量结果跳过了数值合理性抽检。",
  KPI_CARD_STALE_PROMPT_REFRESH: "KPI 快照已过期，建议刷新。",
  MV_PRUNE_FALLBACK: "物化视图无法安全复用，已回退实时计算。",
};

const FSM_TEXT = {
  DELIVERED_CERTIFIED: "已交付 · 认证",
  DELIVERED_EXPLORATORY: "已交付 · 探索",
  DELIVERED_PARTIAL: "已交付 · 部分未就绪",
  CLARIFYING: "等待澄清",
  FAILED: "失败",
  TIMEOUT: "超时",
  RUNNING: "运行中",
};

const CLARIFY_REASON = {
  CROSS_DOMAIN_AMBIGUITY: "同名指标在不同部门口径不同，请选择你需要的业务口径。",
  COMPANY_WIDE_SCOPE_CONFIRM: "该问题会覆盖公司全域数据，请确认查询范围。",
  UNDEFINED_THRESHOLD_CONSTANT: "阈值没有认证业务常量，请选择或自定义一个数值。",
  MISSING_REQUIRED_SLOT: "没有识别到可查询的认证指标，请选择一个。",
};

export function domainLabel(id) {
  return DOMAIN_LABELS[id] || id || "未知域";
}

export function metricLabel(uri) {
  if (!uri || typeof uri !== "string") return "";
  const match = /^metric:\/\/([^/]+)\/([^@]+)/.exec(uri);
  if (!match) return uri;
  const [, domain, name] = match;
  const metric = METRIC_LABELS[name] || name.replaceAll("_", " ");
  return `${domainLabel(domain)} · ${metric}`;
}

export function metricName(uri) {
  const match = /^metric:\/\/[^/]+\/([^@]+)/.exec(uri || "");
  return match ? METRIC_LABELS[match[1]] || match[1] : uri || "指标";
}

export function columnLabel(name) {
  if (!name) return "";
  return COLUMN_LABELS[name] || name.replaceAll("_", " ");
}

export function codeLabel(value) {
  if (typeof value !== "string") return value;
  return CODE_LABELS[value] || value;
}

export function compactNumber(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return String(value ?? "");
  const abs = Math.abs(number);
  if (abs >= 1e8) return `${(number / 1e8).toFixed(2)}亿`;
  if (abs >= 1e4) return `${(number / 1e4).toFixed(1)}万`;
  return number.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}

export function stepMeta(code) {
  return STEP_META[code] || { name: code, hint: "" };
}

export function certificationInfo(level) {
  return CERTIFICATION_TEXT[level] || {
    label: level || "未知",
    meaning: "未识别的认证等级。",
    className: "",
  };
}

export function degradationText(code) {
  return DEGRADATION_TEXT[code] || `降级码：${code}`;
}

export function fsmText(state) {
  return FSM_TEXT[state] || state || "未知状态";
}

export function clarifyReasonText(code) {
  return CLARIFY_REASON[code] || "需要补充一个业务口径后才能继续。";
}

export function badgeClass(levelOrState) {
  if (["CERTIFIED", "EXPLORATORY", "PARTIAL_NOT_READY", "RUNNING", "CLARIFYING", "FAILED", "ERROR"].includes(levelOrState)) {
    return levelOrState;
  }
  return "";
}

/* ------------------------------------------------------------------ */
/* Formatting                                                         */
/* ------------------------------------------------------------------ */
export function formatNumber(value, columnName = "", semanticUri = "") {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "number") {
    const isRatio = /ratio|pct|percent/i.test(columnName) || /gross_margin_rate|rate@/.test(semanticUri);
    if (isRatio && Math.abs(value) <= 10) return `${(value * 100).toFixed(2)}%`;
    if (columnName === "crossed") return value ? "是" : "否";
    return value.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  }
  if (typeof value === "string") {
    if (value === "DATA_NOT_READY") return "未就绪";
    if (value === "READY") return "就绪";
    if (value.startsWith("metric://")) return metricName(value);
    if (value.startsWith("skill://")) return value.slice("skill://".length);
    return codeLabel(value);
  }
  return String(value);
}

export function formatDateTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function shortHash(value, length = 12) {
  if (!value) return "—";
  const text = String(value);
  return text.length <= length ? text : `${text.slice(0, length)}…`;
}

export function formatDuration(ms) {
  if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return "—";
  const value = Number(ms);
  if (value < 1000) return `${value.toFixed(0)} ms`;
  return `${(value / 1000).toFixed(1)} s`;
}

export function formatElapsed(startedAt, finishedAt) {
  if (!startedAt) return "0.0 s";
  const end = finishedAt || performance.now();
  return `${((end - startedAt) / 1000).toFixed(1)} s`;
}

export function pretty(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function emptyCell(value) {
  return value === null || value === undefined || value === "";
}

/* ------------------------------------------------------------------ */
/* Feedback                                                           */
/* ------------------------------------------------------------------ */
export function toast(message, kind = "") {
  const stack = $("#toast-stack");
  if (!stack) return;
  const node = el("div", { class: `toast ${kind}`, text: message, role: "status" });
  stack.append(node);
  setTimeout(() => node.remove(), 4200);
}

export function copyText(text, label = "已复制") {
  const write = navigator.clipboard?.writeText?.(text);
  if (write?.then) {
    write.then(() => toast(label, "ok")).catch(() => toast("复制失败", "bad"));
  } else {
    toast("复制失败", "bad");
  }
}

export function downloadCsv(filename, columns, rows) {
  const escape = (value) => {
    const text = value === null || value === undefined ? "" : String(value);
    return /[",\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  };
  const lines = [columns.map((c) => escape(columnLabel(c))).join(",")];
  for (const row of rows) {
    lines.push(row.map((value) => escape(value)).join(","));
  }
  const blob = new Blob([`﻿${lines.join("\n")}`], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = el("a", { href: url, download: filename });
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function summaryFromTable(table) {
  if (!table?.rows?.length) return "";
  const columns = table.columns || [];
  const valueIndex = columns.findIndex((c) => /value|metric_value|sim_score/.test(c.name));
  if (valueIndex < 0) return `${table.rows.length} 行结果`;
  return `${table.rows.length} 行结果，首行 ${formatNumber(table.rows[0][valueIndex])}`;
}
