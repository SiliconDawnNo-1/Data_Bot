/* Data_Bot 智能问数工作台：视图编排、交互与渲染。 */

import { createApi, newSessionId } from "./api.js";
import * as store from "./store.js";
import {
  $,
  $$,
  badgeClass,
  certificationInfo,
  clarifyReasonText,
  clear,
  codeLabel,
  columnLabel,
  compactNumber,
  copyText,
  degradationText,
  disposeChart,
  domainLabel,
  downloadCsv,
  el,
  emptyCell,
  fsmText,
  formatDateTime,
  formatDuration,
  formatElapsed,
  formatNumber,
  metricLabel,
  metricName,
  pretty,
  shortHash,
  stepMeta,
  toast,
} from "./ui.js";

const STATUS_TEXT = {
  RUNNING: "运行中",
  CLARIFYING: "等待澄清",
  CLARIFIED: "已澄清",
  CERTIFIED: "已认证",
  EXPLORATORY: "探索性",
  PARTIAL_NOT_READY: "部分未就绪",
  FAILED: "失败",
  ERROR: "失败",
};

const FEEDBACK_REASONS = {
  WRONG_TIME: "时间范围不对",
  WRONG_DEPT_METRIC: "指标 / 口径不对",
  MISSING_FILTER: "缺少过滤条件",
  WRONG_NUMBER: "数字不对",
  HARD_TO_UNDERSTAND: "看不懂推导",
};

const VIEW_META = {
  chat: { title: "智能问数", subtitle: "白盒推导、澄清与数字凭证，一条可复核的问数链路。" },
  kpi: { title: "KPI 看板", subtitle: "预计算卡片直接读快照，0 LLM 调用；数值缺失表示数据未就绪，不是 0。" },
  skills: { title: "认证技能", subtitle: "把复杂分析固化为参数化剧本，仍复用同一套编译、权限与凭证。" },
  subscriptions: { title: "订阅快照", subtitle: "每日快照按你的权限范围落库；同一天重复运行是幂等的。" },
  governance: { title: "纠偏治理", subtitle: "个人纠偏立即对本人生效；团队 / 全局晋升必须经过门禁与四眼签发。" },
};

const CORRECTION_TEMPLATES = {
  ALIAS_FIX: (phrase) => ({ alias: { phrase: phrase || "上月", canonical: "2026-10" } }),
  DEFAULT_WINDOW_FIX: (phrase) => ({
    default_window: {
      phrase: phrase || "最近",
      window: { start_date: "2026-11-01", end_date: "2026-11-15" },
    },
  }),
  FILTER_BINDING_FIX: (phrase) => ({
    filter_binding: { phrase: phrase || "华东", dimension: "sales_region", value: "CN_EAST" },
  }),
};

const state = store.createState();
const api = createApi({ getUser: () => state.user });
const charts = new Map();
let correctionTarget = null;
let ticker = null;
let bootstrapSeq = 0;

/* ------------------------------------------------------------------ */
/* Boot                                                               */
/* ------------------------------------------------------------------ */
function bindStaticEvents() {
  $("#composer").addEventListener("submit", (event) => {
    event.preventDefault();
    sendQuery($("#query-input").value);
  });
  $("#query-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendQuery($("#query-input").value);
    }
  });
  $("#query-input").addEventListener("input", autoGrow);
  document.addEventListener("keydown", (event) => {
    const meta = event.metaKey || event.ctrlKey;
    if (meta && event.key.toLowerCase() === "k") {
      event.preventDefault();
      $("#query-input").focus();
    }
    if (event.key === "Escape") {
      closeModal();
      closeInspector();
    }
  });

  $("#user-select").addEventListener("change", (event) => switchUser(event.target.value));
  $("#reference-date").addEventListener("change", (event) => {
    const value = event.target.value;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
      toast("基准日格式必须是 YYYY-MM-DD", "bad");
      event.target.value = state.referenceDate;
      return;
    }
    state.referenceDate = value;
    state.sessionId = newSessionId();
    toast(`基准日已切换为 ${value}，已开启新的会话上下文`, "ok");
  });
  $("#clear-button").addEventListener("click", clearChat);
  $("#demo-button").addEventListener("click", runDemo);
  $("#prewarm-button").addEventListener("click", prewarm);

  $("#nav").addEventListener("click", (event) => {
    const button = event.target.closest("[data-view]");
    if (button) switchView(button.dataset.view);
  });

  $("#inspector-toggle").addEventListener("click", openInspector);
  $("#inspector-close").addEventListener("click", closeInspector);
  $("#scrim").addEventListener("click", closeInspector);

  $("#kpi-refresh-all").addEventListener("click", () => refreshAllKpi());
  $("#skills-reload").addEventListener("click", () => loadSkills(true));
  $("#subscriptions-reload").addEventListener("click", () => loadSubscriptions(true));
  $("#governance-reload").addEventListener("click", () => loadRules(true));

  $("#approval-gates").addEventListener("click", () => runApprovalAction("gates"));
  $("#approval-signoff").addEventListener("click", () => runApprovalAction("signoff"));
  $("#approval-rollback").addEventListener("click", () => runApprovalAction("rollback"));

  $("#modal-close").addEventListener("click", closeModal);
  $("#correction-cancel").addEventListener("click", closeModal);
  $("#correction-submit").addEventListener("click", submitCorrection);
  $("#correction-template").addEventListener("change", (event) => {
    const template = event.target.value;
    if (template !== "custom") $("#correction-type").value = template;
    fillCorrectionTemplate(template);
  });
  $("#correction-phrase").addEventListener("input", () => {
    const template = $("#correction-template").value;
    if (template !== "custom") fillCorrectionTemplate(template);
  });
  $("#correction-type").addEventListener("change", (event) => {
    const map = {
      ALIAS_FIX: "ALIAS_FIX",
      DEFAULT_WINDOW_FIX: "DEFAULT_WINDOW_FIX",
      FILTER_BINDING_FIX: "FILTER_BINDING_FIX",
    };
    $("#correction-template").value = map[event.target.value];
    fillCorrectionTemplate(map[event.target.value]);
  });
  $("#correction-patch").addEventListener("input", () => {
    $("#correction-result").hidden = true;
  });

  $("#modal-backdrop").addEventListener("click", (event) => {
    if (event.target.id === "modal-backdrop") closeModal();
  });
  window.addEventListener("resize", () => {
    for (const chart of charts.values()) chart.resize();
  });
}

