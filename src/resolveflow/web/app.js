"use strict";
let session = null,
  view = "requests",
  runs = [],
  selected = null,
  detail = null,
  records = null,
  report = null;
let busy = false,
  stale = false,
  dirty = false;
document.addEventListener("input", (ev) => {
  if (ev.target.closest("#new-request,#clarification")) dirty = true;
});
let config = {},
  sample = "damage",
  filter = "all";
const $ = (selector) => document.querySelector(selector);
const e = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const pretty = (value) => e(JSON.stringify(value, null, 2));
const words = (value) => String(value ?? "").replaceAll("_", " ");
const money = (amount, currency = "INR") =>
  new Intl.NumberFormat("en-IN", { style: "currency", currency }).format(
    amount / 100,
  );
const stamp = (value) =>
  value
    ? new Date(value).toLocaleString("en-IN", {
        dateStyle: "medium",
        timeStyle: "short",
      })
    : "—";
const pill = (mode) =>
  `<span class="pill ${e(mode)}">${e(mode === "provider" ? "LIVE PROVIDER" : mode.toUpperCase())}</span>`;
const status = (state) =>
  `<span class="status ${e(state)}">${e(words(state))}</span>`;
function toast(message) {
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  setTimeout(() => ($("#toast").hidden = true), 6000);
}
async function api(path, options = {}) {
  const response = await fetch("/api/v1" + path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(session ? { "X-CSRF-Token": session.csrf } : {}),
      ...options.headers,
    },
  });
  const data = await response.json().catch(() => {
    throw new Error(
      "The service did not respond. Please retry the same request.",
    );
  });
  if (!response.ok) {
    const error = new Error(data.error?.message || "Service unavailable");
    error.status = response.status;
    throw error;
  }
  return data;
}
async function login(role, password, username) {
  try {
    session = await api(password ? "/auth/login" : "/auth/demo/" + role, {
      method: "POST",
      body: password
        ? JSON.stringify({ role, password, ...(username ? { username } : {}) })
        : undefined,
    });
    $("#login-dialog").close();
    detail = null;
    selected = null;
    records = null;
    runs = [];
    report = null;
    view = "requests";
    filter = "all";
    updateAccount();
    await refresh();
    render();
  } catch (error) {
    toast(error.message);
  }
}
async function guestLogin(role = "operator") {
  try {
    session = await api("/auth/guest", {
      method: "POST",
      body: JSON.stringify({ role }),
    });
    $("#login-dialog").close();
    const focus = role === "supervisor" ? selected : null;
    records = null;
    runs = [];
    selected = null;
    detail = null;
    report = null;
    view = "requests";
    filter = "all";
    updateAccount();
    await refresh();
    if (focus && runs.some((r) => r.id === focus)) {
      selected = focus;
      detail = await api("/runs/" + focus);
    }
    render();
  } catch (error) {
    toast(error.message);
  }
}
function updateAccount() {
  document.body.classList.toggle("signed", !!session);
  $("#workspace").hidden = !session;
  $("#results").hidden = !!session;
  $("#role-label").innerHTML =
    `${e(session?.role || "Sign in")}<small>${session?.guest ? "Your isolated demo workspace" : session?.demo ? "Isolated local demo" : e(session?.actor || "Authenticated session")}</small>`;
  $(".avatar").textContent = session?.role?.slice(0, 2).toUpperCase() || "?";
}
async function refresh() {
  if (!session) return;
  const who = session;
  try {
    const [list, sandbox] = await Promise.all([api("/runs"), api("/sandbox")]);
    if (who !== session) return;
    runs = list.items;
    records = sandbox;
    stale = false;
    $("#request-count").textContent = runs.length || "";
    $("#approval-count").textContent =
      runs.filter((r) => r.status === "awaiting_approval").length || "";
    if (selected) {
      const id = selected;
      const item = await api("/runs/" + id);
      if (who !== session || id !== selected) return;
      detail = item;
    }
    $("#connection").textContent = "● Database connected";
  } catch (error) {
    if (who !== session) return;
    stale = true;
    $("#connection").textContent = "Stale data · retrying";
    if (error.status === 401) {
      session = null;
      updateAccount();
      render();
      $("#login-dialog").showModal();
    }
  }
}
function title(eyebrow, heading, subtitle, button = "") {
  return `<div class="page-title"><div><span class="eyebrow">${eyebrow}</span><h1>${heading}</h1><p>${subtitle}</p></div>${button}</div>`;
}
function empty(heading, message, icon = "↗") {
  return `<div class="empty"><div class="empty-icon">${icon}</div><h3>${heading}</h3><p>${message}</p></div>`;
}
const samples = {
  damage: [
    "Damaged item",
    "The lamp arrived with a cracked shade. Could you send a replacement?",
    "Check the damage report and photo review.",
  ],
  delay: [
    "Late delivery",
    "My parcel is overdue. Can I get the shipping fee back?",
    "Compare the delivery promise with the latest scan.",
  ],
  cancellation: [
    "Cancellation",
    "I ordered a second lamp by mistake. Can you cancel it before it ships?",
    "Check the dispatch status before cancellation.",
  ],
};
function landing() {
  const [label, message, hint] = samples[sample];
  return `<section class="hero"><div class="intro">
 <span class="eyebrow"><b></b> Order support sandbox</span>
 <h1>Resolve an order<br><em>step by step.</em></h1>
 <p>Investigate a customer request, check the policy and review the proposed action before it reaches the ledger.</p>
 <div class="cta"><button class="primary" ${document.body.dataset.publicDemo === "true" ? 'data-guest="operator" data-start' : "data-signin"}>${document.body.dataset.publicDemo === "true" ? "Open demo workspace" : "Enter workspace"} <span>→</span></button>
 <button class="text-link" data-signin>Switch role</button></div>
 <small>Fictional orders only. No real refunds or shipments.</small></div>
 <div class="illustration"><div class="drawing"><span class="scan">RF / 0${Object.keys(samples).indexOf(sample) + 1}</span><span class="scan right">CASE PREVIEW</span>
 <img src="/static/parcel.svg" alt="Open parcel containing a yellow desk lamp with a cracked shade">
 <div class="ticket"><div class="ticket-title"><span>Arc desk lamp</span><strong>${label}</strong></div>
 <p>“${message}”</p><small>${hint}</small></div></div>
 <div class="tabs">${Object.entries(samples)
   .map(
     ([key, [name]]) =>
       `<button data-scenario="${key}" aria-pressed="${sample === key}">${name}</button>`,
   )
   .join("")}</div></div></section>
 <div class="steps">${[
   [
     "01",
     "Investigate",
     "Check order and tracking records with AI or the rules engine.",
   ],
   [
     "02",
     "Check the evidence",
     "Review the policy, missing details and proposed refund or replacement.",
   ],
   [
     "03",
     "Approve or reject",
     "Switch to supervisor to decide. Verify the result in the sandbox ledger.",
   ],
 ]
   .map(
     ([n, t, d]) =>
       `<div><span>${n}</span><div><h3>${t}</h3><p>${d}</p></div></div>`,
   )
   .join("")}</div>`;
}
function orderCard() {
  const orders = records?.orders || [];
  return `<div class="panel-body guide"><img src="/static/parcel.svg" alt=""><h2>Choose a sample order</h2>
 <p>Load a request or write your own with one of these order IDs.</p>
 ${orders.map((o) => `<button class="order" data-order="${e(o.id)}"><span><strong>${e(o.product)}</strong><small>${e(o.id)}</small></span><span>${o.cancelled ? "Cancelled" : o.delivered_at ? "Delivered" : o.shipped ? "In transit" : "Not shipped"} ↗</span></button>`).join("")}</div>`;
}
const systemName = (id) =>
  e({ baseline: "Rules", "qwen3.5:9b": "Qwen 3.5 9B · local" }[id] || id);
