const EXAMPLES = [
  {
    label: "Broker API for client strategies",
    text: "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?",
  },
  {
    label: "Unregistered fintech, shared key",
    text: "A fintech app with no SEBI registration wants to place orders for its users through a broker's API using one shared API key. Is this possible, and if not, what is the nearest compliant setup?",
  },
  {
    label: "Orders per second across segments",
    text: "A tech-savvy client's unregistered algo sends 7 orders per second in NSE equity cash and 6 orders per second in NSE equity derivatives at the same time. Has it crossed the order-per-second threshold, so that it must be registered?",
  },
];

const ERROR_TITLES = {
  402: "Over the cost limit",
  422: "The request was not accepted",
  429: "Too many requests",
  500: "Server error",
  502: "The model call failed",
  503: "The server is not ready",
  504: "The model took too long",
};

let lastResult = null;
let timer = null;

function byId(id) {
  return document.getElementById(id);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function money(value) {
  return "$" + Number(value || 0).toFixed(5);
}

function seconds(ms) {
  return (Number(ms || 0) / 1000).toFixed(1) + " s";
}

function addExampleButtons() {
  for (const example of EXAMPLES) {
    const button = element("button", "example", example.label);
    button.type = "button";
    button.addEventListener("click", () => {
      byId("scenario").value = example.text;
      byId("scenario").focus();
    });
    byId("examples").appendChild(button);
  }
}

function requestBody() {
  const body = { scenario: byId("scenario").value.trim() };
  const cap = byId("max-cost").value.trim();
  if (cap) body.max_cost_usd = Number(cap);
  return body;
}

async function sendPlan(body) {
  let response;
  try {
    response = await fetch("/v1/plan", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (err) {
    return { ok: false, status: 0, error: { type: "network", message: "Could not reach the server." } };
  }
  const data = await response.json().catch(() => null);
  if (response.ok && data) return { ok: true, data };
  const fallback = { type: "http_error", message: `The server answered ${response.status} without details.` };
  return {
    ok: false,
    status: response.status,
    error: (data && data.error) || fallback,
    retryAfter: response.headers.get("retry-after"),
  };
}

function keyName(message) {
  const match = /variable (\w+)/.exec(message);
  return match ? match[1] : "the API key variable";
}

function errorTitle(result) {
  if (result.status === 0) return "No connection";
  if (result.error.type === "missing_api_key") return "API key missing";
  return ERROR_TITLES[result.status] || "Something went wrong";
}

function errorHint(result) {
  if (result.status === 0) return "Check that the server is running and try again.";
  if (result.error.type === "missing_api_key") {
    return `Set ${keyName(result.error.message)} in your .env file or environment, then restart the server.`;
  }
  if (result.status === 402) return "Raise the max cost, or leave it empty to use the server limit.";
  if (result.status === 422) return "The scenario needs 10 to 5000 characters, and max cost must be above zero.";
  if (result.status === 429) {
    return result.retryAfter ? `Wait about ${result.retryAfter} seconds and try again.` : "Wait a moment and try again.";
  }
  if (result.status === 502) return "The model or its answer failed. Trying again often works.";
  if (result.status === 504) return "Try again, or shorten the scenario.";
  return "";
}

function showError(result) {
  const box = byId("error");
  box.replaceChildren(element("h2", "", errorTitle(result)), element("p", "", result.error.message));
  const hint = errorHint(result);
  if (hint) box.appendChild(element("p", "hint", hint));
  if (result.error.cost_usd) box.appendChild(element("p", "hint", `Spent before it stopped: ${money(result.error.cost_usd)}`));
  box.hidden = false;
}

function flash(button, text, original) {
  button.textContent = text;
  setTimeout(() => {
    button.textContent = original;
  }, 1500);
}

async function copyText(button, text, original) {
  try {
    await navigator.clipboard.writeText(text);
    flash(button, "Copied", original);
  } catch (err) {
    flash(button, "Copy failed", original);
  }
}

function citationBlock(citation) {
  const figure = element("figure", "citation");
  figure.appendChild(element("blockquote", "", citation.quote));
  const caption = element("figcaption");
  caption.append(element("span", "tag", citation.document), element("span", "tag", `page ${citation.page}`));
  const button = element("button", "copy-quote", "Copy");
  button.type = "button";
  button.setAttribute("aria-label", `Copy quote from ${citation.document}, page ${citation.page}`);
  button.addEventListener("click", () => {
    copyText(button, `"${citation.quote}" (${citation.document}, page ${citation.page})`, "Copy");
  });
  caption.appendChild(button);
  figure.appendChild(caption);
  return figure;
}

function detailLine(label, text, className) {
  const line = element("p", className);
  line.append(element("strong", "", label), " " + text);
  return line;
}

function itemBlock(title, detail, item) {
  const li = element("li", "item");
  li.appendChild(element("p", "item-title", title));
  if (detail) li.appendChild(detail);
  if (item.unsupported) li.appendChild(element("p", "flag", "No verified citation"));
  for (const citation of item.citations || []) li.appendChild(citationBlock(citation));
  return li;
}

function planItem(item) {
  return itemBlock(item.step, item.why && detailLine("Why:", item.why, "item-detail"), item);
}

function notAllowedItem(item) {
  return itemBlock(item.what, item.alternative && detailLine("Instead:", item.alternative, "item-detail instead"), item);
}

function questionItem(item) {
  return itemBlock(item.question, item.why_unclear && detailLine("Why it is unclear:", item.why_unclear, "item-detail"), {});
}

function fillList(id, items, makeItem, emptyText) {
  const list = byId(id);
  list.replaceChildren();
  if (!items.length) list.appendChild(element("li", "empty", emptyText));
  for (const item of items) list.appendChild(makeItem(item));
  byId(`${id}-count`).textContent = String(items.length);
}

function showUsage(usage, counts) {
  const rows = [
    ["Cost", money(usage.cost_usd)],
    ["Time", seconds(usage.latency_ms)],
    ["Tokens in / out", `${usage.input_tokens || 0} / ${usage.output_tokens || 0}`],
    ["Citations", ["verified", "fixed", "repaired", "rejected", "removed"].map((k) => `${counts[k] || 0} ${k}`).join(", ")],
  ];
  const list = byId("usage");
  list.replaceChildren();
  for (const [name, value] of rows) list.append(element("dt", "", name), element("dd", "", value));
}

function showModels(models) {
  const body = byId("models-body");
  body.replaceChildren();
  for (const m of models) {
    const row = element("tr");
    const cells = [m.step, m.model, m.status, `${m.input_tokens} / ${m.output_tokens}`, money(m.cost_usd), seconds(m.latency_ms)];
    for (const value of cells) row.appendChild(element("td", "", String(value)));
    if (m.note) row.title = m.note;
    body.appendChild(row);
  }
  byId("models-count").textContent = String(models.length);
}

function showResult(data) {
  lastResult = data;
  fillList("plan-list", data.plan || [], planItem, "No plan steps.");
  fillList("not-allowed-list", data.not_allowed || [], notAllowedItem, "Nothing flagged as not allowed.");
  fillList("questions-list", data.open_questions || [], questionItem, "No open questions.");
  showUsage(data.usage || {}, data.citation_counts || {});
  showModels((data.usage && data.usage.models) || []);
  byId("output").hidden = false;
}

function incompleteText(data) {
  if (!data.incomplete) return "";
  return `Incomplete answer, some steps did not run: ${(data.incomplete_reasons || []).join("; ")}`;
}

function showStatus(text) {
  byId("status").textContent = text;
}

function setBusy(busy) {
  byId("submit").disabled = busy;
  byId("submit").textContent = busy ? "Planning..." : "Make plan";
  byId("results").setAttribute("aria-busy", String(busy));
  byId("loading").hidden = !busy;
  if (busy) byId("output").hidden = true;
  clearInterval(timer);
  if (!busy) return;
  const start = Date.now();
  showStatus("Working on it. A full plan can take a minute or more.");
  timer = setInterval(() => {
    const spent = Math.round((Date.now() - start) / 1000);
    showStatus(`Working on it. ${spent} s so far.`);
  }, 5000);
}

async function submitPlan(event) {
  event.preventDefault();
  if (byId("submit").disabled) return;
  byId("error").hidden = true;
  byId("empty").hidden = true;
  setBusy(true);
  if (window.matchMedia("(max-width: 860px)").matches) byId("results").scrollIntoView({ block: "start" });
  const result = await sendPlan(requestBody());
  setBusy(false);
  if (result.ok) {
    showStatus(incompleteText(result.data));
    showResult(result.data);
  } else {
    showStatus("");
    byId("output").hidden = true;
    showError(result);
  }
}

function copyJson() {
  copyText(byId("copy"), JSON.stringify(lastResult, null, 2), "Copy as JSON");
}

function onKey(event) {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) byId("plan-form").requestSubmit();
}

function start() {
  addExampleButtons();
  byId("plan-form").addEventListener("submit", submitPlan);
  byId("scenario").addEventListener("keydown", onKey);
  byId("copy").addEventListener("click", copyJson);
}

start();