function autoGrow() {
  const input = $("#query-input");
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 220)}px`;
}

async function bootstrap() {
  const seq = ++bootstrapSeq;
  setConnection("connecting");
  try {
    const body = await api.request("/api/v1/workbench/bootstrap");
    if (seq !== bootstrapSeq) return;
    state.bootstrap = body;
    state.online = true;
    setConnection("online");
    $("#user-select").value = body.user.user_id;
    $("#identity-dept").textContent = `${body.user.primary_dept_id} · ${domainLabel(body.user.primary_domain_id)}`;
    $("#identity-scope").textContent =
      body.user.scope_mode === "ALL"
        ? "全部可见范围"
        : `限定：${(body.user.region_codes || []).join("、") || "无"}`;
    $("#identity-clearance").textContent = `L${body.user.sensitivity_clearance}`;
    $("#identity-profile").textContent = body.profile;
    renderChips("#intent-chips", body.enabled_intents, "chip");
    renderChips("#extension-chips", body.enabled_extensions, "chip subtle");
    renderFeed();
    await loadMemory();
  } catch (error) {
    if (seq !== bootstrapSeq) return;
    state.online = false;
    setConnection("offline");
    renderFeed(error);
    toast(`工作台初始化失败：${error.message}`, "bad");
  }
}

function setConnection(kind) {
  const badge = $("#conn-badge");
  badge.dataset.state = kind;
  badge.textContent = kind === "online" ? "在线" : kind === "offline" ? "离线" : "连接中";
}

function renderChips(selector, values, className) {
  const holder = $(selector);
  holder.replaceChildren(
    ...(values || []).map((value) =>
      el("span", { class: className, text: String(value).replace("ext_", "") })
    )
  );
}

async function switchUser(user) {
  if (user === state.user) return;
  state.online = false;
  store.resetForUser(state, user);
  disposeAllCharts();
  $("#query-input").value = "";
  setConnection("connecting");
  closeInspector();
  renderInspector();
  switchView("chat");
  await bootstrap();
  toast(`已切换为 ${user}，开启新的会话`, "ok");
}

/* ------------------------------------------------------------------ */
/* View routing                                                       */
/* ------------------------------------------------------------------ */
function switchView(view) {
  if (!VIEW_META[view]) return;
  state.view = view;
  for (const button of $$("#nav .nav-item")) {
    button.toggleAttribute("aria-current", button.dataset.view === view);
    if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const section of $$(".view")) section.hidden = section.dataset.view !== view;
  $("#view-title").textContent = VIEW_META[view].title;
  $("#view-subtitle").textContent = VIEW_META[view].subtitle;
  $("#stage").scrollTop = 0;
  if (view === "kpi") loadKpi();
  if (view === "skills") loadSkills();
  if (view === "subscriptions") loadSubscriptions();
  if (view === "governance") loadRules();
  requestAnimationFrame(() => {
    for (const chart of charts.values()) chart.resize();
  });
}

/* ------------------------------------------------------------------ */
/* Memory / sidebar                                                   */
/* ------------------------------------------------------------------ */
async function loadMemory(force = false) {
  if (state.caches.memory && !force) {
    renderMemory();
    return;
  }
  try {
    const pack = await api.request("/api/v1/memory/context-pack");
    state.caches.memory = pack;
  } catch (error) {
    state.caches.memory = { unavailable: error.message };
  }
  renderMemory();
}

function renderMemory() {
  const holder = $("#memory-list");
  const pack = state.caches.memory;
  if (!pack || pack.unavailable) {
    holder.replaceChildren(
      el("p", { class: "muted tiny", text: pack?.unavailable ? "个人记忆暂不可用。" : "暂无个人记忆。" })
    );
    return;
  }
  const items = (pack.items || []).slice(0, 6);
  if (!items.length) {
    holder.replaceChildren(el("p", { class: "muted tiny", text: "还没有常用指标或关注模板。" }));
    return;
  }
  holder.replaceChildren(
    ...items.map((item) => {
      const content = item.content || "";
      const label = content.startsWith("metric://")
        ? metricLabel(content)
        : content.startsWith("watch:")
          ? `关注模板 ${content.slice(6, 14)}`
          : content;
      return el(
        "button",
        {
          class: "memory-item",
          type: "button",
          title: `${item.kind} · 近 14 天命中 ${item.hit_count_14d ?? 0} 次`,
          onclick: () => {
            switchView("chat");
            $("#query-input").value = content.startsWith("metric://") ? metricName(content) : label;
            $("#query-input").focus();
          },
        },
        el("strong", { text: label }),
        el("span", { text: `${item.hit_count_14d ?? 0}×` })
      );
    })
  );
}

async function prewarm() {
  const button = $("#prewarm-button");
  button.disabled = true;
  button.textContent = "预热中…";
  try {
    const result = await api.request("/api/v1/memory/prewarm", { method: "POST", body: {} });
    toast(`已预热 ${result.warmed ?? 0} 条常用查询模板`, "ok");
    await loadMemory(true);
  } catch (error) {
    toast(`预热失败：${error.message}`, "bad");
  } finally {
    button.disabled = false;
    button.textContent = "预热";
  }
}

/* ------------------------------------------------------------------ */
/* Chat feed                                                          */
/* ------------------------------------------------------------------ */
function renderFeed(error = null) {
  const feed = $("#thread-feed");
  disposeAllCharts();
  clear(feed);
  if (error) {
    feed.append(
      el(
        "div",
        { class: "empty-state" },
        el("h3", { text: "暂时连不上问数服务" }),
        el("p", { text: `请确认 databot-engine 已启动。错误：${error.message}` }),
        el("button", {
          class: "button",
          type: "button",
          text: "重试连接",
          onclick: () => bootstrap(),
        })
      )
    );
    return;
  }
  if (!state.threads.length) {
    feed.append(emptyState());
    return;
  }
  for (const thread of state.threads) feed.append(createThreadNode(thread));
  scrollFeedToBottom();
}

function emptyState() {
  const examples = [
    { kind: "指标查询", q: "销售部2026年10月各销售大区净收入" },
    { kind: "未锁账处理", q: "2026年11月财务口径净收入" },
    { kind: "What-If 模拟", q: "把客诉权重调到40%，哪些核心客户健康分会跌破及格线？" },
    { kind: "引导发现", q: "华东最近经营怎么样？" },
  ];
  const suggestions = state.bootstrap?.suggested_queries || [];
  return el(
    "section",
    { class: "empty-state" },
    el("h3", { text: "问一个业务问题，拿到可复核的数字" }),
    el("p", {
      text:
        "不用记表名和指标全名。系统会先锁定认证口径、注入你的权限范围，再执行并给出白盒推导与数字凭证；" +
        "遇到同词异义或未定义阈值时会先向你澄清。",
    }),
    el(
      "div",
      { class: "empty-grid" },
      ...examples.map((item) =>
        el(
          "button",
          {
            class: "empty-card",
            type: "button",
            onclick: () => sendQuery(item.q),
          },
          el("span", { class: "kind", text: item.kind }),
          el("span", { class: "q", text: item.q })
        )
      )
    ),
    suggestions.length
      ? el(
          "div",
          {},
          el("p", { class: "muted tiny", text: "当前身份推荐问法" }),
          el(
            "div",
            { class: "suggestions" },
            ...suggestions.map((query) =>
              el("button", {
                class: "suggestion",
                type: "button",
                text: query,
                onclick: () => sendQuery(query),
              })
            )
          )
        )
      : null,
    el("p", {
      class: "muted tiny",
      text: `基准日 ${state.referenceDate} · 权限范围内结果 · Enter 发送，Shift + Enter 换行`,
    })
  );
}

function createThreadNode(thread) {
  const latest = store.latestRunOfThread(thread);
  const status = store.effectiveStatus(latest);
  const head = el(
    "header",
    { class: "thread-head" },
    el(
      "div",
      {},
      el("h3", { text: thread.query }),
      el("div", { class: "thread-meta" }, el("span", { text: new Date(thread.createdAt).toLocaleTimeString("zh-CN", { hour12: false }) }), el("span", { text: `会话 ${state.sessionId}` }))
    ),
    el(
      "div",
      { class: "thread-actions" },
      el("span", { class: `badge ${badgeClass(status)}`, "data-thread-status": "", text: STATUS_TEXT[status] || status }),
      el("button", {
        class: "icon-button",
        type: "button",
        title: "折叠 / 展开",
        "aria-label": "折叠或展开本次提问",
        text: "⌃",
        onclick: () => {
          thread.collapsed = !thread.collapsed;
          node.classList.toggle("collapsed", thread.collapsed);
        },
      })
    )
  );
  const body = el("div", { class: "thread-body" });
  const node = el("section", { class: "thread", dataset: { threadId: thread.id } }, head, body);
  thread.runs.forEach((run, index) => body.append(createRunNode(run, index)));
  return node;
}

function updateThreadHead(thread) {
  const node = threadNode(thread);
  if (!node) return;
  const badge = $("[data-thread-status]", node);
  const latest = store.latestRunOfThread(thread);
  const status = store.effectiveStatus(latest);
  badge.textContent = STATUS_TEXT[status] || status;
  badge.className = `badge ${badgeClass(status)}`;
}

function threadNode(thread) {
  return $(`#thread-feed [data-thread-id="${thread.id}"]`);
}

function runNode(run) {
  return $(`[data-run-id="${run.id}"]`);
}

function appendThread(thread) {
  const feed = $("#thread-feed");
  $(".empty-state", feed)?.remove();
  const node = createThreadNode(thread);
  feed.append(node);
  return node;
}

function scrollFeedToBottom() {
  const feed = $("#thread-feed");
  requestAnimationFrame(() => {
    feed.lastElementChild?.scrollIntoView({ behavior: "smooth", block: "end" });
  });
}

async function sendQuery(rawQuery, options = {}) {
  const query = String(rawQuery || "").trim();
  if (!query) return;
  if (!state.online) {
    toast("服务离线，无法发送", "bad");
    return;
  }
  $("#query-input").value = "";
  autoGrow();

  let thread = options.thread || null;
  if (!thread) {
    thread = store.createThread(query);
    state.threads.push(thread);
    appendThread(thread);
  }
  const run = store.createRun(thread, {
    answers: options.answers || null,
    answersLabel: options.answersLabel || "",
    referenceDate: state.referenceDate,
  });
  const runIndex = thread.runs.length - 1;
  const body = $(".thread-body", threadNode(thread));
  body.append(createRunNode(run, runIndex));
  updateThreadHead(thread);
  selectRun(run.id, { open: false });
  scrollFeedToBottom();

  try {
    await api.stream(
      "/api/v1/chat/queries",
      {
        query: thread.query,
        session_id: state.sessionId,
        reference_date: state.referenceDate,
        ...(options.answers ? { clarification_answers: options.answers } : {}),
      },
      (frame) => {
        const kind = store.applyFrame(run, frame);
        const stream = ["clarification", "skill", "table", "chart", "attribution", "receipt", "error", "done"].includes(kind);
        updateRun(run, { stream });
        updateThreadHead(thread);
        if (run.traceId) {
          const trace = $("[data-trace]", runNode(run));
          if (trace) trace.textContent = `trace ${shortHash(run.traceId)}`;
        }
        if (kind === "done" || kind === "error") {
          run.finishedAt ||= performance.now();
          run.diagnostics = null;
          run.diagnosticsRequested = false;
          if (state.selectedRunId === run.id) renderInspector();
        }
      }
    );
  } catch (error) {
    run.error = {
      error_code: error.code || "ERR_REQUEST",
      message: error.message,
      retryable: Boolean(error.retryable),
      details: error.details || {},
    };
    run.finishedAt = performance.now();
    updateRun(run, { stream: true });
    updateThreadHead(thread);
    if (state.selectedRunId === run.id) renderInspector();
  } finally {
    if (!run.done && !run.error) {
      run.error = {
        error_code: "ERR_STREAM_CLOSED",
        message: "流式连接提前结束，未收到完成帧。可重试或查看诊断。",
        retryable: true,
        details: {},
      };
      run.finishedAt = performance.now();
      updateRun(run, { stream: true });
      updateThreadHead(thread);
    }
    if (state.selectedRunId === run.id) renderInspector();
  }
}

function createRunNode(run, index) {
  const isContinuation = index > 0;
  const bar = el(
    "div",
    { class: "run-bar" },
    el("span", { class: "label", text: isContinuation ? `第 ${index + 1} 次运行` : "推导链" }),
    run.answersLabel
      ? el("span", { class: "chip", text: `澄清答案：${run.answersLabel}` })
      : null,
    el("span", { class: "badge", "data-run-status": "", text: STATUS_TEXT[run.status] || run.status }),
    el("span", { class: "elapsed", "data-elapsed": "", text: "0.0 s" }),
    el("span", { class: "trace", "data-trace": "", text: run.traceId ? `trace ${shortHash(run.traceId)}` : "" }),
    el("span", { class: "spacer" }),
    el("button", {
      class: "button small ghost",
      type: "button",
      "data-action": "diagnose",
      text: "诊断",
      onclick: () => selectRun(run.id, { open: true }),
    }),
    el("button", {
      class: "button small ghost",
      type: "button",
      "data-action": "cancel",
      text: "取消",
      onclick: () => cancelRun(run),
    })
  );
  const stepGrid = el("div", { class: "steps", "data-steps": "" });
  const stream = el("div", { class: "run-stream", "data-stream": "" });
  const node = el("article", { class: "run", dataset: { runId: run.id } }, bar, stepGrid, stream);
  paintRun(run, node, { stream: true });
  return node;
}

function updateRun(run, { stream = false } = {}) {
  const node = runNode(run);
  if (node) paintRun(run, node, { stream });
}

