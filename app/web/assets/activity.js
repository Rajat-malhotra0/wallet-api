const history = document.querySelector("#activity-list");
const emptyHistory = document.querySelector("#activity-empty");

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function payloadBlock(title, data, fallback) {
  const section = element("section", "call-payload");
  const code = element("code", "", data === undefined || data === null
    ? fallback
    : JSON.stringify(data, null, 2));
  const pre = element("pre");
  pre.append(code);
  section.append(element("h3", "", title), pre);
  return section;
}

function serverTimeline(response) {
  const raw = response?.headers.get("X-Wallet-Trace");
  if (!raw) return null;
  let steps;
  try {
    steps = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!Array.isArray(steps)) return null;
  steps = steps.filter((step) => step && typeof step.event === "string" && Number.isFinite(step.elapsed_ms));
  if (!steps.length) return null;

  const section = element("section", "call-timeline");
  const list = element("ol", "trace-steps");
  for (const step of steps) {
    const row = element("li");
    row.append(
      element("span", "", step.event),
      element("span", "trace-time", `+${step.elapsed_ms.toFixed(2)} ms`),
    );
    list.append(row);
  }
  section.append(
    element("h3", "", "Server timeline"),
    element("p", "", "Elapsed time since the API received the request."),
    list,
  );
  return section;
}

export function startActivity({ method, path, body, key }) {
  const startedAt = performance.now();
  const entry = element("li", "activity-entry");
  const disclosure = element("details", "api-call");
  const summary = element("summary", "call-summary");
  const status = element("span", "activity-meta", "Pending");
  const label = path.replace(/^\/accounts\/[a-f\d-]{36}\//i, "/accounts/{id}/");
  summary.append(
    element("span", "call-method", method),
    element("code", "call-path", label),
    status,
  );
  const inspector = element("div", "call-inspector");
  inspector.append(element("p", "", "Waiting for the response…"));
  disclosure.append(summary, inspector);
  entry.append(disclosure);
  history.prepend(entry);
  if (history.children.length > 10) history.lastElementChild.remove();
  emptyHistory.hidden = true;

  return ({ response, data, message }) => {
    const elapsed = Math.round(performance.now() - startedAt);
    const requestId = response?.headers.get("X-Request-ID");
    status.textContent = response ? `HTTP ${response.status}` : "Connection error";
    entry.dataset.tone = response?.ok ? "success" : "error";
    const pathLine = element("p", "call-full-path");
    pathLine.append(element("code", "", `${method} ${path}`));
    const meta = element("dl", "call-metadata");
    for (const [name, value] of [
      ["Round trip", `${elapsed} ms`],
      ["Request ID", requestId],
      ["Idempotency-Key", key],
    ]) {
      if (value) meta.append(element("dt", "", name), element("dd", "", value));
    }
    const payloads = element("div", "call-payloads");
    payloads.append(
      payloadBlock("Request body", body, "No request body"),
      payloadBlock("Response body", data, message ?? "No response body"),
    );
    inspector.replaceChildren(pathLine, meta);
    const timeline = serverTimeline(response);
    if (timeline) inspector.append(timeline);
    inspector.append(payloads);
  };
}
