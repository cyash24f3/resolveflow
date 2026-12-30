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
  dirty = false,
  liveProgress = {};
document.addEventListener("input", (ev) => {
  if (ev.target.id === "draft") {
    drafts[sample] = ev.target.value;
    $("#count").textContent = ev.target.value.length + " / 4,000";
    $("[data-start]").disabled = !ev.target.value.trim();
  }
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
  `<span class="pill ${e(mode)}">${e(mode === "provider" ? "AI" : mode === "baseline" ? "RULES" : mode.toUpperCase())}</span>`;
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
    $("#toast").hidden = true;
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
    if ($("#login-dialog").dataset.draft) loadDraft();
  } catch (error) {
    $("#login-error").hidden = false;
    $("#login-error").textContent = error.message;
  }
}
async function guestLogin(role = "operator") {
  try {
    session = await api("/auth/guest", {
      method: "POST",
      body: JSON.stringify({ role }),
    });
    $("#toast").hidden = true;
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
  operations = null;
  $('[data-view="operations"]').hidden = session?.role !== "developer";
  connectUpdates();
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
    $("#connection").textContent = connected ? "● Live updates" : "● Polling for updates";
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
  damage: ["Damaged item", "Delivered", "My desk lamp arrived with a cracked shade. Could you send a replacement for order ORD-1001?", "M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10m-4-17 9 5"],
  delay: ["Late delivery", "In transit", "My lamp is overdue. Can I get a refund for the shipping fee on ORD-1002?", "M3 6h11v11H8m-4 0H2m12-8h4l4 5v3h-2m-4 0h-2M1 10h6m-6 3h4M8 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0m12 0a2 2 0 1 1-4 0 2 2 0 1 1 4 0"],
  cancellation: ["Cancellation", "Not shipped", "I ordered a second lamp by mistake. Please cancel order ORD-1003 before it ships.", "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M8 8l8 8M8 16l8-8"],
};
const drafts = {};
function icon(path) {
  return `<svg class="glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
}
function landing() {
  const [,state, message] = samples[sample];
  const draft = drafts[sample] ?? message;
  const num = Object.keys(samples).indexOf(sample) + 1;
  const guest = document.body.dataset.publicDemo === "true";
  return `<section class="hero" id="desk">
    <div class="intro"><span class="eyebrow"><b></b> Order support sandbox</span>
    <h1>Resolution <em>desk</em><span>.</span></h1>
    <p>Investigate a customer request, check the evidence and decide what happens to the order.</p></div>
    <img src="/static/desk.svg" width="520" height="250" alt="An investigator examining a parcel through a magnifying glass">
  </section>
  <div class="worktop">
    <section class="compose">
      <div class="compose-title"><h2><label for="draft">Customer request</label></h2><small class="code" id="count">${draft.length} / 4,000</small></div>
      <textarea id="draft" maxlength="4000" aria-describedby="start-note" placeholder="Describe what happened to order ORD-100${num}…">${e(draft)}</textarea>
      <div class="examples">${Object.entries(samples).map(([key,[name,,,path]]) =>
        `<button data-scenario="${key}" aria-pressed="${sample === key}">${icon(path)}${name}</button>`).join("")}</div>
      <div class="launch"><span id="start-note">${icon("M12 2 3 6v5c0 6 9 11 9 11s9-5 9-11V6zM8 12l3 3 5-6")}${guest ? "Private demo workspace" : "Fictional orders only"}</span>
      <button class="primary" data-start ${draft.trim() ? "" : "disabled"} ${guest ? 'data-guest="operator"' : 'data-signin'}>Open case <span>→</span></button></div>
    </section>
    <section class="folder" aria-live="polite">
      <div class="tab"><span class="eyebrow">Order file</span></div>
      <div class="folder-body">
        <div class="receipt">
          <div class="file-id"><span class="code">ORD-100${num}</span><span class="delivery ${sample}">${state}</span></div>
          <div class="item"><img src="/static/lamp.svg" width="78" height="78" alt=""><div><h2>Arc desk lamp</h2><small>Quantity 1 · SKU-ARC</small></div><strong>₹2,400</strong></div>
          <div class="bill"><span>Shipping</span><span>₹99</span></div>
          <div class="bill total"><span>Total paid</span><strong>₹2,499</strong></div>
        </div>
        <div class="folder-foot"><span class="code">Sample order &nbsp; 0${num} / 03</span><span class="barcode"></span></div>
      </div>
    </section>
  </div>
  <section id="guide"><h2>How it works</h2>
  <div class="steps">${[
    ["Investigate", "Open a sample case and use rules or AI to check order and tracking records."],
    ["Check the evidence", "Supply missing details and see which policy applies to the order."],
    ["Review the decision", "Switch to supervisor to approve or reject the proposal, then inspect the ledger."],
  ].map(([t,d],i)=>`<article><span class="code">0${i+1}</span><div><h3>${t}</h3><p>${d}</p></div></article>`).join("")}</div></section>`;
}

// Map the public example to a private order only after authentication.
function loadDraft() {
  const form = $("#new-request");
  if (!form) return;
  const example = samples[sample][2];
  const draft = drafts[sample] ?? example;
  const publicId = "ORD-100" + (Object.keys(samples).indexOf(sample) + 1);
  const order = records?.orders.find(o => o.id === publicId ||
    (session.guest && o.id.endsWith(publicId.slice(-1))));
  if (!order) return toast("Choose an available order in this workspace.");
  if (sample === "damage" && draft === example && !order.replaced_qty)
    $('[data-example="damage"]').click();
  form.elements.customer_id.value = order.customer_id;
  form.elements.message.value = draft.replaceAll(publicId, order.id);
  dirty = true;
  form.elements.message.focus({preventScroll:true});
}
function orderCard() {
  const orders = records?.orders || [];
  return `<div class="panel-body guide"><img src="/static/desk.svg" alt=""><h2>Choose a sample order</h2>
 <p>Load a request or write your own with one of these order IDs.</p>
 ${orders.map((o) => `<button class="order" data-order="${e(o.id)}"><span><strong>${e(o.product)}</strong><small>${e(o.id)}</small></span><span>${o.cancelled ? "Cancelled" : o.delivered_at ? "Delivered" : o.shipped ? "In transit" : "Not shipped"} ↗</span></button>`).join("")}</div>`;
}
const modelName = (id) =>
  id === "gemini-3.5-flash-lite" ? "Gemini 3.5 Flash Lite" : id;
function results() {
  const data = config.results;
  if (!data?.investigations) return "<p>Benchmark report unavailable.</p>";
  const { routing, investigations, workflow, recovery } = data;
  const score = (metric) => `${metric.numerator}/${metric.denominator}`;
  return (
    title(
      "RECORDED TESTS",
      "Benchmarks",
      "Synthetic requests · recorded runs · simulated approvals",
    ) +
    `<div class="bench-flow">
    <section><div class="bench-step">01</div><div>
      <h3>Understand the request</h3>
      <p>${e(modelName(routing.model))} identified the right action in <b>${routing.correct}/${routing.count}</b> messages. Rules matched <b>${routing.rules}/${routing.count}</b> on the same set.</p>
      <p class="muted">Both misses involved a missing order number. The server asks for it before looking up an order.</p>
    </div></section>
    <section><div class="bench-step">02</div><div>
      <h3>Resolve the case</h3>
      <p>The AI-assisted workflow passed <b>${investigations.correct}/${investigations.count}</b> cases. Rules passed <b>${investigations.rules}/${investigations.count}</b>. Each case checks the decision, approval and ledger.</p>
      <p class="muted">Tool use passed ${investigations.tools}/${investigations.count} checks. The audit found ${investigations.violations} policy violations. One case stopped at intake before a model call.</p>
    </div></section>
    <section><div class="bench-step">03</div><div>
      <h3>Recover without duplicates</h3>
      <p>A worker stopped after recording a change. After restart, the ledger still held <b>${recovery.effects_after_restart} entry</b> for that action.</p>
      <p class="muted">Separate rules tests passed ${score(workflow.task_completion)} scenarios, including ${score(workflow.approval_compliance)} approval checks.</p>
    </div></section></div>
    <a class="text-link" target="_blank" rel="noreferrer" href="https://github.com/cyash24f3/resolveflow/blob/main/docs/RESULTS.md">Test methods and evidence</a>`
  );
}
function render() {
  $("#workspace .nav.active")?.classList.remove("active");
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
      operations: renderOperations,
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
      "Resolution desk",
      "Select an example or enter a customer request.",
      `<button class="secondary" data-refresh>↻ Refresh</button>`,
    ) +
    `
    <div class="split"><div><section class="panel"><div class="panel-head"><h3>New investigation</h3><span class="label-meta">01 / REQUEST</span></div><form id="new-request" class="panel-body">
    <div class="form-row"><label>Assigned customer<select name="customer_id">${(records?.customers || []).map((c) => `<option value="${e(c.id)}">${e(c.name)}</option>`).join("")}</select></label><label>Execution mode<select name="mode"><option value="provider" ${session.provider_enabled ? "" : "disabled"}>AI · ${e(modelName(config.model) || "unavailable")}</option><option value="baseline" selected>Rules only</option>${session.guest ? "" : '<option value="fixture">Scripted fixture · testing</option>'}</select></label></div>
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
function stepPipeline(r) {
  const prog = liveProgress[r.id];
  const obsTools = new Set([
    ...(r.observations || []).map((o) => o.tool),
    ...(prog?.tools || []),
  ]);
  const terminal = ["completed", "rejected", "escalated", "failed", "cancelled"].includes(r.status);
  const stages = [
    { key: "intake", label: "Queued", done: true },
    {
      key: "records",
      label: "Order & tracking",
      done: obsTools.has("get_order") || obsTools.has("get_tracking"),
    },
    {
      key: "policy",
      label: "Policy & eligibility",
      done: obsTools.has("search_policy") || obsTools.has("check_resolution_eligibility"),
    },
    {
      key: "proposal",
      label: "Proposal",
      done: Boolean(r.proposal_id) || obsTools.has("propose_resolution"),
    },
    {
      key: "ledger",
      label: r.committed_effects?.length ? "Ledger committed" : "Outcome",
      done: terminal,
    },
  ];
  let activeIdx = stages.findIndex((s) => !s.done);
  if (activeIdx === -1) activeIdx = stages.length - 1;
  const activeNote =
    !terminal && prog?.latest_tool
      ? ` · Live: ${words(toolTitles[prog.latest_tool] || prog.latest_tool)}`
      : !terminal
        ? ` · ${words(r.status)}`
        : "";
  return `<div class="step-track" aria-label="Investigation progress">
    <div class="step-track-head"><span class="code">LIVE STEP PIPELINE${e(activeNote)}</span><small class="code">${obsTools.size} step(s)</small></div>
    <ol class="step-pills">${stages
      .map(
        (s, idx) =>
          `<li class="${s.done ? "done" : idx === activeIdx && !terminal ? "current" : ""}"><i>${s.done ? "✓" : idx + 1}</i>${e(s.label)}</li>`,
      )
      .join("")}</ol>
  </div>`;
}
function latencyBreakdownBar(llm, pacing, toolDb, active) {
  const total = Math.max(0.001, (llm || 0) + (pacing || 0) + (toolDb || 0), active || 0);
  const llmPct = Math.round(((llm || 0) / total) * 100);
  const pacePct = Math.round(((pacing || 0) / total) * 100);
  const dbPct = Math.max(
    toolDb > 0 ? 4 : 0,
    Math.min(100 - llmPct - pacePct, Math.round(((toolDb || 0) / total) * 100)),
  );
  const title = `LLM ${(llm || 0).toFixed(3)}s · Pacing ${(pacing || 0).toFixed(3)}s · DB/Tools ${(toolDb || 0).toFixed(3)}s`;
  return `<svg class="lat-stack" viewBox="0 0 100 6" preserveAspectRatio="none" role="img" aria-label="${e(title)}"><title>${e(title)}</title><rect x="0" y="0" width="${llmPct}" height="6" class="seg-llm"/><rect x="${llmPct}" y="0" width="${pacePct}" height="6" class="seg-pace"/><rect x="${llmPct + pacePct}" y="0" width="${dbPct}" height="6" class="seg-db"/></svg>`;
}
function renderDetail() {
  const r = detail;
  const t = r.timing || {};
  const llm = t.llm_seconds || 0,
    pacing = t.pacing_seconds || 0,
    toolDb = t.tool_db_seconds || 0;
  return `<div class="panel-body"><span class="label-meta code">RF-${e(r.id.slice(0, 8))}</span><h2 class="detail-title">${e(words(r.status === "awaiting_approval" ? "Review proposal" : r.status === "awaiting_information" ? "More details needed" : r.final?.outcome || "Checking order"))}</h2><div class="detail-meta">${status(r.status)}${pill(r.mode)}</div><div class="request-quote">${e(r.request)}</div>
    ${stepPipeline(r)}
    ${r.final?.explanation ? `<div class="result ${["awaiting_approval", "awaiting_information"].includes(r.status) ? "warning" : ["failed", "rejected"].includes(r.status) ? "error" : ""}"><strong>${e(words(r.final.outcome))}</strong><p>${e(r.final.explanation)}</p><span class="muted">${r.committed_effects.length} ledger entries · ${e(r.mode)} mode</span></div>` : `<div class="callout">${e(words(r.status))}. Live step updates stream via SSE as the worker records observations.</div>`}
    ${r.status === "awaiting_information" ? clarificationForm(r) : ""}${r.status === "awaiting_approval" && session.guest && session.role === "operator" ? '<div class="callout">Ready for review. <button class="primary" data-guest="supervisor">Switch to demo supervisor →</button></div>' : ""}
    <div class="section-label">Evidence trail</div>${r.observations?.length ? r.observations.map((o) => `<div class="observation"><div><h3>${e(toolTitles[o.tool] || o.tool)}</h3><small>${e(o.observation_id)}</small><p>${e(observationSummary(o))}</p><details><summary>Source record</summary><pre>${pretty(o)}</pre></details></div></div>`).join("") : '<p class="muted">No tool observations yet. A separate worker processes queued runs.</p>'}
    ${r.proposal ? `<div class="section-label">Proposed effect</div>${proposalCard(r.proposal)}` : ""}
    ${r.committed_effects.length ? `<div class="section-label">Committed sandbox state</div>${r.committed_effects.map((effect) => `<div class="result"><strong>Simulated ${e(effect.action)} committed</strong><p>${effect.action === "refund" ? money(effect.amount_minor, effect.currency) : effect.action === "replacement" ? `${effect.quantity} replacement item(s)` : "Order cancelled"} · ${e(effect.order_id)}</p><small class="code">Effect ${e(effect.id)}</small></div>`).join("")}` : ""}
    <div class="section-label">Execution &amp; latency breakdown</div><div class="exec-strip">
      ${t.model ? `<span><b>Model</b> ${e(modelName(t.model))}${t.fallback_used ? ' <em class="tag-warn">fallback</em>' : ""}</span>` : ""}
      <span><b>Calls</b> ${t.tool_calls} tool · ${t.model_calls} model</span>
      <span><b>Active</b> ${t.active_seconds != null ? t.active_seconds.toFixed(3) + "s" : "—"}</span>
      <span><b>LLM</b> ${llm.toFixed(3)}s</span>
      <span><b>Pacing</b> ${pacing.toFixed(3)}s</span>
      <span><b>DB/Tools</b> ${toolDb.toFixed(3)}s</span>
      <span><b>Tokens</b> ${t.tokens != null ? (t.prompt_tokens != null ? `${t.tokens.toLocaleString()} (${t.prompt_tokens.toLocaleString()} in / ${t.completion_tokens.toLocaleString()} out)` : t.tokens.toLocaleString()) : "unknown / n/a"}</span>
      <span><b>Est. cost</b> ${t.estimated_usd != null ? "$" + t.estimated_usd.toFixed(6) : r.mode === "provider" ? "unpriced" : "$0 (rules)"}</span>
      ${t.context_compressions ? `<span><b>Compression</b> ${t.context_compressions}× (${t.context_chars_saved.toLocaleString()} chars saved)</span>` : ""}
      <div class="exec-bar-wrap">${latencyBreakdownBar(llm, pacing, toolDb, t.active_seconds)}</div>
    </div>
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
  return `<div class="proposal"><div class="proposal-top"><span class="eyebrow">SIMULATED ${e(d.action.toUpperCase())}</span><span class="pill">${e(p.status)}</span></div><div class="proposal-effect">${e(exact)}</div>${d.action === "refund" && d.currency === "INR" ? `<div class="fx-estimate"><button class="text-link" data-estimate="${e(p.id)}">Show currency estimates</button><p aria-live="polite" class="muted"></p></div>` : ""}<div class="proposal-grid"><div><small>Order / customer</small>${e(d.order_id)} / ${e(d.customer_id)}</div><div><small>Business record revision</small>${d.order_revision}</div><div><small>Policy / rules</small>${e(d.policy_id)} · ${e(d.rule_ids.join(", "))}</div><div><small>Approval expiry</small>${e(stamp(p.expires_at))}</div></div><details class="muted"><summary>Inspect immutable payload & hash</summary><pre>${pretty(p)}</pre></details>${p.status === "pending" ? `<div class="proposal-actions"><button class="primary" data-decision="approve" data-proposal="${e(p.id)}" ${session.role === "supervisor" ? "" : "disabled"}>Approve exact effect ✓</button><button class="secondary danger" data-decision="reject" data-proposal="${e(p.id)}" ${session.role === "supervisor" ? "" : "disabled"}>Reject</button></div><p class="muted">${session.role !== "supervisor" ? "Switch to a supervisor session to decide." : "Approval binds to this payload, hash and revision. Changed facts require a new proposal."}</p>` : ""}</div>`;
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
let operations = null,
  telemetry = null,
  telemetryMode = "all";
async function loadOperations() {
  const who = session;
  if (who?.role !== "developer" || view !== "operations") return;
  try {
    const metrics = await api("/metrics");
    if (who !== session || view !== "operations") return;
    operations = metrics.operations;
    telemetry = metrics.telemetry || null;
    render();
  } catch (error) {
    if (who !== session) return;
    operations = null;
    telemetry = null;
    toast(error.message);
    render();
  }
}
function renderOperations() {
  const m = operations;
  const heading = title(
    "DEVELOPER · OPERATIONS & TELEMETRY",
    "Operations & cost desk",
    "Shared worker pool, per-request token usage, estimated cost, and latency",
    '<button class="secondary" data-refresh>↻ Refresh</button>',
  );
  if (!m) return heading + '<div class="callout">Waiting for worker metrics…</div>';
  const pct = (a, b) => b ? Math.round(100 * a / b) + "%" : "—";
  const seconds = (v) => v == null ? "—" : v.toFixed(2) + " s";
  const usd = (v, mode) =>
    v != null ? "$" + v.toFixed(6) : mode === "baseline" || mode === "fixture" ? "$0.000000" : "unpriced";
  const recovery = config.results?.recovery;
  const tile = (label, value, hint) => `<div class="panel panel-body"><small>${label}</small><h2>${value}</h2><span class="muted">${hint}</span></div>`;
  const ts = telemetry?.summary;
  const allReqs = telemetry?.requests || [];
  const filteredReqs =
    telemetryMode === "all" ? allReqs : allReqs.filter((r) => r.mode === telemetryMode);
  const maxActive = Math.max(0.05, ...filteredReqs.map((r) => r.active_seconds || 0));
  const telemetrySection = ts
    ? `
    <div class="section-label">Token, cost &amp; latency telemetry · Recent requests</div>
    <div class="ops-grid">
      ${tile("Reported tokens", ts.total_tokens ? ts.total_tokens.toLocaleString() : "0", ts.prompt_tokens || ts.completion_tokens ? `${ts.prompt_tokens.toLocaleString()} in · ${ts.completion_tokens.toLocaleString()} out` : `${ts.token_coverage_known}/${ts.token_coverage_total} AI runs reported`)}
      ${tile("Estimated cost", ts.estimated_usd != null ? "$" + ts.estimated_usd.toFixed(6) : ts.provider_requests ? "Unpriced" : "$0.00", ts.provider_requests ? `${ts.priced_calls} priced · ${ts.unpriced_calls} unpriced calls` : "Rules-only runs incur no model cost")}
      ${tile("Active latency · p50 / p95", `${seconds(ts.active_p50_seconds)} / ${seconds(ts.active_p95_seconds)}`, `DB/tools p95 ${seconds(ts.tool_db_p95_seconds)} · LLM p95 ${seconds(ts.llm_p95_seconds)} · Pacing p95 ${seconds(ts.pacing_p95_seconds)}`)}
      ${tile("Routing &amp; compression", `${ts.fallback_calls} fallbacks`, `${ts.context_compressions} compressions · ${ts.context_chars_saved.toLocaleString()} chars saved`)}
    </div>
    ${telemetry.models?.length ? `<section class="panel"><div class="panel-head"><h3>Per-model usage &amp; latency</h3><small>${telemetry.models.length} model(s)</small></div>
      <div class="table-wrap"><table><thead><tr><th>Model</th><th>Calls</th><th>Fallbacks</th><th>Prompt / Completion</th><th>Total tokens</th><th>Est. USD</th><th>Latency p50 / p95</th></tr></thead><tbody>
      ${telemetry.models.map((mod) => `<tr><td class="code">${e(modelName(mod.model))}</td><td>${mod.calls}</td><td>${mod.fallback_calls}</td><td class="num">${mod.prompt_tokens.toLocaleString()} / ${mod.completion_tokens.toLocaleString()}</td><td class="num">${mod.total_tokens.toLocaleString()}</td><td class="num">${mod.estimated_usd != null ? "$" + mod.estimated_usd.toFixed(6) : "unpriced"}</td><td class="num">${seconds(mod.p50_seconds)} / ${seconds(mod.p95_seconds)}</td></tr>`).join("")}
      </tbody></table></div></section>` : ""}
    <section class="panel"><div class="panel-head"><h3>Per-request breakdown</h3>
      <div class="lat-legend"><span><i class="seg-llm"></i>LLM</span><span><i class="seg-pace"></i>Pacing</span><span><i class="seg-db"></i>DB/Tools</span></div>
      <select id="telemetry-mode" aria-label="Filter telemetry by mode">${["all", "provider", "baseline", "fixture"].map((x) => `<option value="${x}" ${x === telemetryMode ? "selected" : ""}>${x === "all" ? "All modes" : x === "provider" ? "AI mode" : x === "baseline" ? "Rules mode" : "Fixture"}</option>`).join("")}</select>
    </div>
    ${filteredReqs.length ? `<div class="table-wrap"><table><thead><tr><th>Request</th><th>Mode / Model</th><th>Tokens</th><th>Est. USD</th><th>LLM / Pacing / DB latency</th><th>Status</th></tr></thead><tbody>
    ${filteredReqs.map((req) => {
      const llm = req.llm_seconds || 0,
        pace = req.pacing_seconds || 0,
        db = req.tool_db_seconds || 0;
      const pctBar = req.active_seconds ? Math.max(4, Math.min(100, Math.round((req.active_seconds / maxActive) * 100))) : 0;
      return `<tr>
        <td><button class="text-link code" data-run="${e(req.run_id)}">RF-${e(req.run_id.slice(0, 8))}</button><small>${e(stamp(req.created_at))}</small></td>
        <td>${pill(req.mode)} ${req.model ? `<small>${e(modelName(req.model))}${req.fallback_used ? " · fallback" : ""}</small>` : "<small>local rules</small>"}</td>
        <td class="num">${req.total_tokens != null ? req.total_tokens.toLocaleString() : "—"}${req.prompt_tokens != null ? `<small>${req.prompt_tokens.toLocaleString()} in / ${req.completion_tokens.toLocaleString()} out</small>` : ""}</td>
        <td class="num">${usd(req.estimated_usd, req.mode)}</td>
        <td class="num"><div class="lat-cell"><span>${seconds(req.active_seconds)} <small>${llm.toFixed(2)}s LLM · ${pace.toFixed(2)}s pace · ${db.toFixed(2)}s DB</small></span><svg class="lat-bar" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true"><rect x="0" y="0" width="${pctBar}" height="4" class="seg-total"/></svg>${latencyBreakdownBar(llm, pace, db, req.active_seconds)}</div>${req.context_compressions ? `<small>compressed ${req.context_compressions}×</small>` : ""}</td>
        <td>${status(req.status)}</td>
      </tr>`;
    }).join("")}
    </tbody></table></div>` : empty("No requests recorded yet", "Run an investigation to inspect per-request token, cost, and latency metrics.", "◴")}</section>`
    : "";
  return heading + `
    ${m.degraded ? `<div class="result error">Service degraded. ${!m.active_workers ? "No worker has reported recently." : m.stalled_jobs ? m.stalled_jobs + " running job(s) have stopped making progress." : "The oldest eligible job has exceeded its wait limit."}</div>` : ""}
    <div class="ops-grid">
      ${tile("Active workers", m.active_workers, "Latest heartbeat within timeout")}
      ${tile("Utilization", pct(m.busy_slots, m.slots), m.busy_slots + " of " + m.slots + " slots busy")}
      ${tile("Queue depth", m.queue_depth, "Eligible for pickup now")}
      ${tile("Oldest wait", seconds(m.oldest_seconds), "Includes expired leases")}
    </div>
    <div class="section-label">Delivery attempts · Last hour</div>
    <div class="ops-grid">
      ${tile("Throughput", m.finished + " / h", pct(m.finished - m.failed, m.finished) + " finished without failure")}
      ${tile("Retry frequency", pct(m.retries, m.starts), m.retries + " of " + m.starts + " starts")}
      ${tile("Queue wait · p95", seconds(m.queue_p95_seconds), "Before processing")}
      ${tile("Processing · p95", seconds(m.processing_p95_seconds), "Excludes human review")}
    </div>
    ${telemetrySection}
    <section class="panel"><div class="panel-head"><h3>Recovery after lease expiry</h3><small>Last hour</small></div>
    <div class="panel-body"><p><b>${m.recoveries}</b> deliveries reclaimed by a worker · <b>${m.duplicates}</b> duplicate actions prevented</p>
    ${recovery ? `<p class="muted">Recorded crash test · The worker stopped after committing an action. After restart, the ledger held ${e(recovery.effects_after_restart)} entry for that action.</p>` : ""}</div></section>
    <section class="panel"><div class="panel-head"><h3>Recent failed jobs</h3><button class="text-link" data-view="sandbox">View transaction history →</button></div>
    ${m.failures.length ? `<div class="table-wrap"><table><thead><tr><th>Investigation</th><th>Failure</th><th>Attempts</th><th>Updated</th><th>Recovery</th></tr></thead><tbody>
    ${m.failures.map((f) => `<tr><td><button class="text-link" data-run="${e(f.id)}">RF-${e(f.id.slice(0,8))}</button></td><td>${e(words(f.error))}</td><td>${f.attempts}</td><td>${e(stamp(f.updated_at))}</td><td>${f.can_retry ? `<button class="secondary" data-retry="${e(f.id)}">Retry job</button>` : "Review required"}</td></tr>`).join("")}
    </tbody></table></div>` : empty("No failed jobs", "Eligible transient failures can be retried here.", "✓")}</section>
    ${m.refund_checks.length ? `<section class="panel"><div class="panel-head"><h3>Stripe sandbox · Recent checks</h3></div>
      <div class="table-wrap"><table><thead><tr><th>Order</th><th>Refund</th><th>Result</th><th>Checked</th></tr></thead><tbody>
      ${m.refund_checks.map((c) => `<tr><td>${e(c.order_id)}</td><td class="code">${e(c.refund_id)}</td><td>${e(c.result)}</td><td>${e(stamp(c.checked_at))}</td></tr>`).join("")}
      </tbody></table></div></section>` : ""}`;
}

function renderEvaluation() {
  if (session.role !== "developer") return results();
  if (!report)
    return (
      results() +
      title(
        "DEVELOPER EVIDENCE",
        "Rules regression report",
        "Review the saved results for each workflow category.",
      ) +
      `<div class="panel">${empty("Load evaluation evidence", "Open the full test record, including approval and recovery checks.", "◴")}<div class="panel-body"><button class="primary" data-evaluation>Load reports →</button></div></div>`
    );
  return (
    title(
      "DEVELOPER EVIDENCE",
      "Rules regression report",
      "Review the saved results for each workflow category.",
    ) +
    `<div class="callout">Rules-only checks on synthetic orders. No model calls were made.</div>${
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
  if (button.dataset.estimate) {
    const output = button.nextElementSibling;
    button.disabled = true;
    output.textContent = "Checking reference rates…";
    try {
      const quote = await api(
        "/proposals/" +
          encodeURIComponent(button.dataset.estimate) +
          "/estimate",
      );
      output.textContent =
        Object.entries(quote.estimates_minor)
          .map(([code, value]) => code + " " + (value / 100).toFixed(2))
          .join(" · ") +
        " — Frankfurter, " +
        quote.as_of +
        ". Approval stays in INR.";
      button.hidden = true;
    } catch {
      output.textContent = "Estimates unavailable. Approval stays in INR.";
    } finally {
      button.disabled = false;
    }
    return;
  }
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
    if (session && button.hasAttribute("data-start")) loadDraft();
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
    dirty = true;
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
      $("#toast").hidden = true;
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
    dirty = true;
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
  if (button.id === "account" || button.hasAttribute("data-signin")) {
    $("#login-dialog").dataset.draft = button.hasAttribute("data-start") ? "yes" : "";
    $("#login-error").hidden = true;
    return $("#login-dialog").showModal();
  }
  if (button.dataset.view) {
    $("#toast").hidden = true;
    view = button.dataset.view;
    if (view === "operations") loadOperations();
    if (view === "approvals" && !detail?.proposal) {
      selected = null;
      detail = null;
    }
    render();
    return;
  }
  if (button.dataset.retry) {
    button.disabled = true;
    try {
      await api("/runs/" + button.dataset.retry + "/retry", { method: "POST" });
      toast("Investigation requeued.");
      await refresh();
    } catch (error) {
      toast(error.message);
    }
    await loadOperations();
    return;
  }
  if (button.dataset.run) {
    if (view === "operations") view = "requests";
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
    if (view === "operations") return loadOperations();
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
  if (event.target.id === "telemetry-mode") {
    telemetryMode = event.target.value;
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
  } catch {}
  render();
  if (location.hash === "#benchmarks") $("#results").click();
}
let stream = null, connected = false, pendingRefresh = false, reconnectTimer;
function connectUpdates() {
  clearTimeout(reconnectTimer);
  stream?.close();
  stream = null;
  connected = false;
  if (!session || !window.EventSource || document.hidden) return;
  const source = new EventSource("/api/v1/updates");
  stream = source;
  source.addEventListener("progress", (ev) => {
    if (stream !== source) return;
    connected = true;
    try {
      const payload = JSON.parse(ev.data);
      for (const item of payload.runs || []) liveProgress[item.run_id] = item;
      if (detail && liveProgress[detail.id] && $("#investigation") && !$("#clarification")) {
        const track = $("#investigation .step-track");
        if (track) track.outerHTML = stepPipeline(detail);
      }
    } catch {}
  });
  source.onmessage = () => {
    if (stream !== source) return;
    connected = true;
    refreshChanges();
  };
  source.onerror = () => {
    if (stream !== source) return;
    connected = false;
    // EventSource retries interrupted connections. Reopen closed streams too.
    if (source.readyState === EventSource.CLOSED)
      reconnectTimer = setTimeout(connectUpdates, 5000);
  };
}
document.addEventListener("visibilitychange", () => {
  connectUpdates();
  if (!document.hidden) refreshChanges();
});
setInterval(() => {
  if (!connected || stale) refreshChanges();
}, 2000);
setInterval(() => {
  if (!document.hidden) loadOperations();
}, 5000);

async function refreshChanges() {
  if (!session || document.hidden) return;
  if (busy) {
    pendingRefresh = true;
    return;
  }
  busy = true;
  const prior = JSON.stringify([
    stale,
    runs.map((r) => [r.id, r.status]),
    detail?.updated_at,
    detail?.status,
    detail?.observations?.length,
  ]);
  await refresh();
  const next = JSON.stringify([
    stale,
    runs.map((r) => [r.id, r.status]),
    detail?.updated_at,
    detail?.status,
    detail?.observations?.length,
  ]);
  if (prior !== next) {
    if (!dirty && !document.activeElement?.closest("form")) render();
    else if (detail && $("#investigation") && !$("#clarification"))
      $("#investigation .panel-body").outerHTML = renderDetail();
  }
  busy = false;
  if (pendingRefresh) {
    pendingRefresh = false;
    refreshChanges();
  }
}
boot();