function paintRun(run, node, { stream = false } = {}) {
  if (!node) return;
  const status = store.effectiveStatus(run);
  const badge = $("[data-run-status]", node);
  badge.textContent = STATUS_TEXT[status] || status;
  badge.className = `badge ${badgeClass(status)}`;
  const elapsed = $("[data-elapsed]", node);
  if (elapsed) {
    elapsed.textContent = formatElapsed(run.startedAt, run.finishedAt);
    elapsed.dataset.active = store.isActive(run) ? "true" : "false";
  }
  const cancel = $('[data-action="cancel"]', node);
  if (cancel) {
    cancel.hidden = !run.traceId || !store.isActive(run);
    cancel.disabled = run.cancelled;
    cancel.textContent = run.cancelled ? "取消中…" : "取消";
  }
  renderSteps(run, $("[data-steps]", node));
  if (stream) renderRunStream(run, $("[data-stream]", node));
}

function renderSteps(run, holder) {
  if (!holder) return;
  holder.replaceChildren(
    ...store.STEP_ORDER.map((code) => {
      const meta = stepMeta(code);
      const step = run.steps[code] || {};
      const tile = el(
        "div",
        { class: `step ${step.status || "PENDING"}`, dataset: { stepCode: code } },
        el("div", { class: "step-code", text: code }),
        el("div", { class: "step-name", text: meta.name }),
        el("div", { class: "step-summary", text: step.summary || meta.hint }),
        el("div", { class: "step-duration", text: step.durationMs !== undefined ? formatDuration(step.durationMs) : "" })
      );
      if (step.status === "DONE" && step.payload && Object.keys(step.payload).length) {
        tile.append(
          el(
            "details",
            { class: "step-detail" },
            el("summary", { text: "技术细节" }),
            el("pre", { text: pretty(step.payload) })
          )
        );
      }
      if (step.editable && step.stepId) {
        tile.append(
          el("button", {
            class: "fix",
            type: "button",
            text: "纠偏",
            onclick: () => openCorrection(run, code),
          })
        );
      }
      return tile;
    })
  );
}

function renderRunStream(run, holder) {
  if (!holder) return;
  const existing = charts.get(run.id);
  if (existing) {
    disposeChart(existing);
    charts.delete(run.id);
  }
  clear(holder);
  let content = 0;

  if (run.error) {
    holder.append(renderErrorCard(run, run.error));
    content += 1;
  }

  if (run.clarification) {
    holder.append(renderClarification(run, run.clarification));
    content += 1;
  }

  if (run.skillSlot) {
    holder.append(renderSkillSlot(run, run.skillSlot));
    content += 1;
  }

  if (run.table) {
    holder.append(renderTable(run.table));
    content += 1;
  }

  if (run.chartSpec) {
    const block = renderChart(run);
    if (block) {
      holder.append(block);
      content += 1;
    }
  }

  if (run.attribution) {
    holder.append(renderAttribution(run.attribution));
    content += 1;
  }

  if (run.receipt) {
    holder.append(renderReceipt(run.receipt));
    content += 1;
  }

  if (!content && run.done) {
    holder.append(
      el(
        "div",
        { class: "card" },
        el("h4", { text: "本次执行结束，但没有可展示的结果" }),
        el("p", { class: "muted", text: `终态：${fsmText(run.done.fsm_final_state)}` })
      )
    );
    content += 1;
  }

  if (!content && store.isActive(run) && !run.clarification) {
    holder.append(
      el(
        "div",
        { class: "card" },
        el("p", { class: "muted", text: "正在理解问题并准备白盒推导…" })
      )
    );
  }
}

function renderErrorCard(run, error) {
  const alternatives =
    error.details?.recommended_alternatives || error.details?.alternatives || [];
  const card = el(
    "div",
    { class: "card bad" },
    el(
      "div",
      { class: "card-head" },
      el("div", {}, el("h4", { text: error.error_code || "请求失败" }), el("p", { text: error.message || "未知错误" })),
      error.retryable ? el("span", { class: "chip warn", text: "可重试" }) : null
    )
  );
  if (alternatives.length) {
    card.append(
      el("p", { class: "muted tiny", text: "可以换一种已认证的问法：" }),
      el(
        "div",
        { class: "chips" },
        ...alternatives.map((alt) => {
          const label = alt.cn_name || alt.label || alt.query || alt.metric_uri || JSON.stringify(alt);
          const query = alt.query || alt.cn_name || alt.label || label;
          return el("button", {
            class: "suggestion",
            type: "button",
            text: label,
            onclick: () => sendQuery(query),
          });
        })
      )
    );
  }
  if (error.retryable) {
    const thread = store.findThreadByRun(state, run.id);
    if (thread) {
      card.append(
        el("button", {
          class: "button small",
          type: "button",
          text: "重试本次提问",
          onclick: () => sendQuery(thread.query),
        })
      );
    }
  }
  const details = error.details || {};
  if (Object.keys(details).length) {
    card.append(
      el(
        "details",
        {},
        el("summary", { class: "muted tiny", text: "错误详情" }),
        el("pre", { text: pretty(details) })
      )
    );
  }
  return card;
}

function renderClarification(run, card) {
  if (run.clarificationResolved) {
    return el(
      "div",
      { class: "card ok" },
      el("h4", { text: "已按你的选择继续" }),
      el("p", { class: "clarify-resolved", text: `已选择：${run.clarificationResolved.label}` }),
      el("p", { class: "muted tiny", text: "后续运行以最新结果为准；若使用补充改写，会在新提问中继续。" })
    );
  }
  const box = el(
    "div",
    { class: "card clarify-card" },
    el("h4", { text: card.prompt_title || "需要澄清" }),
    el("p", { class: "muted", text: clarifyReasonText(card.reason_code) })
  );
  const options = el("div", { class: "clarify-options" });
  for (const option of card.options || []) {
    options.append(
      el(
        "button",
        {
          class: "clarify-option",
          type: "button",
          onclick: () => chooseClarification(run, card, option, options),
        },
        el("strong", { text: option.label }),
        el("small", { text: option.business_definition || "" }),
        option.default_suggested ? el("span", { class: "chip ok", text: "推荐" }) : null
      )
    );
  }
  box.append(options);
  if (card.allow_custom_input) {
    if (card.reason_code === "UNDEFINED_THRESHOLD_CONSTANT") {
      const input = el("input", { type: "number", step: "0.01", placeholder: "自定义阈值，例如 60" });
      const apply = el("button", {
        class: "button",
        type: "button",
        text: "使用自定义值",
        onclick: () => {
          const value = Number(input.value);
          if (!Number.isFinite(value)) {
            toast("请输入合法数值", "bad");
            return;
          }
          chooseClarification(run, card, { label: `${value}`, slot_value: value, reason_code: card.reason_code }, options);
        },
      });
      box.append(el("div", { class: "clarify-custom" }, input, apply));
    } else {
      const input = el("input", {
        type: "text",
        placeholder: "补充时间、过滤条件或分组，例如：2026年10月 华东",
      });
      const apply = el("button", {
        class: "button",
        type: "button",
        text: "补充后重新提问",
        onclick: () => {
          const text = input.value.trim();
          if (!text) {
            toast("请先补充口径信息", "bad");
            return;
          }
          const thread = store.findThreadByRun(state, run.id);
          run.clarificationResolved = { label: `补充改写：${text.slice(0, 24)}` };
          updateRun(run, { stream: true });
          if (thread) updateThreadHead(thread);
          sendQuery(`${run.query}，${text}`);
        },
      });
      box.append(el("div", { class: "clarify-custom" }, input, apply));
    }
  }
  return box;
}

function chooseClarification(run, card, option, optionsNode) {
  const thread = store.findThreadByRun(state, run.id);
  if (!thread) return;
  let answers = null;
  let label = option.label || "已选择";
  if (option.metric_uri) {
    answers = { metric_uri: option.metric_uri };
  } else if (card.reason_code === "UNDEFINED_THRESHOLD_CONSTANT" && option.slot_value !== undefined && option.slot_value !== null) {
    const value = Number(option.slot_value);
    if (Number.isFinite(value)) {
      answers = { threshold_value: value };
      label = `${option.label || value}`;
    }
  } else if (typeof option.slot_value === "string" && option.slot_value) {
    answers = { domain_id: option.slot_value };
  }

  if (!answers) {
    toast("这个选项需要补充问法：请把时间、过滤条件或分组说得更具体后再发送。", "bad");
    $("#query-input").value = `${run.query} `;
    $("#query-input").focus();
    return;
  }

  for (const button of $$("button", optionsNode)) button.disabled = true;
  run.clarificationResolved = { label, answers };
  updateRun(run, { stream: true });
  updateThreadHead(thread);
  sendQuery(thread.query, { thread, answers, answersLabel: label });
}

function renderSkillSlot(run, slot) {
  const card = el(
    "div",
    { class: "card" },
    el("h4", { text: "认证技能可以接管这个问题" }),
    el("p", { class: "muted", text: `技能：${slot.skillUri}` }),
    el(
      "p",
      { class: "muted tiny", text: `缺失槽位：${(slot.missingSlots || []).join("、") || "无（可使用默认值）"}` }
    )
  );
  const defaults = Object.entries(slot.suggestedDefaults || {});
  if (defaults.length) {
    card.append(
      el(
        "div",
        { class: "chips" },
        ...defaults.map(([key, value]) => el("span", { class: "chip subtle", text: `${key}: ${String(value)}` }))
      )
    );
  }
  card.append(
    el("button", {
      class: "button",
      type: "button",
      text: "打开并启动技能",
      onclick: async () => {
        switchView("skills");
        await loadSkills();
        const skill = (state.caches.skills?.skills || []).find((item) => item.skill_uri === slot.skillUri);
        if (skill) startSkill(skill);
        else toast("当前身份不可见该技能", "bad");
      },
    })
  );
  return card;
}

