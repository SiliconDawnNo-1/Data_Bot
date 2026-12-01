/* 零依赖 API 客户端：统一身份头、错误归一化与封闭 SSE 解析。 */

let sequence = 0;

function uniqueSuffix() {
  sequence += 1;
  return `${Date.now()}-${sequence}`;
}

export function newSessionId() {
  return `web-${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36).slice(-4)}`;
}

export class ApiError extends Error {
  constructor(message, { code = "ERR_HTTP", status = 0, details = {}, retryable = false } = {}) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.details = details;
    this.retryable = retryable;
  }
}

export function createApi({ getUser }) {
  function headers(extra = {}) {
    return {
      Authorization: `Bearer dev:${getUser()}`,
      "X-Tenant-Id": "default",
      "X-Request-Id": `web-${uniqueSuffix()}`,
      "Idempotency-Key": `web-idem-${uniqueSuffix()}`,
      ...extra,
    };
  }

  async function toError(response) {
    let body = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    const code = body?.error_code || `ERR_HTTP_${response.status}`;
    const message = body?.message || response.statusText || `HTTP ${response.status}`;
    return new ApiError(message, {
      code,
      status: response.status,
      details: body?.details || {},
      retryable: Boolean(body?.retryable),
    });
  }

  async function request(path, { method = "GET", body, headers: extra } = {}) {
    const init = { method, headers: headers(extra) };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw new ApiError(`网络不可达：${error.message}`, { code: "ERR_NETWORK", retryable: true });
    }
    if (!response.ok) throw await toError(response);
    if (response.status === 204) return null;
    return response.json();
  }

  /**
   * POST 并逐帧消费 SSE。返回的 promise 在流结束时 resolve。
   * cancel 由调用方通过独立的 REST 接口触发；这里只负责解析。
   */
  async function stream(path, body, onFrame) {
    const init = {
      method: "POST",
      headers: headers({ "Content-Type": "application/json", Accept: "text/event-stream" }),
      body: JSON.stringify(body),
    };
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw new ApiError(`网络不可达：${error.message}`, { code: "ERR_NETWORK", retryable: true });
    }
    if (!response.ok) throw await toError(response);
    if (!response.body) throw new ApiError("浏览器不支持流式响应", { code: "ERR_STREAM_UNSUPPORTED" });

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let finished = false;
    while (!finished) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        const frame = parseBlock(block);
        if (!frame) continue;
        onFrame(frame);
        if (frame.event === "done" || frame.event === "error") finished = true;
      }
      if (finished) break;
    }
    if (buffer.trim()) {
      const frame = parseBlock(buffer);
      if (frame) onFrame(frame);
    }
  }

  return { headers, request, stream };
}

function parseBlock(block) {
  let event = "message";
  const dataLines = [];
  for (const rawLine of block.split(/\r?\n/)) {
    if (rawLine.startsWith("event:")) event = rawLine.slice(6).trim();
    else if (rawLine.startsWith("data:")) dataLines.push(rawLine.slice(5).trim());
  }
  if (!dataLines.length) return null;
  try {
    return { event, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return null;
  }
}
