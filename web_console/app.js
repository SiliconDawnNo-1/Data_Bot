/* Data_Bot 引导式工作台：零构建 vanilla JS，直接消费 9 类封闭 SSE 帧。 */
(() => {
  "use strict";

  const STEP_ORDER = ["UNDERSTAND", "ONTOLOGY_LOCK", "FILTER_SECURITY", "PLAN_PRUNE", "VERIFY", "RECEIPT"];
  const STEP_LABELS = {
    UNDERSTAND: "理解意图",
    ONTOLOGY_LOCK: "锁定口径",
    FILTER_SECURITY: "注入权限",
    PLAN_PRUNE: "编译剪枝",
    VERIFY: "执行校验",
    RECEIPT: "数字凭证",
  };
  const REFERENCE_DATE = "2026-11-15";
  const charts = [];
  let traceSeq = 0;

  const $ = (selector) => document.querySelector(selector);
  const state = {
    user: "u_sales_east",
    sessionId: `web-${Math.random().toString(36).slice(2, 10)}`,
    lastTraceId: null,
    bootstrapped: false,
  };

  function headers(extra = {}) {
    return {
      Authorization: `Bearer dev:${state.user}`,
      "X-Tenant-Id": "default",
      "X-Request-Id": `web-${Date.now()}-${traceSeq++}`,
      "Idempotency-Key": `web-idem-${Date.now()}-${traceSeq++}`,
      ...extra,
    };
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (value !== undefined && value !== null) node.setAttribute(key, value);
    }
    for (const child of [].concat(children)) {
      if (child == null) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function fmt(value) {
    if (value === null || value === undefined) return "NULL";
    if (typeof value === "number") {
      return Number.isInteger(value) ? value.toLocaleString("zh-CN") : value.toLocaleString("zh-CN", { maximumFractionDigits: 6 });
    }
    return String(value);
  }

  // ------------------------------------------------------------------
  // Bootstrap
  // ------------------------------------------------------------------
  async function bootstrap() {
    $("#conn-status").textContent = "连接中…";
    try {
      const response = await fetch("/api/v1/workbench/bootstrap", { headers: headers() });
      const body = await response.json();
      if (!response.ok) throw new Error(body.message || `HTTP ${response.status}`);
      $("#conn-status").textContent = "在线";
      $("#user-domain").textContent = body.user.primary_domain_id;
      $("#user-scope").textContent = body.user.scope_mode === "ALL"
        ? "ALL"
        : `${body.user.scope_mode}:${(body.user.region_codes || []).join(",")}`;
      $("#user-profile").textContent = body.profile;
      renderChips("#intent-chips", body.enabled_intents);
      renderChips("#extension-chips", body.enabled_extensions);
      $("#suggestions").replaceChildren(
        ...(body.suggested_queries || []).map((query) =>
          el("button", { class: "suggestion", type: "button", onclick: () => send(query) }, query)
        )
      );
      state.bootstrapped = true;
    } catch (error) {
      $("#conn-status").textContent = `离线：${error.message}`;
    }
  }

  function renderChips(selector, values) {
    $(selector).replaceChildren(
      ...(values || []).map((value) => el("span", { class: "chip", text: value }))
    );
  }

  // ------------------------------------------------------------------
  // 运行卡片与 SSE
  // ------------------------------------------------------------------
  function newRun(query) {
    const log = $("#log");
    const placeholder = log.querySelector(".empty");
    if (placeholder) placeholder.remove();
    const run = {
      traceId: null,
      query,
      requestId: `web-${Date.now()}-${traceSeq++}`,
      node: null,
      steps: {},
      receipt: null,
      table: null,
      chart: null,
    };
    const id = `run-${Date.now()}-${traceSeq++}`;
    const head = el("div", { class: "run-head" }, [
      el("div", {}, [
        el("div", { class: "query", text: query }),
        el("div", { class: "meta", id: `${id}-meta`, text: "正在建立 SSE 流…" }),
      ]),
      el("div", { class: "actions" }, [
        el("span", { class: "elapsed", id: `${id}-elapsed`, text: "0.0s" }),
        el("span", { class: "badge", id: `${id}-state`, text: "RUNNING" }),
        el("button", { class: "button ghost", id: `${id}-cancel`, type: "button", text: "取消" }),
      ]),
    ]);
    const steps = el("div", { class: "steps" });
    const body = el("div", { class: "run-body" }, [steps]);
    const node = el("section", { class: "run", id }, [head, body]);
    run.node = node;
    run.body = body;
    run.state = $(`#${id}-state`);
    run.meta = $(`#${id}-meta`);
    run.elapsed = $(`#${id}-elapsed`);
    run.cancelButton = $(`#${id}-cancel`);
    run.cancelButton.hidden = true;
    run.cancelButton.addEventListener("click", () => cancelRun(run));
    run.startedAt = null;
    run.timer = null;
    for (const code of STEP_ORDER) {
      const tile = el("div", { class: "step", id: `${id}-${code}` }, [
        el("span", { class: "dot" }),
        el("div", { class: "code", text: code }),
        el("div", { class: "summary", text: STEP_LABELS[code] }),
      ]);
      steps.append(tile);
      run.steps[code] = tile;
    }
    log.append(node);
    node.scrollIntoView({ behavior: "smooth", block: "start" });
    return { run, id };
  }

  function startRunClock(run) {
    run.startedAt = performance.now();
    if (run.timer) clearInterval(run.timer);
    run.timer = setInterval(() => {
      if (run.startedAt === null) return;
      run.elapsed.textContent = `${((performance.now() - run.startedAt) / 1000).toFixed(1)}s`;
    }, 100);
  }

  function stopRunClock(run) {
    if (run.timer) clearInterval(run.timer);
    run.timer = null;
    if (run.startedAt !== null) {
      run.elapsed.textContent = `${((performance.now() - run.startedAt) / 1000).toFixed(1)}s`;
    }
  }

  async function cancelRun(run) {
    if (!run.traceId || run.cancelButton.disabled) return;
    run.cancelButton.disabled = true;
    run.cancelButton.textContent = "取消中…";
    try {
      const response = await fetch(`/api/v1/executions/${run.traceId}/cancel`, {
        method: "POST",
        headers: headers({ "Content-Type": "application/json" }),
        body: "{}",
      });
      const body = await response.json().catch(() => ({}));
      if (response.ok) {
        run.cancelButton.textContent = "已请求取消";
      } else if (body.error_code === "ERR_TRACE_NOT_RUNNING") {
        run.cancelButton.textContent = "已结束";
      } else {
        run.cancelButton.textContent = body.error_code || "取消失败";
      }
    } catch (error) {
      run.cancelButton.textContent = "取消失败";
    }
  }

  async function send(query, clarificationAnswers) {
    const text = String(query || "").trim();
    if (!text) return;
    const { run, id } = newRun(text);
    startRunClock(run);
    $("#query-input").value = "";
    try {
      const response = await fetch("/api/v1/chat/queries", {
        method: "POST",
        headers: headers({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          query: text,
          session_id: state.sessionId,
          reference_date: REFERENCE_DATE,
          ...(clarificationAnswers ? { clarification_answers: clarificationAnswers } : {}),
        }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(`${body.error_code || "HTTP"} ${body.message || response.status}`);
      }
      run.meta.textContent = "SSE 流已建立";
      await consumeSse(response.body, run);
    } catch (error) {
      stopRunClock(run);
      run.state.textContent = "FAILED";
      run.state.className = "badge PARTIAL_NOT_READY";
      run.body.append(el("div", { class: "card error", text: `请求失败：${error.message}` }));
    }
  }

  async function consumeSse(stream, run) {
    const reader = stream.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        const frame = parseBlock(block);
        if (frame) handleFrame(frame, run);
      }
    }
    stopRunClock(run);
  }

  function parseBlock(block) {
    let event = "message";
    const dataLines = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return null;
    try {
      return { event, data: JSON.parse(dataLines.join("\n")) };
    } catch {
      return null;
    }
  }

  function handleFrame(frame, run) {
    const { event, data } = frame;
    if (event === "trace_step") return renderStep(data, run);
    if (event === "clarification_card") return renderClarification(data, run);
    if (event === "skill_slot_card") return renderSkillCard(data, run);
    if (event === "table_payload") return renderTable(data, run);
    if (event === "chart_spec") return renderChart(data, run);
    if (event === "attribution_card") return renderAttribution(data, run);
    if (event === "data_receipt") return renderReceipt(data, run);
    if (event === "done") {
      stopRunClock(run);
      run.cancelButton.hidden = true;
      run.state.textContent = data.fsm_final_state;
      run.state.className = `badge ${data.fsm_final_state.includes("PARTIAL") ? "PARTIAL_NOT_READY" : data.fsm_final_state.includes("EXPLORATORY") ? "EXPLORATORY" : "CERTIFIED"}`;
      run.meta.textContent = `trace ${data.trace_id}`;
      return;
    }
    if (event === "error") return renderError(data, run);
  }

  function renderStep(data, run) {
    run.traceId = data.trace_id;
    state.lastTraceId = data.trace_id;
    run.cancelButton.hidden = false;
    const tile = run.steps[data.step_code];
    if (!tile) return;
    tile.classList.remove("DONE", "FAILED");
    tile.classList.add(data.status);
    const summary = tile.querySelector(".summary");
    summary.textContent = data.plain_summary || STEP_LABELS[data.step_code];
    if (data.editable_for_correction) {
      let button = tile.querySelector(".fix");
      if (!button) {
        button = el("button", { class: "fix", type: "button", text: "纠偏" });
        button.addEventListener("click", () => openCorrection(data, run));
        tile.append(button);
      }
    }
  }

  // ------------------------------------------------------------------
  // 澄清胶囊
  // ------------------------------------------------------------------
  function renderClarification(data, run) {
    const card = data.card || {};
    const options = el("div", { class: "options" });
    for (const option of card.options || []) {
      options.append(
        el("button", { class: "option", type: "button", onclick: () => chooseOption(card, option, run) }, [
          el("strong", { text: option.label }),
          el("small", { text: option.business_definition || "" }),
        ])
      );
    }
    const container = el("div", { class: "card" }, [
      el("h3", { text: card.prompt_title || "需要澄清" }),
      el("div", { class: "hint", text: `原因：${card.reason_code || ""}` }),
      options,
    ]);
    if (card.allow_custom_input) {
      const input = el("input", { type: "number", step: "0.01", placeholder: "自定义阈值，例如 60" });
      const apply = el("button", { class: "button", type: "button", text: "使用自定义值重新问数" });
      apply.addEventListener("click", () => {
        const value = Number(input.value);
        if (Number.isFinite(value)) send(run.query, { threshold_value: value });
      });
      container.append(el("div", { class: "actions" }, [input, apply]));
    }
    run.body.append(container);
  }

  function chooseOption(card, option, run) {
    if (option.metric_uri) return send(run.query, { metric_uri: option.metric_uri });
    if (option.slot_value !== null && option.slot_value !== undefined) {
      const answers = card.reason_code === "UNDEFINED_THRESHOLD_CONSTANT"
        ? { threshold_value: option.slot_value }
        : { slot_value: option.slot_value };
      return send(run.query, answers);
    }
    return send(run.query, {});
  }

  // ------------------------------------------------------------------
  // 技能卡
  // ------------------------------------------------------------------
  function renderSkillCard(data, run) {
    const container = el("div", { class: "card" }, [
      el("h3", { text: `认证技能：${data.skill_uri}` }),
      el("div", { class: "hint", text: `缺失槽位：${(data.missing_slots || []).join("、") || "无（可使用默认值）"}` }),
    ]);
    const start = el("button", { class: "button", type: "button", text: "发起技能会话" });
    start.addEventListener("click", () => startSkillSession(data.skill_uri, container));
    container.append(el("div", { class: "actions" }, [start]));
    run.body.append(container);
  }

  async function listSkills() {
    const response = await fetch("/api/v1/skills", { headers: headers() });
    const body = await response.json();
    const log = $("#log");
    const placeholder = log.querySelector(".empty");
    if (placeholder) placeholder.remove();
    const list = el("div", { class: "card" }, [
      el("h3", { text: "当前账号可见的认证技能" }),
      el("div", { class: "hint", text: "技能剧本 100% 复用 Core 编译器 / Gate / QCRG；归因只走白名单沙箱。" }),
    ]);
    for (const skill of body.skills || []) {
      const item = el("div", { class: "card" }, [
        el("strong", { text: skill.display_name || skill.skill_uri }),
        el("div", { class: "hint", text: `${skill.skill_uri} · executable=${skill.executable}` }),
      ]);
      const start = el("button", { class: "button", type: "button", text: "发起会话" });
      start.addEventListener("click", () => startSkillSession(skill.skill_uri, item));
      item.append(el("div", { class: "actions" }, [start]));
      list.append(item);
    }
    log.append(list);
    list.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function startSkillSession(skillUri, container) {
    const skillPath = skillUri.replace("skill://", "");
    const result = el("div", { class: "valuation" });
    container.append(result);
    try {
      const response = await fetch(`/api/v1/skills/${skillPath}/sessions`, {
        method: "POST",
        headers: headers({ "Content-Type": "application/json" }),
        body: "{}",
      });
      const session = await response.json();
      if (!response.ok) throw new Error(`${session.error_code || "HTTP"} ${session.message || ""}`);
      const slots = await fetch(`/api/v1/skills/sessions/${session.session_id}/slots`, {
        method: "POST",
        headers: headers({ "Content-Type": "application/json" }),
        body: JSON.stringify({ slots: {}, reference_date: REFERENCE_DATE }),
      });
      const ready = await slots.json();
      if (!slots.ok) throw new Error(`${ready.error_code || "HTTP"} ${ready.message || ""}`);
      result.textContent = `会话 ${session.session_id} → ${ready.status}\n${JSON.stringify(ready.prefilled_slots, null, 2)}`;
      if (ready.status !== "READY") return;
      const execute = el("button", { class: "button primary", type: "button", text: "执行剧本（真实 Doris）" });
      execute.addEventListener("click", async () => {
        execute.disabled = true;
        const executed = await fetch(`/api/v1/skills/sessions/${session.session_id}/execute`, {
          method: "POST",
          headers: headers({ "Content-Type": "application/json" }),
          body: "{}",
        });
        const body = await executed.json();
        if (!executed.ok) {
          result.textContent = `${body.error_code || "HTTP"} ${body.message || ""}`;
          execute.disabled = false;
          return;
        }
        const wrapper = el("div", { class: "card" }, [el("h3", { text: `剧本执行完成（trace ${body.trace_id}）` })]);
        for (const item of body.results) {
          wrapper.append(el("div", { class: "hint", text: `凭证 ${item.receipt.certification_level} · ${item.receipt.status}` }));
          wrapper.append(tableFrom(item.columns, item.rows));
        }
        container.append(wrapper);
        execute.disabled = false;
      });
      container.append(execute);
    } catch (error) {
      result.textContent = `技能会话失败：${error.message}`;
    }
  }

  // ------------------------------------------------------------------
  // 表格 / 图表 / 归因 / 凭证
  // ------------------------------------------------------------------
  function tableFrom(columnNames, rows) {
    const table = el("table");
    const head = el("tr", {}, columnNames.map((name) => el("th", { text: name })));
    table.append(el("thead", {}, [head]));
    const body = el("tbody");
    for (const row of rows || []) {
      body.append(el("tr", {}, row.map((value) => {
        const text = fmt(value);
        return el("td", { class: typeof value === "number" ? "num" : "", text });
      })));
    }
    table.append(body);
    return el("div", { class: "table-wrap" }, [table]);
  }

  function renderTable(data, run) {
    const columns = (data.columns || []).map((column) => column.name);
    run.table = data;
    run.body.append(tableFrom(columns, data.rows));
    if ((data.next_best_actions || []).length) {
      const chips = el("div", { class: "chips" });
      for (const action of data.next_best_actions) {
        const text = action.label || action.query || JSON.stringify(action);
        chips.append(el("button", { class: "suggestion", type: "button", onclick: () => send(action.query || text) }, text));
      }
      run.body.append(el("div", { class: "field" }, [el("label", { text: "推荐下一步" }), chips]));
    }
  }

  function renderChart(data, run) {
    const holder = el("div", { class: "chart" });
    run.body.append(holder);
    try {
      if (!window.echarts || !data.spec) return;
      const chart = window.echarts.init(holder, null, { renderer: "canvas" });
      chart.setOption(data.spec);
      charts.push(chart);
      run.chart = chart;
    } catch (error) {
      holder.textContent = `图表渲染失败：${error.message}`;
    }
  }

  function renderAttribution(data, run) {
    const container = el("div", { class: "card" }, [
      el("h3", { text: `确定性归因（${data.method}）` }),
      el("div", { class: "hint", text: `${data.baseline_period} → ${data.current_period} · Δ ${fmt(data.total_delta)}（${(data.total_delta_pct * 100).toFixed(2)}%）` }),
    ]);
    const list = el("div", { class: "chips" });
    for (const item of data.top_contributors || []) {
      list.append(el("span", { class: "chip", text: item.label || JSON.stringify(item) }));
    }
    container.append(list);
    run.body.append(container);
  }

  function renderReceipt(data, run) {
    run.receipt = data;
    const row = el("div", { class: "receipt" }, [
      el("span", { class: `badge ${data.certification_level}`, text: data.certification_level }),
      el("code", { text: `spec ${String(data.spec_hash || "").slice(0, 10)}…` }),
      el("code", { text: `result ${String(data.result_hash || "").slice(0, 10)}…` }),
      el("code", { text: data.applied_rls_summary || "" }),
    ]);
    for (const code of data.degradations || []) {
      row.append(el("span", { class: "degradation", text: code }));
    }
    run.body.append(el("div", { class: "field" }, [el("label", { text: "可验证数字凭证" }), row]));
  }

  function renderError(data, run) {
    stopRunClock(run);
    run.cancelButton.hidden = true;
    run.state.textContent = "ERROR";
    run.state.className = "badge PARTIAL_NOT_READY";
    const container = el("div", { class: "card error" }, [
      el("h3", { text: data.error_code }),
      el("div", { text: data.message }),
    ]);
    const alternatives = (data.details || {}).recommended_alternatives || [];
    if (alternatives.length) {
      const chips = el("div", { class: "options" });
      for (const alt of alternatives) {
        const text = alt.cn_name || alt.metric_uri || JSON.stringify(alt);
        chips.append(el("button", { class: "option", type: "button", onclick: () => send(text) }, [el("strong", { text })]));
      }
      container.append(el("div", { class: "hint", text: "推荐替代问法" }), chips);
    }
    run.body.append(container);
  }

  // ------------------------------------------------------------------
  // 步级纠偏
  // ------------------------------------------------------------------
  let correctionTarget = null;

  function openCorrection(step, run) {
    correctionTarget = { step, run };
    $("#modal-title").textContent = `步级纠偏 · ${step.step_code}`;
    $("#modal-step").value = step.step_id;
    $("#modal-target").value = (run.query || "").slice(0, 40);
    $("#modal-patch").value = "{}";
    $("#modal-rationale").value = "";
    $("#modal-result").textContent = "";
    $("#modal-backdrop").classList.add("open");
  }

  async function submitCorrection() {
    if (!correctionTarget) return;
    const { step } = correctionTarget;
    let patch;
    try {
      patch = JSON.parse($("#modal-patch").value || "{}");
    } catch (error) {
      $("#modal-result").textContent = `补丁不是合法 JSON：${error.message}`;
      return;
    }
    const response = await fetch(`/api/v1/executions/${step.trace_id}/corrections`, {
      method: "POST",
      headers: headers({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        step_id: step.step_id,
        correction_type: $("#modal-type").value,
        target_phrase: $("#modal-target").value,
        structured_patch_ast: patch,
        rationale: $("#modal-rationale").value,
        auto_rerun: false,
      }),
    });
    const body = await response.json().catch(() => ({}));
    $("#modal-result").textContent = response.ok
      ? JSON.stringify(body, null, 2)
      : `${body.error_code || "HTTP"} ${body.message || response.status}`;
  }

  // ------------------------------------------------------------------
  // 事件绑定
  // ------------------------------------------------------------------
  $("#composer").addEventListener("submit", (event) => {
    event.preventDefault();
    send($("#query-input").value);
  });
  $("#query-input").addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      send($("#query-input").value);
    }
  });
  $("#user-select").addEventListener("change", async (event) => {
    state.user = event.target.value;
    state.sessionId = `web-${Math.random().toString(36).slice(2, 10)}`;
    $("#log").replaceChildren(el("div", { class: "empty", text: "身份已切换，请重新提问。" }));
    await bootstrap();
  });
  $("#clear-button").addEventListener("click", () => {
    for (const chart of charts.splice(0)) chart.dispose();
    $("#log").replaceChildren(el("div", { class: "empty", text: "输入问题开始，或点击左侧推荐问法 / “一键演示”。" }));
  });
  $("#demo-button").addEventListener("click", async () => {
    $("#user-select").value = "u_exec_ceo";
    state.user = "u_exec_ceo";
    await bootstrap();
    await send("2026年11月三部门净收入对比");
  });
  $("#skills-button").addEventListener("click", () => listSkills().catch((error) => alert(error.message)));
  $("#modal-cancel").addEventListener("click", () => $("#modal-backdrop").classList.remove("open"));
  $("#modal-submit").addEventListener("click", () => submitCorrection());
  window.addEventListener("resize", () => {
    for (const chart of charts) chart.resize();
  });

  bootstrap();
})();