function renderTable(table) {
  const columns = table.columns || [];
  const rows = table.rows || [];
  const notReady = [];
  const statusIndex = columns.findIndex((c) => /metric_status/.test(c.name));
  if (statusIndex >= 0) {
    const metricIndex = columns.findIndex((c) => c.name === "metric_uri");
    for (const row of rows) {
      if (row[statusIndex] === "DATA_NOT_READY") {
        notReady.push(metricIndex >= 0 ? metricLabel(row[metricIndex]) : `第 ${rows.indexOf(row) + 1} 行`);
      }
    }
  }

  const block = el("div", { class: "table-block" });
  block.append(
    el(
      "div",
      { class: "table-toolbar" },
      el("span", { text: `${rows.length} 行 · ${columns.length} 列${notReady.length ? ` · ${notReady.length} 个指标未就绪` : ""}` }),
      el("button", {
        class: "button small ghost",
        type: "button",
        text: "导出 CSV",
        onclick: () => downloadCsv(`databot-result-${Date.now()}.csv`, columns.map((c) => c.name), rows),
      })
    )
  );
  const scroll = el("div", { class: "table-scroll" });
  const tableNode = el("table");
  tableNode.append(
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        ...columns.map((column) =>
          el("th", { title: column.semantic_uri || column.name, text: columnLabel(column.name) })
        )
      )
    )
  );
  const body = el("tbody");
  for (const row of rows) {
    const isNotReady = statusIndex >= 0 && row[statusIndex] === "DATA_NOT_READY";
    const tr = el("tr", { class: isNotReady ? "row-not-ready" : "" });
    columns.forEach((column, index) => {
      const value = row[index];
      if (/status/.test(column.name) || column.name === "crossed") {
        const text = formatNumber(value, column.name, column.semantic_uri);
        const cls = value === "DATA_NOT_READY" ? "bad" : value === "READY" ? "ok" : "";
        tr.append(el("td", {}, emptyCell(value) ? el("span", { class: "empty-cell", text: "—" }) : el("span", { class: `chip ${cls}`, text })));
        return;
      }
      const numeric = typeof value === "number";
      const text =
        column.name === "metric_uri" && typeof value === "string" && value
          ? metricLabel(value)
          : formatNumber(value, column.name, column.semantic_uri);
      const td = el("td", {
        class: numeric ? "num" : emptyCell(value) ? "empty-cell" : "",
        title: emptyCell(value) ? "空值：数据未就绪或缺失，不当作 0" : String(value),
        text,
      });
      tr.append(td);
    });
    body.append(tr);
  }
  tableNode.append(body);
  scroll.append(tableNode);
  block.append(scroll);

  if (notReady.length) {
    block.append(
      el(
        "div",
        { class: "callout" },
        `未就绪指标：${notReady.join("、")}。未锁账或水位未到的值按空值返回，禁止当作 0 汇报。`
      )
    );
  }
  return block;
}

function renderChart(run) {
  const data = run.chartSpec;
  if (!data?.spec) return null;
  const holder = el("div", { class: "chart" });
  const block = el(
    "div",
    { class: "chart-block" },
    el(
      "div",
      { class: "chart-head" },
      el("span", { text: friendlyChartTitle(data.spec.title?.text) }),
      el("span", { text: data.fallback_table_only ? "已降级为表格" : "ECharts v5" })
    ),
    holder
  );
  requestAnimationFrame(() => {
    try {
      if (!holder.isConnected) return;
      if (!window.echarts) {
        holder.textContent = "图表库未加载，可查看上方表格。";
        return;
      }
      const option = { ...data.spec, backgroundColor: "transparent" };
      delete option.title;
      delete option.dataBinding;
      option.grid = { ...(option.grid || {}), left: Math.max(Number(option.grid?.left) || 48, 76) };
      option.series = (option.series || []).map((series) => ({
        ...series,
        name: series.name && series.name.includes("/") ? friendlyChartTitle(series.name) : series.name,
      }));
      const valueFormatter = (value) => compactNumber(value);
      const categoryFormatter = (value) => codeLabel(value);
      const axisWith = (axis, formatter) => {
        if (!axis) return axis;
        if (Array.isArray(axis)) return axis.map((item) => axisWith(item, formatter));
        return { ...axis, axisLabel: { ...(axis.axisLabel || {}), formatter } };
      };
      if (option.xAxis) option.xAxis = axisWith(option.xAxis, categoryFormatter);
      if (option.yAxis) option.yAxis = axisWith(option.yAxis, valueFormatter);
      // 后端 chart_spec 只给出编码骨架，真实行在 table_payload；按 dataBinding 注入 dataset。
      if (run.table?.rows?.length && run.table.columns?.length) {
        option.dataset = {
          source: run.table.rows.map((row) =>
            Object.fromEntries(run.table.columns.map((column, index) => [column.name, row[index]]))
          ),
        };
        holder.dataset.rows = String(run.table.rows.length);
      }
      const chart = window.echarts.init(holder, null, { renderer: "canvas" });
      chart.setOption(option);
      charts.set(run.id, chart);
      holder.dataset.ready = "true";
    } catch (error) {
      holder.textContent = `图表渲染失败：${error.message}`;
    }
  });
  return block;
}

function friendlyChartTitle(text) {
  if (!text) return "图表";
  return text.replace(/^([A-Za-z_]+)\/([A-Za-z0-9_]+)/, (_match, domain, metric) =>
    metricLabel(`metric://${domain}/${metric}@v1`)
  );
}

function renderAttribution(data) {
  const contributors = data.top_contributors || [];
  const values = contributors.map((item) => Math.abs(Number(item.delta ?? item.contribution ?? item.value ?? item.score ?? 0)));
  const max = Math.max(1, ...values);
  const card = el(
    "div",
    { class: "card" },
    el(
      "div",
      { class: "card-head" },
      el(
        "div",
        {},
        el("h4", { text: `确定性归因 · ${data.method}` }),
        el("p", {
          class: "muted tiny",
          text: `${data.baseline_period} → ${data.current_period} · Δ ${formatNumber(data.total_delta)}（${(Number(data.total_delta_pct || 0) * 100).toFixed(2)}%）`,
        })
      )
    )
  );
  if (contributors.length) {
    const list = el("div", { class: "attr-list" });
    contributors.forEach((item, index) => {
      const label = item.label || item.dimension_value || item.key || `贡献 ${index + 1}`;
      const raw = item.delta ?? item.contribution ?? item.value ?? item.score ?? 0;
      const width = `${(values[index] / max) * 100}%`;
      list.append(
        el(
          "div",
          { class: "attr-row" },
          el("span", { text: label, title: label }),
          el("div", { class: "attr-bar" }, el("span", { style: { width } })),
          el("span", { class: "v", text: formatNumber(raw) })
        )
      );
    });
    card.append(list);
  }
  card.append(el("details", {}, el("summary", { class: "muted tiny", text: "归因明细" }), el("pre", { text: pretty(data) })));
  return card;
}

function renderReceipt(receipt) {
  const info = certificationInfo(receipt.certification_level);
  const cls = info.className === "bad" ? "bad" : info.className === "warn" ? "warn" : "";
  const watermarks = receipt.per_metric_watermarks || [];
  const degradations = receipt.degradations || [];
  const card = el("div", { class: `receipt-card ${cls}` });
  card.append(
    el(
      "div",
      { class: "receipt-head" },
      el("div", {}, el("h4", { text: "可验证数字凭证" }), el("p", { class: "receipt-meaning", text: info.meaning })),
      el("span", { class: `badge ${receipt.certification_level}`, text: info.label })
    )
  );
  card.append(
    el(
      "dl",
      { class: "receipt-grid" },
      kvItem("权限范围", receipt.applied_rls_summary || "—"),
      kvItem("指标水位", watermarks.length ? `${watermarks.length} 个指标` : "未登记"),
      kvItem("规格指纹", el("code", { text: shortHash(receipt.spec_hash, 16) })),
      kvItem("结果指纹", el("code", { text: shortHash(receipt.result_hash, 16) })),
      kvItem("应用纠偏", `${(receipt.applied_correction_ids || []).length} 条`),
      kvItem("凭证 ID", el("code", { text: shortHash(receipt.receipt_id, 16) }))
    )
  );
  if (watermarks.length) {
    const list = el("div", { class: "chips", style: { marginTop: "10px" } });
    for (const item of watermarks) {
      list.append(
        el("span", {
          class: `chip ${item.dqc_status === "PASSED" ? "ok" : item.dqc_status === "PENDING" ? "warn" : "bad"}`,
          title: `${item.metric_uri} · DQC ${item.dqc_status}`,
          text: `${metricLabel(item.metric_uri)} · ${item.watermark}`,
        })
      );
    }
    card.append(list);
  }
  if (degradations.length) {
    card.append(
      el(
        "div",
        { class: "degradation-list" },
        ...degradations.map((code) => el("span", { class: "degradation", title: degradationText(code), text: code }))
      )
    );
    card.append(el("p", { class: "muted tiny", text: degradations.map(degradationText).join(" ") }));
  }
  card.append(el("details", {}, el("summary", { class: "muted tiny", text: "凭证原始 JSON" }), el("pre", { text: pretty(receipt) })));
  return card;
}

function kvItem(label, value) {
  return el("div", {}, el("dt", { text: label }), el("dd", {}, value instanceof Node ? value : String(value)));
}

async function cancelRun(run) {
  if (!run.traceId || run.cancelled) {
    toast("本次运行还没有 trace，暂时无法取消", "bad");
    return;
  }
  run.cancelled = true;
  updateRun(run);
  try {
    await api.request(`/api/v1/executions/${encodeURIComponent(run.traceId)}/cancel`, { method: "POST", body: {} });
    toast("已请求取消，正在终止物理查询", "ok");
  } catch (error) {
    if (error.code === "ERR_TRACE_NOT_RUNNING") {
      toast("运行已经结束", "ok");
    } else {
      run.cancelled = false;
      toast(`取消失败：${error.message}`, "bad");
    }
    updateRun(run);
  }
}

function clearChat() {
  disposeAllCharts();
  state.threads = [];
  state.selectedRunId = null;
  state.feedback = {};
  state.sessionId = newSessionId();
  renderFeed();
  renderInspector();
  toast("会话已清空", "ok");
}

async function runDemo() {
  $("#user-select").value = "u_exec_ceo";
  if (state.user === "u_exec_ceo") clearChat();
  else await switchUser("u_exec_ceo");
  switchView("chat");
  await sendQuery("2026年11月财务口径净收入");
}

function disposeAllCharts() {
  for (const chart of charts.values()) disposeChart(chart);
  charts.clear();
}

/* ------------------------------------------------------------------ */
/* Inspector                                                          */
/* ------------------------------------------------------------------ */
function openInspector() {
  document.body.classList.add("inspector-open");
  if (window.matchMedia("(max-width: 1360px)").matches) $("#scrim").hidden = false;
  renderInspector();
}

function closeInspector() {
  document.body.classList.remove("inspector-open");
  $("#scrim").hidden = true;
}

