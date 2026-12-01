/* 前端领域模型：Thread（一次提问）→ Run（一次执行）→ Step / Result / Receipt。 */

import { newSessionId } from "./api.js";

export const STEP_ORDER = [
  "UNDERSTAND",
  "ONTOLOGY_LOCK",
  "FILTER_SECURITY",
  "PLAN_PRUNE",
  "VERIFY",
  "RECEIPT",
];

let localSequence = 0;

function nextId(prefix) {
  localSequence += 1;
  return `${prefix}-${Date.now().toString(36)}-${localSequence}`;
}

export function createState(user = "u_sales_east") {
  return {
    user,
    sessionId: newSessionId(),
    referenceDate: "2026-11-15",
    bootstrap: null,
    online: false,
    view: "chat",
    threads: [],
    selectedRunId: null,
    feedback: {},
    caches: {
      kpi: null,
      skills: null,
      subscriptions: null,
      memory: null,
      rules: null,
    },
    skillSessions: {},
    approvalDraft: "",
    loadedViews: {},
  };
}

export function resetForUser(state, user) {
  state.user = user;
  state.sessionId = newSessionId();
  state.threads = [];
  state.selectedRunId = null;
  state.feedback = {};
  state.caches = { kpi: null, skills: null, subscriptions: null, memory: null, rules: null };
  state.skillSessions = {};
  state.approvalDraft = "";
  state.loadedViews = {};
}

export function createThread(query) {
  return {
    id: nextId("thread"),
    query,
    createdAt: Date.now(),
    runs: [],
    collapsed: false,
    activeRunId: null,
  };
}

export function createRun(thread, { answers = null, answersLabel = "", referenceDate } = {}) {
  const run = {
    id: nextId("run"),
    threadId: thread.id,
    query: thread.query,
    traceId: null,
    answers,
    answersLabel,
    referenceDate,
    startedAt: performance.now(),
    finishedAt: null,
    done: null,
    error: null,
    clarification: null,
    clarificationResolved: null,
    skillSlot: null,
    table: null,
    chartSpec: null,
    attribution: null,
    receipt: null,
    steps: {},
    status: "RUNNING",
    cancelled: false,
  };
  thread.runs.push(run);
  thread.activeRunId = run.id;
  return run;
}

export function findRun(state, runId) {
  for (const thread of state.threads) {
    const run = thread.runs.find((item) => item.id === runId);
    if (run) return run;
  }
  return null;
}

export function findThreadByRun(state, runId) {
  return state.threads.find((thread) => thread.runs.some((run) => run.id === runId)) || null;
}

export function latestRunOfThread(thread) {
  return thread.runs[thread.runs.length - 1] || null;
}

export function allRuns(state) {
  return state.threads.flatMap((thread) => thread.runs);
}

export function statusFromFsm(state) {
  if (!state) return "RUNNING";
  if (state.startsWith("DELIVERED_CERTIFIED")) return "CERTIFIED";
  if (state.startsWith("DELIVERED_EXPLORATORY")) return "EXPLORATORY";
  if (state.startsWith("DELIVERED_PARTIAL")) return "PARTIAL_NOT_READY";
  if (state === "CLARIFYING") return "CLARIFYING";
  if (state === "TIMEOUT") return "FAILED";
  return state;
}

export function effectiveStatus(run) {
  if (!run) return "RUNNING";
  if (run.error) return "ERROR";
  if (run.clarification && !run.clarificationResolved) return "CLARIFYING";
  if (run.clarificationResolved) return "CLARIFIED";
  if (run.done) return statusFromFsm(run.done.fsm_final_state);
  return "RUNNING";
}

export function certificationOf(run) {
  return run?.receipt?.certification_level || null;
}

export function isActive(run) {
  return effectiveStatus(run) === "RUNNING";
}

/**
 * 把一帧 SSE 落到 Run 上。只改数据，不碰 DOM。
 * 返回一个粗粒度 kind，供渲染层决定更新哪些区域。
 */
export function applyFrame(run, frame) {
  const { event, data } = frame;
  if (!data) return "none";
  switch (event) {
    case "trace_step": {
      run.traceId = data.trace_id || run.traceId;
      const step = run.steps[data.step_code] || {};
      run.steps[data.step_code] = {
        ...step,
        stepId: data.step_id,
        status: data.status,
        summary: data.plain_summary || step.summary || "",
        durationMs: data.duration_ms ?? step.durationMs,
        editable: Boolean(data.editable_for_correction),
        payload: data.technical_payload || step.payload || {},
      };
      return "step";
    }
    case "clarification_card": {
      run.traceId = data.trace_id || run.traceId;
      run.clarification = data.card || null;
      run.clarificationResolved = null;
      return "clarification";
    }
    case "skill_slot_card": {
      run.traceId = data.trace_id || run.traceId;
      run.skillSlot = {
        skillUri: data.skill_uri,
        missingSlots: data.missing_slots || [],
        suggestedDefaults: data.suggested_defaults || {},
      };
      return "skill";
    }
    case "table_payload": {
      run.traceId = data.trace_id || run.traceId;
      run.table = data;
      return "table";
    }
    case "chart_spec": {
      run.traceId = data.trace_id || run.traceId;
      run.chartSpec = data;
      return "chart";
    }
    case "attribution_card": {
      run.traceId = data.trace_id || run.traceId;
      run.attribution = data;
      return "attribution";
    }
    case "data_receipt": {
      run.traceId = data.trace_id || run.traceId;
      run.receipt = data;
      return "receipt";
    }
    case "done": {
      run.traceId = data.trace_id || run.traceId;
      run.done = data;
      run.finishedAt = performance.now();
      return "done";
    }
    case "error": {
      run.traceId = data.trace_id || run.traceId;
      run.error = data;
      run.finishedAt = performance.now();
      return "error";
    }
    default:
      return "none";
  }
}

export function elapsedOf(run) {
  if (!run) return 0;
  const end = run.finishedAt || performance.now();
  return Math.max(0, end - run.startedAt);
}

export function metricUriOfRun(run) {
  const uris = [];
  for (const step of Object.values(run?.steps || {})) {
    for (const uri of step.payload?.metric_uris || []) uris.push(uri);
  }
  if (run?.table?.columns) {
    for (const column of run.table.columns) {
      if (column.semantic_uri?.startsWith("metric://")) uris.push(column.semantic_uri);
    }
  }
  return [...new Set(uris)];
}