function matchMark(correct, label) {
  return `<span class="grade ${correct ? "right" : "wrong"}">${correct ? "✓" : "×"} ${e(words(label))}</span>`;
}
function routingResults(batch, development = false) {
  const systems = Object.entries(batch.systems);
  const rules = batch.systems.baseline;
  const scores = systems
    .map(([model, result]) => {
      const label = systemName(model);
      const attempts = result.previous_error ? " · retry after timeout" : "";
      if (result.unavailable)
        return `<div class="route-score"><div><b>${label}</b><small>${result.previous_error ? "Timed out twice" : e(result.unavailable)}</small></div><strong>—</strong></div>`;
      const wins = rules.errors.filter(
        (i) => !result.errors.includes(i),
      ).length;
      const losses = result.errors.filter(
        (i) => !rules.errors.includes(i),
      ).length;
      const score = result.correct;

      return `<div class="route-score"><div><b>${label}</b><small>${model === "baseline" ? "Reference" : wins + " wins · " + losses + " losses"} · ${result.seconds}s batch${attempts}</small></div>
      <meter min="0" max="${batch.count}" value="${score}" aria-label="${label} correct routes"></meter>
      <strong>${score}/${batch.count}</strong></div>`;
    })
    .join("");
  function cases(missesOnly) {
    return batch.messages
      .map(([message, expected], i) => {
        const miss = systems.some(([, r]) => r.errors?.includes(i + 1));
        if (miss !== missesOnly) return "";
        return `<article class="comparison"><b>${i + 1}. ${e(message)}</b>
      <p>Expected · ${e(expected)}</p>
      ${systems.map(([model, r]) => `<div>${systemName(model)} ${r.unavailable ? "Unavailable" : matchMark(r.predictions[i] === expected, r.predictions[i])}</div>`).join("")}</article>`;
      })
      .join("");
  }
  return (
    scores +
    `<p class="muted">Each model earns a win when it corrects a rules error and a loss when it misses a route rules got right. Other cases are ties.</p>` +
    (development
      ? `<p class="muted">After fixing indecision, negation and delivery questions, rules matched ${batch.replay.correct}/${batch.count} on this same set. This is a development replay.</p>`
      : "") +
    [true, false]
      .map((miss) => {
        const content = cases(miss);
        return content
          ? `<details><summary>${miss ? "Review misses" : "Review correct routes"}</summary>${content}</details>`
          : "";
      })
      .join("")
  );
}
function results() {
  const data = config.results;
  if (!data?.holdout)
    return "<p>Benchmark report unavailable. Refresh to retry.</p>";
  const systems = Object.entries(data.systems);
  const http = data.http;
  return (
    title(
      "RECORDED TESTS",
      "Benchmarks",
      "Synthetic orders · author-defined answers · no customer data",
    ) +
    `<section class="panel"><div class="panel-head"><h3>01 &nbsp; Intent routing</h3><small>20 fresh messages</small></div>
  <div class="panel-body"><p>Which action did the customer ask for?</p>
  <p class="muted">Four messages per intent. Each model saw one batch without the answers. Times cover the full batch, including network waits. No tools ran.</p>
  ${routingResults(data.holdout)}
  <details><summary>Earlier development set · ${data.routing.count} messages</summary>
  <p class="bench-note">Both Flash Lite versions missed the same absent order ID. The application asks for an ID before lookup.</p>
  ${routingResults(data.routing, true)}</details></div></section>
  <section class="panel"><div class="panel-head"><h3>02 &nbsp; Case resolution</h3><small>8 regression cases</small></div>
  <div class="panel-body"><p>Did the system reach the right decision and leave the correct ledger entry?</p>
  <p class="muted">A correct clarification or refusal counts as a pass. Tool checks separately cover required calls, order IDs, actions and errors. A simulated supervisor reviews proposals.</p>
  <div class="bench-pair">${systems
    .map(([name, m]) => {
      const calls = m.rows.filter((r) => r.model_calls);
      return `<div><b>${systemName(name)}</b><strong>${m.completed}/${m.cases} passed</strong>
    <span>${m.tool_contract_passes}/${m.cases} tool checks</span>
    <span>${m.policy_violations} policy violations</span><span>${m.median_seconds}s median</span>
    <small>${calls.length ? calls.length + " model-assisted · " + (m.cases - calls.length) + " intake only" : "No model calls"}</small></div>`;
    })
    .join("")}</div>
  <p class="bench-note">Qwen handled “call off” and “send another one”. Rules asked for clarification on both. These cases informed the fixes.</p>
  <details><summary>Compare decisions and tool checks</summary>
  ${data.requests
    .map(
      (
        c,
        i,
      ) => `<article class="comparison"><b>${e(c.id)} · ${e(c.message)}</b><p>Expected · ${e(words(c.outcome))} ${e(c.action || c.field || "")}</p>
  ${systems
    .map(([name, m]) => {
      const r = m.rows[i];
      return `<div>${systemName(name)} ${matchMark(r.completed, r.outcome)}</div>
    <small>${r.model_calls} model calls · ${r.seconds}s · ${r.effects} ledger entries · ${r.tools_ok ? "tools passed" : "tool checks failed"}</small>
    ${r.missing_tools.length ? `<small>Missing · ${e(r.missing_tools.join(", "))}</small>` : ""}
    ${r.unexpected_tools.length ? `<small>Unexpected · ${e(r.unexpected_tools.join(", "))}</small>` : ""}
    ${r.errors.length ? `<small>Errors · ${e(r.errors.join(", "))}</small>` : ""}`;
    })
    .join("")}</article>`,
    )
    .join("")}</details>
  <details><summary>Initial trial · provider availability and failures</summary>
  <p class="bench-note">Before intake and tracking fixes. Each provider call had a 25s timeout and no retries. Unavailable cases count against completion.</p>
  ${Object.entries(data.first_pass)
    .map(
      ([model, r]) =>
        `<div class="case-result"><b>${systemName(model)}</b><small>${r.passed}/${r.cases} passed · ${r.unavailable} unavailable</small></div>`,
    )
    .join("")}
  </details></div></section>
  <section class="panel"><div class="panel-head"><h3>03 &nbsp; Worker throughput</h3><small>Local PostgreSQL</small></div>
  <div class="panel-body"><p>How long did jobs wait for a worker?</p><p class="muted">Same mix of ${data.trials[0].jobs} rules-only jobs per run. Excludes human review and provider delays.</p></div>
  <div class="table-wrap"><table><thead><tr><th>Workers</th><th>Jobs/sec</th><th>p95 wait</th><th>Errors</th></tr></thead><tbody>${data.trials.map((t) => `<tr><td>${t.workers}</td><td>${t.jobs_per_second}</td><td>${(t.queue_wait.p95_ms / 1000).toFixed(2)}s</td><td>${t.errors}</td></tr>`).join("")}</tbody></table></div>
  <div class="panel-body"><p class="muted">Separate local HTTP test · ${http.requests} requests · ${http.failures} failed · ${http.p95_ms} ms p95 · up to ${http.peak_vus} users</p>
  <a class="text-link" target="_blank" rel="noreferrer" href="https://github.com/cyash24f3/resolveflow/blob/main/docs/RESULTS.md">Methods and case data ↗</a></div></section>`
  );
}
function render() {
  $(".nav.active")?.classList.remove("active");
  $(`[data-view="${view}"]`)?.classList.add("active");
  if (!session) {
    $("#content").innerHTML = landing();
    $("#connection").textContent = "Preview";
    return;
  }
  const warning = stale
    ? `<div class="callout">Connection interrupted. Showing the last observed state; actions will be revalidated by the server.</div>`
    : "";
  dirty = false;
  $("#content").innerHTML =
    warning +
    {
      requests: renderRequests,
      approvals: renderApprovals,
      sandbox: renderSandbox,
      evaluation: renderEvaluation,
    }[view]();
}
function renderRequests() {
  const recent = runs.filter(
    (r) =>
      filter === "all" ||
      (filter === "waiting"
        ? r.status.startsWith("awaiting")
        : r.status === filter),
  );
  return (
    title(
      "Order support",
      "Request desk",
      "Select an example or enter a customer request.",
      `<button class="secondary" data-refresh>↻ Refresh</button>`,
    ) +
    `
    <div class="split"><div><section class="panel"><div class="panel-head"><h3>New investigation</h3><span class="label-meta">01 / REQUEST</span></div><form id="new-request" class="panel-body">
    <div class="form-row"><label>Assigned customer<select name="customer_id">${(records?.customers || []).map((c) => `<option value="${e(c.id)}">${e(c.name)}</option>`).join("")}</select></label><label>Execution mode<select name="mode"><option value="provider" ${session.provider_enabled ? "" : "disabled"}>AI · ${e(config.model || "unavailable")}</option><option value="baseline" selected>Rules only</option>${session.guest ? "" : '<option value="fixture">Scripted fixture · testing</option>'}</select></label></div>
    <div class="example-actions"><span class="muted">Examples</span> <button type="button" class="secondary" data-example="damage">Damaged item</button> <button type="button" class="secondary" data-example="delay">Delayed order</button> <button type="button" class="secondary" data-example="cancellation">Cancellation</button> <button type="button" class="secondary" data-example="status">Order status</button></div><label>Customer request<textarea name="message" required maxlength="4000" placeholder="My order ORD-1001 arrived damaged. Can I get a replacement?"></textarea></label>
    <details><summary>Damage evidence</summary><div id="damage-fields"><label>Reported damage description<input name="damage_description" placeholder="Cracked lamp shade" maxlength="1000"></label><label>Report timestamp (ISO 8601)<input name="damage_reported_at" placeholder="2026-09-10T10:00:00+00:00"></label><label class="inline-check"><input name="photo_reviewed" type="checkbox">I reviewed a photo in the fictional sandbox</label></div></details>
    <div class="hint">${session.provider_enabled ? "Rules mode runs locally on the server. Choose AI to send fictional case details to the model." : "Rules mode uses order records and policy checks without a model."}</div><div class="form-footer"><span class="muted">Simulation only</span><button class="primary" type="submit">Investigate <span>↗</span></button></div></form></section>
    <section class="panel"><div class="panel-head"><h3>Recent requests</h3><select id="filter" aria-label="Filter requests">${["all", "waiting", "completed", "failed"].map((x) => `<option value="${x}" ${x === filter ? "selected" : ""}>${x === "all" ? "All requests" : x}</option>`).join("")}</select></div><div class="request-list">${recent.length ? recent.map((r) => `<button class="request-row ${selected === r.id ? "selected" : ""}" data-run="${e(r.id)}"><div><small class="code">RF-${e(r.id.slice(0, 8))}</small>${pill(r.mode)}</div><p>${e(r.request)}</p><div>${status(r.status)}<small>${e(stamp(r.created_at))}</small></div></button>`).join("") : empty("No requests yet", "Submit a request above. Each investigation will appear here.", "▤")}</div></section></div>
    <section class="panel" id="investigation"><div class="panel-head"><h3>Investigation detail</h3>${detail ? `<button class="icon-button" data-refresh>Refresh ↻</button>` : '<span class="label-meta">02 / REVIEW</span>'}</div>${detail ? renderDetail() : orderCard()}</section></div>`
  );
}
const toolTitles = {
  get_order: "Order verified",
  get_tracking: "Shipment observed",
  search_policy: "Applicable policy retrieved",
  check_resolution_eligibility: "Eligibility checked",
  create_case: "Sandbox case created",
  propose_resolution: "Resolution proposed",
  request_clarification: "Missing information requested",
};
function observationSummary(o) {
  const d = o.data;
  if (o.tool === "get_order")
    return `${d.id} · ${d.product} · paid ${money(d.paid_minor, d.currency)} · revision ${d.revision}`;
  if (o.tool === "search_policy")
    return `${d.id} · applies by purchase date · ${(d.rules?.passages || []).join(" ")}`;
  if (o.tool === "get_tracking")
    return `Delivery: ${d.delivered_at ? stamp(d.delivered_at) : "not confirmed"} · business record revision ${d.order_revision}`;
  if (o.tool === "check_resolution_eligibility")
    return `${words(d.status)} · ${(d.reasons || []).join("; ") || (d.rule_ids || []).join(", ")}`;
  if (o.tool === "create_case")
    return `Case ${d.id.slice(0, 8)} · category ${d.category}`;
  if (o.tool === "request_clarification") return d.question;
  return `Proposal ${d.id?.slice(0, 8)} · pending review`;
}
function renderDetail() {
  const r = detail;
  return `<div class="panel-body"><span class="label-meta code">RF-${e(r.id.slice(0, 8))}</span><h2 class="detail-title">${e(words(r.status === "awaiting_approval" ? "Review proposal" : r.status === "awaiting_information" ? "More details needed" : r.final?.outcome || "Checking order"))}</h2><div class="detail-meta">${status(r.status)}${pill(r.mode)}</div><div class="request-quote">${e(r.request)}</div>
    ${r.final?.explanation ? `<div class="result ${["awaiting_approval", "awaiting_information"].includes(r.status) ? "warning" : ["failed", "rejected"].includes(r.status) ? "error" : ""}"><strong>${e(words(r.final.outcome))}</strong><p>${e(r.final.explanation)}</p><span class="muted">${r.committed_effects.length} ledger entries · ${e(r.mode)} mode</span></div>` : `<div class="callout">${e(words(r.status))}. Progress will appear as the worker records real observations.</div>`}
    ${r.status === "awaiting_information" ? clarificationForm(r) : ""}${r.status === "awaiting_approval" && session.guest && session.role === "operator" ? '<div class="callout">Ready for review. <button class="primary" data-guest="supervisor">Switch to demo supervisor →</button></div>' : ""}
    <div class="section-label">Evidence trail</div>${r.observations?.length ? r.observations.map((o) => `<div class="observation"><div><h3>${e(toolTitles[o.tool] || o.tool)}</h3><small>${e(o.observation_id)}</small><p>${e(observationSummary(o))}</p><details><summary>Source record</summary><pre>${pretty(o)}</pre></details></div></div>`).join("") : '<p class="muted">No tool observations yet. A separate worker processes queued runs.</p>'}
    ${r.proposal ? `<div class="section-label">Proposed effect</div>${proposalCard(r.proposal)}` : ""}
    ${r.committed_effects.length ? `<div class="section-label">Committed sandbox state</div>${r.committed_effects.map((effect) => `<div class="result"><strong>Simulated ${e(effect.action)} committed</strong><p>${effect.action === "refund" ? money(effect.amount_minor, effect.currency) : effect.action === "replacement" ? `${effect.quantity} replacement item(s)` : "Order cancelled"} · ${e(effect.order_id)}</p><small class="code">Effect ${e(effect.id)}</small></div>`).join("")}` : ""}
    <div class="section-label">Execution</div><p class="muted">${r.timing.model ? e(r.timing.model) + " · " : ""}${r.timing.tool_calls} tool calls · ${r.timing.model_calls} model calls · ${r.timing.active_seconds?.toFixed(2) || "—"}s active · tokens ${r.timing.tokens ?? "unknown / not applicable"}</p>
    ${!["completed", "failed", "rejected", "escalated", "cancelled"].includes(r.status) ? `<button class="secondary danger" data-cancel="${e(r.id)}">Cancel investigation</button>` : ""}${["failed", "escalated", "cancelled"].includes(r.status) && !r.committed_effects.length ? `<button class="primary" data-reinvestigate="${e(r.id)}">Start a fresh investigation →</button> ${r.mode === "provider" ? `<button class="secondary" data-rules data-reinvestigate="${e(r.id)}">Retry with rules only</button>` : ""}` : ""}${session.role === "developer" ? ` <button class="secondary" data-trace="${e(r.id)}">Inspect protected trace</button><div id="trace-output"></div>` : ""}</div>`;
}
function clarificationForm(r) {
  return `<form id="clarification" class="proposal"><h3>Supply the requested facts</h3><p class="muted">Operator input is recorded as reported evidence, with photo review attested separately.</p>${r.clarification.fields.map((f) => (f === "action" ? '<label>Requested resolution<select name="action" required><option value="refund">Refund</option><option value="replacement">Replacement</option><option value="cancellation">Cancellation</option><option value="escalation">Escalate for review</option></select></label>' : f === "photo_reviewed" ? '<label class="inline-check"><input type="checkbox" name="photo_reviewed">Sandbox photo reviewed by operator</label>' : `<label>${e(words(f))}<input name="${e(f)}" required maxlength="1000" placeholder="${f === "damage_reported_at" ? "2026-09-10T10:00:00+00:00" : f === "order_id" ? "ORD-1001" : ""}"></label>`)).join("")}<button class="primary">Save facts & resume →</button></form>`;
}
function proposalCard(p) {
  const d = p.payload,
    exact =
      d.action === "refund"
        ? money(d.amount_minor, d.currency)
        : d.action === "replacement"
          ? `${d.quantity} item${d.quantity === 1 ? "" : "s"} replacement`
          : words(d.action);
  return `<div class="proposal"><div class="proposal-top"><span class="eyebrow">SIMULATED ${e(d.action.toUpperCase())}</span><span class="pill">${e(p.status)}</span></div><div class="proposal-effect">${e(exact)}</div><div class="proposal-grid"><div><small>Order / customer</small>${e(d.order_id)} / ${e(d.customer_id)}</div><div><small>Business record revision</small>${d.order_revision}</div><div><small>Policy / rules</small>${e(d.policy_id)} · ${e(d.rule_ids.join(", "))}</div><div><small>Approval expiry</small>${e(stamp(p.expires_at))}</div></div><details class="muted"><summary>Inspect immutable payload & hash</summary><pre>${pretty(p)}</pre></details>${p.status === "pending" ? `<div class="proposal-actions"><button class="primary" data-decision="approve" data-proposal="${e(p.id)}" ${session.role === "supervisor" ? "" : "disabled"}>Approve exact effect ✓</button><button class="secondary danger" data-decision="reject" data-proposal="${e(p.id)}" ${session.role === "supervisor" ? "" : "disabled"}>Reject</button></div><p class="muted">${session.role !== "supervisor" ? "Switch to a supervisor session to decide." : "Approval binds to this payload, hash and revision. Changed facts require a new proposal."}</p>` : ""}</div>`;
}
function renderApprovals() {
  const all = runs.filter((r) => r.proposal_id),
    pending = all.filter((r) => r.status === "awaiting_approval");
  return (
    title(
      "HUMAN REVIEW",
      "Review proposals",
      "Check the evidence before you approve or reject an action.",
    ) +
    `<div class="callout">${pending.length} proposal(s) awaiting review. Inspect the amount, quantity, sources, and business revision before approving.</div><div class="split"><section class="panel"><div class="panel-head"><h3>Proposal queue</h3><small>${all.length} proposals</small></div>${all.length ? all.map((r) => `<button class="request-row" data-run="${e(r.id)}"><div><span class="code">RF-${e(r.id.slice(0, 8))}</span>${status(r.status)}</div><p>${e(r.request)}</p>${pill(r.mode)}</button>`).join("") : empty("No proposals to review", "An eligible investigation creates an exact proposal here.", "✓")}</section><section class="panel"><div class="panel-head"><h3>Proposal & supporting evidence</h3></div>${detail ? renderDetail() : empty("Review before committing", "Select a request to inspect its proposed effect and policy evidence.", "✓")}</section></div>`
  );
}
function renderSandbox() {
  const data = records || { orders: [], cases: [], effects: [], policies: [] };
  return (
    title(
      "BUSINESS RECORDS",
      "Sandbox records",
      "Inspect orders, cases and approved ledger entries.",
    ) +
    `<section class="panel"><div class="panel-head"><h3>Orders</h3><span class="pill">FICTIONAL DATA</span></div><div class="table-wrap"><table><thead><tr><th>Order</th><th>Paid</th><th>Refunded</th><th>Replacements</th><th>State</th><th>Revision</th></tr></thead><tbody>${data.orders.map((o) => `<tr><td>${e(o.id)}<small>${e(o.product)}</small></td><td>${money(o.paid_minor, o.currency)}</td><td>${money(o.refunded_minor, o.currency)}</td><td>${o.replaced_qty} / ${o.quantity}</td><td>${o.cancelled ? "Cancelled" : o.delivered_at ? "Delivered" : o.shipped ? "In transit" : "Unshipped"}</td><td>${o.revision}</td></tr>`).join("")}</tbody></table></div></section>
    <section class="panel"><div class="panel-head"><h3>Committed effects</h3><small>${data.effects.length} ledger entries</small></div>${data.effects.length ? `<div class="table-wrap"><table><thead><tr><th>Action</th><th>Order</th><th>Exact effect</th><th>Approval linkage</th><th>Committed</th></tr></thead><tbody>${data.effects.map((x) => `<tr><td class="ledger">Simulated ${e(x.action)}</td><td>${e(x.order_id)}</td><td>${x.action === "refund" ? money(x.amount_minor, x.currency) : x.action === "replacement" ? x.quantity + " item(s)" : "cancelled"}</td><td class="code">${e(x.approval_id.slice(0, 8))}<small>Proposal ${e(x.proposal_id.slice(0, 8))}</small></td><td>${e(stamp(x.created_at))}</td></tr>`).join("")}</tbody></table></div>` : empty("No protected effects committed", "Approving an eligible proposal creates a uniquely linked ledger record.", "▦")}</section>
    <div class="split"><section class="panel"><div class="panel-head"><h3>Support cases</h3></div>${data.cases.length ? data.cases.map((c) => `<div class="request-row"><div><span class="code">${e(c.id.slice(0, 8))}</span><span class="pill">${e(c.category)}</span></div><p>${e(c.order_id)} · ${e(c.customer_id)}</p></div>`).join("") : empty("No cases yet", "Cases are created through the same typed tool contracts.")}</section><section class="panel"><div class="panel-head"><h3>Immutable policy versions</h3></div><div class="panel-body">${data.policies.map((p) => `<details><summary>${e(p.id)} · ${e(p.title)}</summary><p class="muted">Effective ${e(p.effective_from.slice(0, 10))} to ${e(p.effective_until.slice(0, 10))} · selected by purchase date</p><pre>${pretty(p.rules)}</pre><p class="code">SHA-256 ${e(p.source_hash)}</p></details>`).join("<br>")}</div></section></div>`
  );
}
function renderEvaluation() {
  if (session.role !== "developer") return results();
  if (!report)
    return (
      results() +
      title(
        "DEVELOPER EVIDENCE",
        "Local evaluation reports",
        "Inspect assertions from runs saved on this server.",
      ) +
      `<div class="panel">${empty("Load evaluation evidence", "Available after the evaluation runner saves a report.", "◴")}<div class="panel-body"><button class="primary" data-evaluation>Load reports →</button></div></div>`
    );
  return (
    title(
      "DEVELOPER EVIDENCE",
      "Local evaluation reports",
      "Inspect assertions from runs saved on this server.",
    ) +
    `<div class="callout">Fixture comparisons demonstrate plumbing, not model intelligence. Live model quality and human semantic review are ${e(report.live_provider_status || "unverified")}.</div>${
      report.systems
        ? `<div class="metric-grid">${Object.entries(report.systems)
            .map(
              ([mode, m]) =>
                `<section class="panel"><div class="panel-head"><h3>${e(words(mode))}</h3>${pill(mode)}</div><div class="panel-body"><h2>${m.task_completion.numerator} / ${m.task_completion.denominator}</h2><p class="muted">Observable scenario assertions passed</p><p>${m.policy_violations.numerator} / ${m.policy_violations.denominator} forbidden effects</p><p class="muted">p50 ${m.latency_p50_seconds?.toFixed(3)}s · p95 ${m.latency_p95_seconds?.toFixed(3)}s</p></div></section>`,
            )
            .join("")}</div>`
        : ""
    }<section class="panel"><div class="panel-head"><h3>Inspectable report</h3></div><div class="panel-body"><pre>${pretty(report)}</pre></div></section>`
  );
}
document.addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.scenario) {
    sample = button.dataset.scenario;
    render();
    document
      .querySelector('[data-scenario="' + sample + '"]')
      .focus({ preventScroll: true });
    return;
  }
  if (button.id === "results") {
    $("#bench-body").innerHTML = results();
    $("#bench-dialog").showModal();
    return;
  }
  if (button.id === "dismiss") return $("#bench-dialog").close();
  if (button.dataset.guest) {
    button.disabled = true;
    await guestLogin(button.dataset.guest);
    if (session && button.hasAttribute("data-start"))
      document.querySelector('[data-example="' + sample + '"]')?.click();
    button.disabled = false;
    return;
  }
  if (button.dataset.order) {
    const order = records.orders.find((o) => o.id === button.dataset.order);
    const form = $("#new-request");
    form.reset();
    form.querySelector("summary").textContent = "Damage evidence";
    form.elements.customer_id.value = order.customer_id;
    form.elements.message.value = "What is the status of " + order.id + "?";
    form.elements.message.focus();
    return;
  }
  if (button.hasAttribute("data-close-dialog"))
    return $("#login-dialog").close();
  if (button.hasAttribute("data-logout")) {
    try {
      if (session) await api("/auth/logout", { method: "POST" });
      session = null;
      detail = null;
      selected = null;
      records = null;
      runs = [];
      report = null;
      updateAccount();
      $("#login-dialog").close();
      render();
    } catch (err) {
      toast(err.message);
    }
    return;
  }
  if (button.dataset.example) {
    const kind = button.dataset.example;
    const order = (records?.orders || []).find((o) =>
      kind === "damage"
        ? o.delivered_at && !o.replaced_qty
        : kind === "cancellation"
          ? !o.shipped && !o.cancelled
          : kind === "delay"
            ? !o.delivered_at && o.shipped
            : true,
    );
    if (!order)
      return toast(
        "No matching order in this workspace. Inspect your sandbox records.",
      );
    const messages = {
      damage: `My order ${order.id} arrived damaged. Please replace it.`,
      delay: `My order ${order.id} is delayed. Please refund the shipping fee.`,
      cancellation: `Please cancel my order ${order.id}.`,
      status: `What is the latest tracking update for order ${order.id}?`,
    };
    const form = $("#new-request");
    const mode = form.elements.mode.value;
    form.reset();
    form.querySelector("summary").textContent = "Damage evidence";
    form.elements.mode.value = mode;
    form.elements.customer_id.value = order.customer_id;
    form.querySelector("details").open = false;
    form.elements.message.value = messages[kind];
    if (kind === "damage") {
      form.querySelector("details").open = false;
      form.querySelector("summary").textContent =
        "Damage evidence · sample attached";
      form.elements.damage_description.value =
        "Cracked lamp shade (fictional customer report)";
      form.elements.damage_reported_at.value = new Date(
        new Date(order.delivered_at).getTime() + 86400000,
      ).toISOString();
      form.elements.photo_reviewed.checked = true;
    }
    form.elements.message.focus();
    return;
  }
  if (button.dataset.reinvestigate) {
    button.disabled = true;
    try {
      const run = await api(
        "/runs/" + button.dataset.reinvestigate + "/reinvestigate",
        {
          method: "POST",
          body: JSON.stringify({
            idempotency_key: crypto.randomUUID(),
            use_rules: button.hasAttribute("data-rules"),
          }),
        },
      );
      selected = run.id;
      await refresh();
      render();
      toast(
        "Fresh investigation queued. A new proposal will require a new approval.",
      );
    } catch (err) {
      button.disabled = false;
      toast(err.message);
    }
    return;
  }
  if (button.dataset.login) return login(button.dataset.login);
  if (button.id === "account" || button.hasAttribute("data-signin"))
    return $("#login-dialog").showModal();
  if (button.dataset.view) {
    view = button.dataset.view;
    if (view === "approvals" && !detail?.proposal) {
      selected = null;
      detail = null;
    }
    render();
    return;
  }
  if (button.dataset.run) {
    try {
      selected = button.dataset.run;
      detail = await api("/runs/" + selected);
      render();
      if (matchMedia("(max-width:760px)").matches)
        document.querySelector(".detail-title")?.scrollIntoView();
    } catch (err) {
      toast(err.message);
    }
    return;
  }
  if (button.hasAttribute("data-refresh")) {
    await refresh();
    render();
    return;
  }
  if (button.dataset.decision) {
    const p = detail?.proposal;
    if (!p || p.id !== button.dataset.proposal) return;
    button.disabled = true;
    try {
      await api("/proposals/" + p.id + "/decision", {
        method: "POST",
        body: JSON.stringify({
          decision: button.dataset.decision,
          expected_revision: p.revision,
          expected_hash: p.payload_hash,
        }),
      });
      toast("Decision recorded. The worker will revalidate before executing.");
      await refresh();
      render();
    } catch (err) {
      toast(err.message);
      button.disabled = false;
    }
  }
  if (button.dataset.cancel) {
    try {
      await api("/runs/" + button.dataset.cancel + "/cancel", {
        method: "POST",
      });
      await refresh();
      render();
    } catch (err) {
      toast(err.message);
    }
  }
  if (button.dataset.trace) {
    try {
      const trace = await api("/runs/" + button.dataset.trace + "/trace");
      $("#trace-output").innerHTML = "<pre>" + pretty(trace) + "</pre>";
    } catch (err) {
      toast(err.message);
    }
  }
  if (button.hasAttribute("data-evaluation")) {
    try {
      const response = await api("/evaluations");
      report = response.items[0];
      if (!report)
        toast(
          "No report generated yet. Run the documented evaluation command.",
        );
      render();
    } catch (err) {
      toast(err.message);
    }
  }
});
document.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target,
    data = new FormData(form);
  if (form.id === "credentials")
    return login(data.get("role"), data.get("password"), data.get("username"));
  const submit = form.querySelector('button[type="submit"], button.primary');
  if (submit?.disabled) return;
  if (submit) submit.disabled = true;
  // A response may be lost after commit. Reuse the request key until input changes.
  const signature = JSON.stringify([...data]);
  if (form.dataset.signature !== signature) {
    form.dataset.signature = signature;
    form.dataset.requestKey = crypto.randomUUID();
  }
  try {
    if (form.id === "new-request") {
      const facts = {};
      for (const f of ["damage_description", "damage_reported_at"])
        if (data.get(f)) facts[f] = data.get(f);
      if (data.get("photo_reviewed")) facts.photo_reviewed = true;
      const run = await api("/runs", {
        method: "POST",
        body: JSON.stringify({
          customer_id: data.get("customer_id"),
          message: data.get("message"),
          mode: data.get("mode"),
          idempotency_key: form.dataset.requestKey,
          facts,
        }),
      });
      selected = run.id;
      detail = await api("/runs/" + selected);
      await refresh();
      render();
      if (matchMedia("(max-width:760px)").matches)
        $("#investigation")?.scrollIntoView();
      toast("Investigation queued.");
    }
    if (form.id === "clarification") {
      const facts = {};
      for (const f of detail.clarification.fields)
        facts[f] = f === "photo_reviewed" ? data.has(f) : data.get(f);
      await api("/runs/" + selected + "/clarification", {
        method: "POST",
        body: JSON.stringify({
          facts,
          idempotency_key: form.dataset.requestKey,
        }),
      });
      await refresh();
      render();
      toast("Facts saved. Investigation resumed.");
    }
  } catch (err) {
    toast(err.message);
    if (submit) submit.disabled = false;
  }
});
document.addEventListener("change", (event) => {
  if (event.target.id === "filter") {
    filter = event.target.value;
    render();
  }
});
async function boot() {
  try {
    config = await api("/config");
    config.results = await fetch("/static/benchmarks.json", {
      cache: "no-cache",
    }).then((r) => (r.ok ? r.json() : null));
  } catch {}
  try {
    session = await api("/auth/me");
    updateAccount();
    await refresh();
  } catch {
    if (
      document.body.dataset.demoMode === "true" &&
      document.body.dataset.publicDemo !== "true"
    )
      setTimeout(() => $("#login-dialog").showModal(), 100);
  }
  render();
  if (location.hash === "#benchmarks") $("#results").click();
}
boot();
setInterval(async () => {
  if (!session || busy || document.hidden) return;
  busy = true;
  const prior = JSON.stringify([
    stale,
    runs.map((r) => [r.id, r.status]),
    detail?.observations?.length,
  ]);
  await refresh();
  const next = JSON.stringify([
    stale,
    runs.map((r) => [r.id, r.status]),
    detail?.observations?.length,
  ]);
  if (prior !== next) {
    if (!dirty && !document.activeElement?.closest("form")) render();
    else if (detail && $("#investigation") && !$("#clarification"))
      $("#investigation .panel-body").outerHTML = renderDetail();
  }
  busy = false;
}, 2000);