function selectRun(runId, { open = false } = {}) {
  state.selectedRunId = runId;
  if (open) openInspector();
  renderInspector();
}

function renderInspector() {
  const holder = $("#inspector-body");
  const run = state.selectedRunId ? store.findRun(state, state.selectedRunId) : null;
  if (!run) {
    holder.replaceChildren(inspectorEmpty());
    return;
  }
  const status = store.effectiveStatus(run);
  const receipt = run.receipt;
  const sequence = [];
  sequence.push(
    el(
      "div",
      { class: "insp-section" },
      el("h3", { text: "本次运行" }),
      el("div", { class: "insp-query", text: run.query }),
      el(
        "div",
        { class: "button-row", style: { marginTop: "4px" } },
        el("span", { class: `badge ${badgeClass(status)}`, text: STATUS_TEXT[status] || status }),
        el("span", { class: "muted tiny", id: "insp-elapsed", text: formatElapsed(run.startedAt, run.finishedAt) })
      )
    )
  );

  const diagnostics = run.diagnostics;
  if (run.traceId) {
    sequence.push(
      el(
        "div",
        { class: "insp-section" },
        el("h3", { text: "溯源标识" }),
        el(
          "div",
          { class: "insp-kv" },
          el("dt", { text: "trace_id" }),
          el("dd", {}, el("code", { text: run.traceId }))
        ),
        el(
          "div",
          { class: "button-row" },
          el("button", {
            class: "button small ghost",
            type: "button",
            text: "复制 trace",
            onclick: () => copyText(run.traceId, "trace_id 已复制"),
          }),
          el("button", {
            class: "button small ghost",
            type: "button",
            text: "定位推导链",
            onclick: () => {
              runNode(run)?.scrollIntoView({ behavior: "smooth", block: "start" });
              closeInspector();
            },
          })
        )
      )
    );
  }

  if (diagnostics) {
    sequence.push(renderDiagnostics(diagnostics, run));
  } else if (run.traceId) {
    sequence.push(el("p", { class: "muted tiny", text: "正在读取执行诊断…" }));
    fetchDiagnostics(run);
  }

  sequence.push(renderFeedback(run));

  if (run.steps && Object.values(run.steps).some((step) => step.editable)) {
    sequence.push(
      el(
        "div",
        { class: "insp-section" },
        el("h3", { text: "步级纠偏" }),
        el("p", { class: "muted tiny", text: "在推导链上选择可编辑步骤，把业务习惯固化为个人规则。" }),
        el("button", {
          class: "button small",
          type: "button",
          text: "打开纠偏表单",
          onclick: () => openCorrection(run),
        })
      )
    );
  }

  holder.replaceChildren(...sequence);
}

function inspectorEmpty() {
  return el(
    "div",
    { class: "insp-section" },
    el("h3", { text: "还没有选中运行" }),
    el("p", { class: "muted", text: "发送问题，或点击任意运行的“诊断”，这里会展示车道、Gate 校验与凭证。" }),
    el(
      "div",
      { class: "legend" },
      el(
        "div",
        { class: "legend-item" },
        el("span", { class: "badge CERTIFIED", text: "已认证" }),
        el("span", { text: "指标已认证，四道校验通过，可直接汇报。" })
      ),
      el(
        "div",
        { class: "legend-item" },
        el("span", { class: "badge EXPLORATORY", text: "探索性" }),
        el("span", { text: "结果可用但未达认证条件，汇报时请标注。" })
      ),
      el(
        "div",
        { class: "legend-item" },
        el("span", { class: "badge PARTIAL_NOT_READY", text: "部分未就绪" }),
        el("span", { text: "部分指标未锁账或水位未到，空值不是 0。" })
      )
    )
  );
}

function renderDiagnostics(data, run) {
  if (data.error) {
    return el(
      "div",
      { class: "insp-section" },
      el("h3", { text: "白盒诊断" }),
      el("p", { class: "muted tiny", text: `诊断读取失败：${data.error}` })
    );
  }
  const stale = run?.done && (!data.fsm_final_state || data.fsm_final_state === "RUNNING");
  const finalState = stale ? run.done.fsm_final_state : data.fsm_final_state;
  const gate = (label, value, detail = "") => {
    const state = value === null || value === undefined ? "na" : value ? "pass" : "fail";
    const text = state === "na" ? "未执行" : state === "pass" ? "通过" : "未通过";
    return el(
      "div",
      { class: "gate-row" },
      el("span", { text: `${label}${detail ? ` · ${detail}` : ""}` }),
      el("span", { class: `gate-${state}`, text })
    );
  };
  const lineage = data.lineage_receipt || {};
  return el(
    "div",
    { class: "insp-section" },
    el("h3", { text: "白盒诊断" }),
    el(
      "div",
      { class: "insp-kv" },
      el("dt", { text: "终态" }),
      el("dd", { text: fsmText(finalState) }),
      el("dt", { text: "车道" }),
      el("dd", { text: stale ? "执行账本收口中…" : data.routed_lane || "—" }),
      el("dt", { text: "执行耗时" }),
      el("dd", { text: formatDuration(data.execution_latency_ms) }),
      el("dt", { text: "引擎" }),
      el("dd", { text: lineage.engine_id || "—" }),
      el("dt", { text: "行数" }),
      el("dd", { text: lineage.row_count ?? "—" }),
      el("dt", { text: "缓存" }),
      el("dd", { text: lineage.cached ? "命中" : "未命中" }),
      el("dt", { text: "消歧状态" }),
      el("dd", { text: data.step4_disambiguation_state || "—" })
    ),
    el(
      "div",
      { class: "gate-list" },
      gate("Gate 1 DSL Schema", data.gate1_dsl_schema_pass),
      gate("Gate 2 静态代数", data.gate2_static_algebra_pass),
      gate("Gate 3 语义回读", data.gate3_backtrans_score === null ? null : Number(data.gate3_backtrans_score) >= 0.85, data.gate3_backtrans_score === null ? "" : `score ${Number(data.gate3_backtrans_score).toFixed(2)}`),
      gate("Gate 4 数值合理性", data.gate4_sanity_guard_pass)
    ),
    (data.degradations || []).length
      ? el(
          "div",
          { class: "degradation-list" },
          ...data.degradations.map((code) => el("span", { class: "degradation", title: degradationText(code), text: code }))
        )
      : null,
    (data.degradations || []).length
      ? el("p", { class: "muted tiny", text: data.degradations.map(degradationText).join(" ") })
      : null
  );
}

async function fetchDiagnostics(run, attempt = 0) {
  if (attempt === 0 && (run.diagnosticsRequested || !run.traceId)) return;
  if (!run.traceId) return;
  if (attempt === 0) run.diagnosticsRequested = true;
  try {
    const data = await api.request(`/api/v1/executions/${encodeURIComponent(run.traceId)}`);
    const stale = run.done && (!data.fsm_final_state || data.fsm_final_state === "RUNNING");
    if (stale && attempt < 4) {
      setTimeout(() => fetchDiagnostics(run, attempt + 1), 500);
      return;
    }
    run.diagnostics = data;
  } catch (error) {
    run.diagnostics = { error: error.message };
  }
  if (state.selectedRunId === run.id) renderInspector();
}

function renderFeedback(run) {
  const existing = state.feedback[run.id];
  const section = el("div", { class: "insp-section" }, el("h3", { text: "结果反馈" }));
  if (existing?.accepted) {
    section.append(
      el("p", { class: "muted", text: existing.rating === 1 ? "已记录：这个结果有帮助。" : "已记录：这个结果需要改进。" }),
      el("p", { class: "muted tiny", text: `反馈 ID ${shortHash(existing.feedback_id)}` })
    );
    return section;
  }
  if (!run.traceId) {
    section.append(el("p", { class: "muted tiny", text: "运行产生 trace 后即可反馈。" }));
    return section;
  }
  const formHolder = el("div", { class: "feedback-form" });
  section.append(
    el(
      "div",
      { class: "feedback-buttons" },
      el("button", {
        class: "button small",
        type: "button",
        text: "有帮助",
        onclick: () => submitFeedback(run, 1),
      }),
      el("button", {
        class: "button small",
        type: "button",
        text: "有问题",
        onclick: () => {
          formHolder.hidden = false;
        },
      })
    ),
    formHolder
  );
  formHolder.hidden = true;
  const reason = el(
    "select",
    {},
    el("option", { value: "", text: "选择问题类型" }),
    ...Object.entries(FEEDBACK_REASONS).map(([value, text]) => el("option", { value, text }))
  );
  const comment = el("input", { placeholder: "补充说明（可选）", maxlength: "1000" });
  const submit = el("button", {
    class: "button small primary",
    type: "button",
    text: "提交反馈",
    onclick: () => submitFeedback(run, -1, { reason_code: reason.value || null, comment: comment.value || null }),
  });
  formHolder.append(reason, comment, submit);
  return section;
}

async function submitFeedback(run, rating, extras = {}) {
  if (!run.traceId) return;
  try {
    const result = await api.request(`/api/v1/executions/${encodeURIComponent(run.traceId)}/feedback`, {
      method: "POST",
      body: { rating, ...extras },
    });
    state.feedback[run.id] = { ...result, rating };
    toast("反馈已记录，感谢", "ok");
    renderInspector();
  } catch (error) {
    toast(`反馈提交失败：${error.message}`, "bad");
  }
}

/* ------------------------------------------------------------------ */
/* Correction modal                                                   */
/* ------------------------------------------------------------------ */
function fillCorrectionTemplate(template) {
  const phrase = $("#correction-phrase").value;
  if (template === "custom") return;
  const builder = CORRECTION_TEMPLATES[template];
  $("#correction-patch").value = pretty(builder(phrase));
}

function openCorrection(run, preferredStep = null) {
  if (!run.traceId) {
    toast("运行还没有 trace，暂时不能纠偏", "bad");
    return;
  }
  const steps = Object.entries(run.steps)
    .filter(([, step]) => step.status === "DONE" && step.stepId)
    .map(([code, step]) => ({ code, ...step }));
  if (!steps.length) {
    toast("本次运行还没有可纠偏的已完成步骤", "bad");
    return;
  }
  correctionTarget = { run, steps };
  const select = $("#correction-step");
  select.replaceChildren(
    ...steps.map((step) =>
      el("option", {
        value: step.stepId,
        text: `${stepMeta(step.code).name}（${step.code}）`,
        selected: preferredStep === step.code,
      })
    )
  );
  $("#modal-title").textContent = `步级纠偏 · ${run.query.slice(0, 30)}`;
  $("#correction-phrase").value = "";
  $("#correction-type").value = "FILTER_BINDING_FIX";
  $("#correction-template").value = "FILTER_BINDING_FIX";
  fillCorrectionTemplate("FILTER_BINDING_FIX");
  $("#correction-rationale").value = "";
  $("#correction-result").hidden = true;
  $("#correction-result").textContent = "";
  $("#modal-backdrop").hidden = false;
  setTimeout(() => $("#correction-phrase").focus(), 30);
}

function closeModal() {
  $("#modal-backdrop").hidden = true;
  correctionTarget = null;
}

async function submitCorrection() {
  if (!correctionTarget) return;
  const { run } = correctionTarget;
  let patch;
  try {
    patch = JSON.parse($("#correction-patch").value || "{}");
  } catch (error) {
    showCorrectionResult(`补丁不是合法 JSON：${error.message}`, true);
    return;
  }
  const button = $("#correction-submit");
  button.disabled = true;
  button.textContent = "提交中…";
  try {
    const record = await api.request(`/api/v1/executions/${encodeURIComponent(run.traceId)}/corrections`, {
      method: "POST",
      body: {
        step_id: $("#correction-step").value,
        correction_type: $("#correction-type").value,
        target_phrase: $("#correction-phrase").value.trim() || "未命名短语",
        structured_patch_ast: patch,
        rationale: $("#correction-rationale").value.trim() || "web console correction",
        auto_rerun: false,
      },
    });
    showCorrectionResult(pretty(record), false);
    toast(`个人纠偏已生效：${record.correction_id}`, "ok");
    loadRules(true);
  } catch (error) {
    const detail = error.details?.violation_code || error.code;
    showCorrectionResult(`${detail || "纠偏失败"}\n${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "提交个人纠偏";
  }
}

function showCorrectionResult(text, isError) {
  const node = $("#correction-result");
  node.hidden = false;
  node.textContent = text;
  node.style.color = isError ? "var(--bad)" : "var(--ink-2)";
}

/* ------------------------------------------------------------------ */
/* KPI board                                                          */
/* ------------------------------------------------------------------ */
async function loadKpi(force = false) {
  const grid = $("#kpi-grid");
  if (!state.caches.kpi || force) {
    grid.replaceChildren(...Array.from({ length: 3 }, () => el("div", { class: "kpi-card skeleton", text: "加载中" })));
    try {
      const data = await api.request("/api/v1/kpi-cards");
      state.caches.kpi = data.cards || [];
    } catch (error) {
      state.caches.kpi = { error: error.message };
    }
  }
  renderKpi();
}

function renderKpi() {
  const grid = $("#kpi-grid");
  const cards = state.caches.kpi;
  if (!Array.isArray(cards)) {
    grid.replaceChildren(emptyPanel("KPI 看板暂不可用", cards?.error || "扩展未启用"));
    return;
  }
  if (!cards.length) {
    grid.replaceChildren(
      emptyPanel(
        "当前身份还没有 KPI 卡片",
        "KPI 卡片由预置配置或带 DSL 的创建接口生成，读侧只展示你本人可见的卡片。"
      )
    );
    return;
  }
  grid.replaceChildren(
    ...cards.map((card) => {
      const valueMissing = card.metric_value === null || card.metric_value === undefined;
      const info = certificationInfo(card.certification_level);
      return el(
        "article",
        { class: "kpi-card", dataset: { cardId: card.card_id } },
        el(
          "div",
          { class: "kpi-top" },
          el("div", {}, el("h3", { text: card.title || "KPI 卡片" }), el("div", { class: "metric", text: card.metric_uri ? metricLabel(card.metric_uri) : domainLabel(card.domain_id) })),
          el("span", { class: `badge ${card.certification_level}`, text: info.label })
        ),
        el("div", { class: `kpi-value ${valueMissing ? "missing" : ""}`, text: valueMissing ? "未就绪" : formatNumber(card.metric_value) }),
        el(
          "div",
          { class: "kpi-meta" },
          el("span", { text: `水位 ${card.watermark || "—"}` }),
          el("span", { text: `计算于 ${formatDateTime(card.computed_at)}` }),
          el("span", { text: `spec ${shortHash(card.spec_hash)}` }),
          valueMissing ? el("span", { class: "muted tiny", text: info.meaning }) : null
        ),
        el(
          "div",
          { class: "kpi-actions" },
          el("button", {
            class: "button small",
            type: "button",
            text: "刷新",
            onclick: () => refreshKpi(card),
          }),
          el("button", {
            class: "button small ghost",
            type: "button",
            text: "去问数追问",
            onclick: () => {
              switchView("chat");
              $("#query-input").value = `${card.metric_uri ? metricName(card.metric_uri) : card.title} `;
              $("#query-input").focus();
            },
          })
        )
      );
    })
  );
}

async function refreshKpi(card) {
  try {
    const updated = await api.request(`/api/v1/kpi-cards/${encodeURIComponent(card.card_id)}/refresh`, {
      method: "POST",
      body: {},
    });
    const index = state.caches.kpi.findIndex((item) => item.card_id === card.card_id);
    if (index >= 0) state.caches.kpi[index] = updated;
    renderKpi();
    toast(`${card.title || "KPI 卡片"} 已刷新`, "ok");
  } catch (error) {
    toast(`刷新失败：${error.message}`, "bad");
  }
}

async function refreshAllKpi() {
  const cards = state.caches.kpi;
  if (!Array.isArray(cards) || !cards.length) {
    await loadKpi(true);
    return;
  }
  toast(`正在刷新 ${cards.length} 张卡片…`);
  for (const card of [...cards]) await refreshKpi(card);
}

/* ------------------------------------------------------------------ */
/* Skills                                                             */
/* ------------------------------------------------------------------ */
async function loadSkills(force = false) {
  const grid = $("#skills-grid");
  if (!state.caches.skills || force) {
    grid.replaceChildren(...Array.from({ length: 3 }, () => el("div", { class: "skill-card skeleton", text: "加载中" })));
    try {
      const data = await api.request("/api/v1/skills");
      state.caches.skills = data;
    } catch (error) {
      state.caches.skills = { error: error.message };
    }
  }
  renderSkills();
}

const SLOT_LABELS = { target_metric: "指标", time_window: "时间窗", threshold: "阈值" };
const TIME_WINDOW_LABELS = {
  LAST_7D_VS_PRIOR_WEEK: "近 7 天 vs 前一周",
  LAST_30D_VS_PRIOR_30D: "近 30 天 vs 前 30 天",
};

function skillSlotLabel(key) {
  return SLOT_LABELS[key] || key;
}

function skillSlotValue(value) {
  if (typeof value === "string") {
    if (value.startsWith("metric://")) return metricLabel(value);
    if (TIME_WINDOW_LABELS[value]) return TIME_WINDOW_LABELS[value];
  }
  return String(value);
}

function subPlanLabel(sub, index) {
  const raw = sub?.lineage_watermark?.formula_summary || "";
  const tail = raw.split(/[｜|]/).pop().trim();
  if (/baseline/i.test(tail)) return "基线期";
  if (/current/i.test(tail)) return "本期";
  return tail || `子计划 ${index + 1}`;
}

function renderSkills() {
  const grid = $("#skills-grid");
  const data = state.caches.skills;
  if (!data || data.error) {
    grid.replaceChildren(emptyPanel("技能暂不可用", data?.error || "扩展未启用"));
    return;
  }
  const skills = data.skills || [];
  if (!skills.length) {
    grid.replaceChildren(emptyPanel("当前身份暂无可见技能", "技能按部门与权限范围过滤。"));
    return;
  }
  grid.replaceChildren(
    ...skills.map((skill) => {
      const session = state.skillSessions[skill.skill_uri];
      const card = el(
        "article",
        { class: "skill-card", dataset: { skillUri: skill.skill_uri } },
        el(
          "div",
          { class: "kpi-top" },
          el("div", {}, el("h3", { text: skill.display_name || skill.skill_uri }), el("div", { class: "metric", text: skill.skill_uri })),
          el("span", { class: `chip ${skill.executable ? "ok" : "subtle"}`, text: skill.executable ? "可执行" : "待开放" })
        ),
        el("p", { class: "summary", text: skill.summary || "" }),
        el(
          "div",
          { class: "meta" },
          el("span", { class: "chip subtle", text: `部门 ${domainLabel(skill.domain_id)}` }),
          el("span", { class: "chip subtle", text: `归因 ${skill.attribution_operator}` }),
          el("span", { class: "chip subtle", text: `最多 ${skill.max_subqueries} 个子查询` })
        )
      );
      const sessionHolder = el("div", { class: "skill-session", "data-skill-session": "" });
      if (session) {
        sessionHolder.replaceChildren(...renderSkillSession(skill, session));
      } else {
        sessionHolder.append(
          el("button", {
            class: "button",
            type: "button",
            text: "发起技能会话",
            disabled: !skill.executable,
            title: skill.executable ? "" : "该技能的自动分组执行待生产侧接入",
            onclick: () => startSkill(skill),
          })
        );
      }
      card.append(sessionHolder);
      return card;
    })
  );
}

async function startSkill(skill) {  const existing = state.skillSessions[skill.skill_uri];
  if (existing?.loading) return;
  state.skillSessions[skill.skill_uri] = { loading: true, skill };
  renderSkills();
  try {
    const session = await api.request(`/api/v1/skills/${skill.skill_id}/sessions`, { method: "POST", body: {} });
    const slots = await api.request(`/api/v1/skills/sessions/${session.session_id}/slots`, {
      method: "POST",
      body: { slots: {}, reference_date: state.referenceDate },
    });
    state.skillSessions[skill.skill_uri] = { skill, session, slots, loading: false };
    toast(`${skill.display_name} 会话已就绪`, "ok");
  } catch (error) {
    state.skillSessions[skill.skill_uri] = { skill, error: error, loading: false };
    toast(`技能会话失败：${error.message}`, "bad");
  }
  renderSkills();
}

function renderSkillSession(skill, session) {
  if (session.loading) {
    return [el("p", { class: "muted tiny", text: "正在创建技能会话并校验槽位…" })];
  }
  if (session.error) {
    return [
      el("p", { class: "muted", text: `${session.error.code || "错误"}：${session.error.message}` }),
      el("p", { class: "muted tiny", text: pretty(session.error.details || {}) }),
    ];
  }
  const nodes = [];
  const ready = session.slots?.status === "READY";
  nodes.push(
    el(
      "div",
      { class: "button-row" },
      el("span", { class: `badge ${ready ? "CERTIFIED" : "CLARIFYING"}`, text: ready ? "槽位就绪" : "需要补充槽位" }),
      el("span", { class: "muted tiny", text: `会话 ${shortHash(session.session.session_id)}` }),
      el("button", {
        class: "button small ghost",
        type: "button",
        text: "重新发起",
        onclick: () => startSkill(skill),
      })
    )
  );
  const slots = session.slots?.prefilled_slots || {};
  if (Object.keys(slots).length) {
    nodes.push(
      el(
        "div",
        { class: "chips" },
        ...Object.entries(slots).map(([key, value]) =>
          el("span", { class: "chip subtle", text: `${skillSlotLabel(key)}：${skillSlotValue(value)}` })
        )
      )
    );
  }
  const missing = session.slots?.missing_slots || [];
  if (missing.length) nodes.push(el("p", { class: "muted tiny", text: `缺失槽位：${missing.join("、")}` }));
  if (session.slots?.errors?.length) {
    nodes.push(el("p", { class: "muted tiny", text: `槽位错误：${session.slots.errors.join("；")}` }));
  }
  if (typeof slots.time_window === "string") {
    const select = el(
      "select",
      {},
      el("option", { value: "LAST_7D_VS_PRIOR_WEEK", text: "近 7 天 vs 前一周" }),
      el("option", { value: "LAST_30D_VS_PRIOR_30D", text: "近 30 天 vs 前 30 天" }),
      el("option", { value: "LAST_MONTH", text: "上月" })
    );
    select.value = slots.time_window;
    nodes.push(
      el(
        "div",
        { class: "slot-editor" },
        el("label", { class: "field" }, el("span", { text: "调整时间窗" }), select),
        el("button", {
          class: "button small",
          type: "button",
          text: "应用槽位",
          onclick: async () => {
            try {
              const updated = await api.request(`/api/v1/skills/sessions/${session.session.session_id}/slots`, {
                method: "POST",
                body: { slots: { time_window: select.value }, reference_date: state.referenceDate },
              });
              session.slots = updated;
              session.result = null;
              toast("槽位已更新，可重新执行", "ok");
            } catch (error) {
              toast(`槽位更新失败：${error.message}`, "bad");
            }
            renderSkills();
          },
        })
      )
    );
  }
  const plan = session.slots?.plan;
  if (plan?.sub_plans?.length) {
    const list = el("div", { class: "plan-list" });
    plan.sub_plans.forEach((sub, index) => {
      list.append(
        el(
          "div",
          { class: "plan-item" },
          el("span", { text: subPlanLabel(sub, index) }),
          el("span", { class: "muted", text: (sub.locked_metrics || []).map(metricLabel).join("、") })
        )
      );
    });
    nodes.push(el("div", {}, el("p", { class: "muted tiny", text: "剧本子计划" }), list));
  }
  if (session.result) {
    nodes.push(...renderSkillResult(session, plan));
  } else if (session.executing) {
    nodes.push(el("button", { class: "button primary", type: "button", text: "执行中…", disabled: true }));
  } else if (ready) {
    nodes.push(
      el("button", {
        class: "button primary",
        type: "button",
        text: `执行剧本（真实 Doris · 基准日 ${state.referenceDate}）`,
        onclick: () => executeSkill(skill, session),
      })
    );
  }
  if (session.slots?.status !== "READY") {
    nodes.push(el("p", { class: "muted tiny", text: "当前技能需要补充槽位后才能执行；v1 控制台暂未开放槽位编辑。" }));
  }
  return nodes;
}

async function executeSkill(skill, session) {
  session.executing = true;
  renderSkills();
  try {
    const result = await api.request(`/api/v1/skills/sessions/${session.session.session_id}/execute`, {
      method: "POST",
      body: { reference_date: state.referenceDate },
    });
    session.result = result;
    session.executing = false;
    toast(`${skill.display_name} 执行完成`, "ok");
  } catch (error) {
    session.error = error;
    session.executing = false;
    toast(`技能执行失败：${error.message}`, "bad");
  }
  renderSkills();
}

function renderSkillResult(session, plan) {
  const result = session.result;
  const nodes = [
    el(
      "p",
      { class: "muted tiny", text: `执行完成 · trace ${shortHash(result.trace_id)} · ${result.results?.length || 0} 个子计划结果` }
    ),
  ];
  (result.results || []).forEach((item, index) => {
    const sub = plan?.sub_plans?.[index];
    const label = subPlanLabel(sub, index);
    const receipt = item.receipt || {};
    nodes.push(
      el(
        "div",
        { class: "card" },
        el(
          "div",
          { class: "card-head" },
          el("div", {}, el("h4", { text: label }), el("p", { class: "muted tiny", text: (item.columns || []).map(columnLabel).join(" · ") })),
          el("span", { class: `badge ${receipt.certification_level || ""}`, text: certificationInfo(receipt.certification_level).label })
        ),
        el("p", {
          class: "muted tiny",
          text: `权限 ${receipt.applied_rls_summary || "—"} · 凭证 ${shortHash(receipt.receipt_id)} · 耗时 ${formatDuration(receipt.latency_ms)}`,
        }),
        el("div", { class: "degradation-list" }, ...(receipt.degradations || []).map((code) => el("span", { class: "degradation", text: code })))
      )
    );
    nodes.push(renderTable({ columns: (item.columns || []).map((name) => ({ name, semantic_uri: "", data_type: "decimal" })), rows: item.rows || [] }));
  });
  nodes.push(
    el("p", {
      class: "muted tiny",
      text: "按维度自动分组归因待生产侧 grouped replay 接入；当前结果为认证剧本的真实 Doris 子计划。",
    })
  );
  return nodes;
}

/* ------------------------------------------------------------------ */
/* Subscriptions                                                      */
/* ------------------------------------------------------------------ */
async function loadSubscriptions(force = false) {
  const holder = $("#subscriptions-list");
  if (!state.caches.subscriptions || force) {
    holder.replaceChildren(el("div", { class: "sub-card skeleton", text: "加载中" }));
    try {
      const data = await api.request("/api/v1/subscriptions/kpi");
      state.caches.subscriptions = data.subscriptions || [];
    } catch (error) {
      state.caches.subscriptions = { error: error.message };
    }
  }
  renderSubscriptions();
}

function renderSubscriptions() {
  const holder = $("#subscriptions-list");
  const subs = state.caches.subscriptions;
  if (!Array.isArray(subs)) {
    holder.replaceChildren(emptyPanel("订阅暂不可用", subs?.error || "扩展未启用"));
    return;
  }
  if (!subs.length) {
    holder.replaceChildren(
      emptyPanel("当前身份还没有 KPI 订阅", "订阅由带 DSL 的创建接口生成；读侧可运行、回填与查看快照。")
    );
    return;
  }
  holder.replaceChildren(
    ...subs.map((sub) => {
      const node = el("article", { class: "sub-card", dataset: { subscriptionId: sub.subscription_id } });
      const result = el("div", { class: "sub-result", hidden: true });
      node.append(
        el(
          "div",
          { class: "sub-head" },
          el(
            "div",
            {},
            el("h3", { text: sub.sub_name }),
            el(
              "div",
              { class: "sub-meta" },
              el("span", { text: `部门 ${domainLabel(sub.domain_id)}` }),
              el("span", { text: `计划 ${sub.schedule_cron}` }),
              el("span", { text: `ID ${shortHash(sub.subscription_id)}` })
            )
          ),
          el("span", { class: `chip ${sub.status === "ACTIVE" ? "ok" : "warn"}`, text: sub.status })
        ),
        el(
          "div",
          { class: "sub-actions" },
          el("button", {
            class: "button small",
            type: "button",
            text: `运行 ${state.referenceDate}`,
            onclick: async () => {
              result.hidden = false;
              showSubMessage(result, "运行中…");
              try {
                const receipt = await api.request(`/api/v1/subscriptions/kpi/${encodeURIComponent(sub.subscription_id)}/run`, {
                  method: "POST",
                  body: { biz_date: state.referenceDate },
                });
                showSubRun(result, receipt);
                toast(`${sub.sub_name} 已运行：${receipt.run_status}`, "ok");
              } catch (error) {
                showSubError(result, error);
                toast(`运行失败：${error.message}`, "bad");
              }
            },
          }),
          el("button", {
            class: "button small ghost",
            type: "button",
            text: "查看快照",
            onclick: async () => {
              result.hidden = false;
              showSubMessage(result, "读取快照…");
              try {
                const data = await api.request(
                  `/api/v1/subscriptions/kpi/${encodeURIComponent(sub.subscription_id)}/snapshots?biz_date=${encodeURIComponent(state.referenceDate)}`
                );
                showSubSnapshots(result, data);
              } catch (error) {
                showSubError(result, error);
              }
            },
          }),
          el("button", {
            class: "button small ghost",
            type: "button",
            text: "回填 7 天",
            onclick: async () => {
              result.hidden = false;
              showSubMessage(result, "回填中…");
              try {
                const data = await api.request(`/api/v1/subscriptions/kpi/${encodeURIComponent(sub.subscription_id)}/backfill`, {
                  method: "POST",
                  body: { up_to_biz_date: state.referenceDate, max_days: 7 },
                });
                showSubBackfill(result, data);
                toast(`回填完成：${data.receipts?.length ?? 0} 个快照`, "ok");
              } catch (error) {
                showSubError(result, error);
                toast(`回填失败：${error.message}`, "bad");
              }
            },
          })
        ),
        result
      );
      return node;
    })
  );
}

/* ------------------------------------------------------------------ */
/* Governance                                                         */
/* ------------------------------------------------------------------ */
function showSubMessage(container, text) {
  container.replaceChildren(el("p", { class: "muted tiny", text }));
}

function showSubError(container, error) {
  container.replaceChildren(
    el("pre", { class: "result-block", text: `${error.code || "错误"}\n${error.message}` })
  );
}

function showSubRun(container, receipt) {
  const ok = receipt.run_status === "SUCCESS";
  container.replaceChildren(
    el(
      "div",
      { class: "chips" },
      el("span", { class: `chip ${ok ? "ok" : "warn"}`, text: receipt.run_status }),
      el("span", { class: "chip subtle", text: `业务日 ${receipt.biz_date}` }),
      ...(receipt.snapshot_ids || []).map((id) => el("span", { class: "chip subtle", text: `快照 ${shortHash(id)}` }))
    ),
    el("details", {}, el("summary", { class: "muted tiny", text: "运行回执原文" }), el("pre", { text: pretty(receipt) }))
  );
}

function showSubSnapshots(container, data) {
  const snapshots = data.snapshots || [];
  if (!snapshots.length) {
    showSubMessage(container, "该业务日没有快照。");
    return;
  }
  container.replaceChildren(
    el("p", { class: "muted tiny", text: `${snapshots.length} 条快照 · 读取期已按当前 RLS 范围校验` }),
    renderTable({
      columns: [
        { name: "metric_uri", semantic_uri: "" },
        { name: "metric_value", semantic_uri: "" },
        { name: "biz_date", semantic_uri: "" },
        { name: "run_status", semantic_uri: "" },
        { name: "watermark", semantic_uri: "" },
      ],
      rows: snapshots.map((item) => [item.metric_uri, item.metric_value, item.biz_date, item.run_status, item.watermark]),
    }),
    el("details", {}, el("summary", { class: "muted tiny", text: "快照原文" }), el("pre", { text: pretty(data) }))
  );
}

function showSubBackfill(container, data) {
  const receipts = data.receipts || [];
  const ok = receipts.filter((item) => item.run_status === "SUCCESS").length;
  container.replaceChildren(
    el("p", { class: "muted tiny", text: `回填 ${receipts.length} 天，成功 ${ok} 天，非成功 ${receipts.length - ok} 天` }),
    renderTable({
      columns: [{ name: "biz_date", semantic_uri: "" }, { name: "run_status", semantic_uri: "" }, { name: "snapshot_ids", semantic_uri: "" }],
      rows: receipts.map((item) => [item.biz_date, item.run_status, String((item.snapshot_ids || []).length)]),
    }),
    el("details", {}, el("summary", { class: "muted tiny", text: "回填原文" }), el("pre", { text: pretty(data) }))
  );
}

async function loadRules(force = false) {
  const holder = $("#rules-list");
  const domain = state.bootstrap?.user.primary_domain_id || "sales";
  if (!state.caches.rules || force) {
    holder.replaceChildren(el("div", { class: "rule-card skeleton", text: "加载中" }));
    try {
      const data = await api.request(`/api/v1/corrections/rules?domain_id=${encodeURIComponent(domain)}`);
      state.caches.rules = { domain, rules: data.rules || [] };
    } catch (error) {
      state.caches.rules = { domain, error: error.message };
    }
  }
  renderRules();
}

function renderRules() {
  const holder = $("#rules-list");
  const cache = state.caches.rules;
  if (!cache || cache.error) {
    holder.replaceChildren(emptyPanel("纠偏规则暂不可用", cache?.error || "扩展未启用"));
    return;
  }
  if (!cache.rules.length) {
    holder.replaceChildren(
      emptyPanel(
        `部门 ${domainLabel(cache.domain)} 暂无生效纠偏`,
        "在问数推导链中点击“纠偏”即可创建个人规则；团队 / 全局规则需要审批。"
      )
    );
    return;
  }
  holder.replaceChildren(
    ...cache.rules.map((rule) => {
      const node = el(
        "article",
        { class: "rule-card", dataset: { ruleId: rule.correction_id } },
        el(
          "div",
          { class: "rule-head" },
          el(
            "div",
            {},
            el("strong", { text: rule.correction_id }),
            el(
              "div",
              { class: "sub-meta" },
              el("span", { text: `版本 v${rule.rule_version}` }),
              el("span", { text: `安全自检 ${rule.safety_check_passed ? "通过" : "未通过"}` }),
              rule.linked_trace_id ? el("span", { text: `来源 trace ${shortHash(rule.linked_trace_id)}` }) : null
            )
          ),
          el("span", { class: `chip ${rule.scope === "PERSONAL" ? "subtle" : "violet"}`, text: rule.scope })
        ),
        el(
          "div",
          { class: "chips" },
          el("span", { class: `chip ${rule.status === "ACTIVE" ? "ok" : "warn"}`, text: rule.status }),
          el("span", { class: "chip subtle", text: `安全 ${rule.safety_check_passed ? "PASS" : "FAIL"}` })
        )
      );
      if (rule.scope === "PERSONAL" && rule.status === "ACTIVE") {
        const scope = el(
          "select",
          {},
          el("option", { value: "TEAM", text: "晋升到团队" }),
          el("option", { value: "GLOBAL", text: "晋升到全局" })
        );
        node.append(
          el(
            "div",
            { class: "rule-actions" },
            scope,
            el("button", {
              class: "button small",
              type: "button",
              text: "提名晋升",
              onclick: async () => {
                try {
                  const record = await api.request(
                    `/api/v1/corrections/rules/${encodeURIComponent(rule.correction_id)}/nominate`,
                    { method: "POST", body: { target_scope: scope.value } }
                  );
                  state.approvalDraft = record.approval_id;
                  $("#approval-id").value = record.approval_id;
                  renderApprovalRecord(record);
                  toast(`已创建审批单 ${record.approval_id}`, "ok");
                } catch (error) {
                  toast(`提名失败：${error.message}`, "bad");
                }
              },
            })
          )
        );
      }
      return node;
    })
  );
}

async function runApprovalAction(action) {
  const approvalId = $("#approval-id").value.trim() || state.approvalDraft;
  if (!approvalId) {
    toast("请先提名生成审批单，或填写审批单 ID", "bad");
    return;
  }
  $("#approval-result").textContent = "执行中…";
  try {
    let result;
    if (action === "gates") {
      result = await api.request(`/api/v1/corrections/approvals/${encodeURIComponent(approvalId)}/gates`, {
        method: "POST",
        body: {},
      });
    } else if (action === "signoff") {
      result = await api.request(`/api/v1/corrections/approvals/${encodeURIComponent(approvalId)}/signoff`, {
        method: "POST",
        body: {},
      });
      toast("四眼签发完成，规则已发布", "ok");
      loadRules(true);
    } else {
      result = await api.request(`/api/v1/corrections/approvals/${encodeURIComponent(approvalId)}/rollback`, {
        method: "POST",
        body: { reason: "manual rollback from web console" },
      });
      toast("规则已回滚", "ok");
      loadRules(true);
    }
    renderApprovalOutcome(action, result);
  } catch (error) {
    $("#approval-result").textContent = `${error.code || "错误"}\n${error.message}`;
    toast(`操作失败：${error.message}`, "bad");
  }
}

function renderApprovalRecord(record) {
  $("#approval-result").replaceChildren(
    el(
      "div",
      { class: "chips" },
      el("span", { class: "chip warn", text: record.approval_state || "PENDING" }),
      el("span", { class: "chip subtle", text: `目标 ${record.target_scope}` }),
      el("span", { class: "chip subtle", text: record.approval_id })
    ),
    el("details", {}, el("summary", { class: "muted tiny", text: "提名原文" }), el("pre", { text: pretty(record) }))
  );
}

function renderApprovalOutcome(action, result) {
  const chips = [];
  if (action === "gates") {
    chips.push(
      el("span", { class: `chip ${result.golden_regression_passed ? "ok" : "bad"}`, text: `Golden 回归 ${result.golden_regression_passed ? "通过" : "未通过"}` }),
      el("span", { class: `chip ${result.shadow_diff_passed ? "ok" : "bad"}`, text: `Shadow Diff ${result.shadow_diff_passed ? "通过" : "未通过"}` })
    );
    for (const conflict of result.conflicts || []) chips.push(el("span", { class: "chip warn", text: conflict }));
  } else if (action === "signoff") {
    chips.push(
      el("span", { class: "chip ok", text: `已发布 ${result.rule_id}` }),
      el("span", { class: "chip subtle", text: `v${result.rule_version}` }),
      ...(result.invalidated_metric_uris || []).map((uri) => el("span", { class: "chip warn", text: metricLabel(uri) }))
    );
  } else {
    chips.push(
      el("span", { class: "chip ok", text: `已回滚到 ${result.rolled_back_to_rule_id}` }),
      ...(result.invalidated_metric_uris || []).map((uri) => el("span", { class: "chip warn", text: metricLabel(uri) }))
    );
  }
  $("#approval-result").replaceChildren(
    el("div", { class: "chips" }, ...chips),
    el("details", {}, el("summary", { class: "muted tiny", text: "审批结果原文" }), el("pre", { text: pretty(result) }))
  );
}

/* ------------------------------------------------------------------ */
/* Shared empty panel                                                 */
/* ------------------------------------------------------------------ */
function emptyPanel(title, detail) {
  return el(
    "div",
    { class: "card" },
    el("h4", { text: title }),
    el("p", { class: "muted", text: detail || "" })
  );
}

/* ------------------------------------------------------------------ */
/* Start                                                              */
/* ------------------------------------------------------------------ */
function startTicker() {
  if (ticker) clearInterval(ticker);
  ticker = setInterval(() => {
    for (const thread of state.threads) {
      for (const run of thread.runs) {
        if (!store.isActive(run)) continue;
        const node = runNode(run);
        const elapsed = node ? $("[data-elapsed]", node) : null;
        if (elapsed) elapsed.textContent = formatElapsed(run.startedAt, run.finishedAt);
      }
    }
    const selected = state.selectedRunId ? store.findRun(state, state.selectedRunId) : null;
    if (selected && store.isActive(selected)) {
      const node = $("#insp-elapsed");
      if (node) node.textContent = formatElapsed(selected.startedAt, selected.finishedAt);
    }
  }, 250);
}

bindStaticEvents();
switchView("chat");
renderInspector();
startTicker();
bootstrap();
