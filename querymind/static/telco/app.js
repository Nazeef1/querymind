"use strict";
// QueryMind telco demo UI: plain JS, no build step. Four pages switched by the URL hash.

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const SYSTEMS = ["crm", "billing", "network", "porting"];
const LABEL = { crm: "CRM", billing: "Billing", network: "Network", porting: "Porting", identity: "Identity" };
const sysChip = (s) => `<span class="chip sys-${esc(s)}">${esc(LABEL[s] || s)}</span>`;
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

const state = { meta: null, current: null };

// ------------------------------------------------------------------------------ formatting
function fmt(v) {
  if (v === null || v === undefined || v === "") return '<span class="muted">—</span>';
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(v)) return esc(v.slice(0, 16).replace("T", " "));
  if (typeof v === "number" && !Number.isInteger(v)) return v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return esc(v);
}
const ms = (x) => (x >= 1000 ? `${(x / 1000).toFixed(1)} s` : `${Math.round(x)} ms`);

function table(rows, { wrap = [], tall = false } = {}) {
  if (!rows || !rows.length) return '<div class="muted">No rows.</div>';
  const cols = Object.keys(rows[0]);
  const head = cols.map((c) => `<th>${esc(c)}</th>`).join("");
  const body = rows.map((r) => `<tr>${cols.map((c) => `<td class="${wrap.includes(c) ? "wrap" : ""}">${fmt(r[c])}</td>`).join("")}</tr>`).join("");
  return `<div class="scroll${tall ? " tall" : ""}"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function gridTable(columns, rows) {
  if (!columns?.length) return "";
  const head = columns.map((c) => `<th>${esc(c)}</th>`).join("");
  const body = rows.slice(0, 300).map((r) => `<tr>${r.map((v) => `<td>${fmt(v)}</td>`).join("")}</tr>`).join("");
  return `<div class="scroll tall"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// ------------------------------------------------------------------------------ context + API
function context() {
  const ticket = $("#ticket").value.trim();
  const operator = $("#operator").value;
  localStorage.setItem("qm.ticket", ticket);
  localStorage.setItem("qm.operator", operator);
  return { ticket_ref: ticket, operator };
}

function needTicket(out) {
  const ctx = context();
  if (/^[A-Za-z0-9][A-Za-z0-9_\-/.]{2,39}$/.test(ctx.ticket_ref)) {
    $("#ticket").classList.remove("missing");
    return ctx;
  }
  $("#ticket").classList.add("missing");
  $("#ticket").focus();
  out.innerHTML = `<div class="card error">Enter the ticket reference first. Every access to customer data is tied to a ticket and written to the audit log.</div>`;
  return null;
}

async function api(path, body) {
  const opts = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = data.detail;
    throw new Error(Array.isArray(d) ? d.map((x) => `${x.loc?.slice(-1)[0]}: ${x.msg}`).join("; ") : d || r.statusText);
  }
  return data;
}

async function busy(button, label, fn) {
  const old = button.textContent;
  button.disabled = true;
  button.textContent = label;
  try { return await fn(); } finally { button.disabled = false; button.textContent = old; }
}

// ------------------------------------------------------------------------------ pages
function show(page) {
  page = ["lookup", "ask", "audit", "systems"].includes(page) ? page : "lookup";
  document.querySelectorAll(".page").forEach((p) => (p.hidden = p.id !== `page-${page}`));
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === page));
  if (page === "systems" && !$("#systems-out").innerHTML) loadSystems();
  if (page === "audit") loadAudit();
}

// ------------------------------------------------------------------------------ lookup
async function lookup(identifier, customerId) {
  const out = $("#lookup-out");
  const ctx = needTicket(out);
  if (!ctx) return;
  const btn = $("#lookup-form button");
  out.innerHTML = `<div class="status">Searching the identity index and querying four systems…</div>`;
  try {
    const body = { ...ctx };
    if (customerId) body.customer_id = customerId; else body.identifier = identifier;
    const data = await busy(btn, "Looking up…", () => api("/api/lookup", body));
    state.current = { kind: "lookup", resultId: data.result_id, data: data.result, revealed: false, target: out };
    renderLookup(out, data.result, { resultId: data.result_id });
  } catch (e) {
    out.innerHTML = `<div class="card error">${esc(e.message)}</div>`;
  }
}

function renderLookup(out, r, { resultId, revealed = false, focus = [] } = {}) {
  if (r.status === "invalid" || r.status === "not_found") {
    out.innerHTML = `<div class="card">${esc(r.message || "Nothing found.")} <span class="muted">(${ms(r.elapsed_ms)})</span></div>`;
    return;
  }
  if (r.status === "ambiguous") {
    const items = r.candidates.map((c) => `<li><button class="link" data-cid="${c.customer_id}">Customer ${c.customer_id}</button> · ${esc(c.name)} <span class="muted">(matched on ${esc(c.matched_on)})</span></li>`).join("");
    out.innerHTML = `<div class="card"><h2>${esc(r.message)}</h2><p class="muted">This identifier is linked to more than one customer, for example a number listed as the contact of one person and billed to another.</p><ul>${items}</ul></div>`;
    out.querySelectorAll("[data-cid]").forEach((b) => (b.onclick = () => lookup(null, Number(b.dataset.cid))));
    return;
  }
  out.innerHTML = profileHtml(r, { resultId, revealed, focus });
  bindReveal(out);
  const focused = out.querySelector(".card.focus");
  if (focused) focused.scrollIntoView({ behavior: "smooth", block: "center" });
}

function profileHtml(r, { resultId, revealed, focus }) {
  const p = r.profile;
  const sec = Object.fromEntries(p.sections.map((s) => [s.system, s]));
  const people = sec.crm?.tables["crm.customers"] || [];
  const c = people[0] || {};
  const slowest = Math.max(...p.sections.map((s) => s.elapsed_ms));
  const revealCtl = revealed
    ? `<span class="revealed">Revealed · logged</span>`
    : resultId ? `<button class="secondary" data-reveal>Reveal personal data</button>` : "";

  const kv = (k, v) => `<dt>${esc(k)}</dt><dd>${v}</dd>`;
  const address = c.address_line ? `${fmt(c.address_line)}, ${fmt(c.city)}, ${fmt(c.postcode)} ${fmt(c.state)}` : "—";
  const flags = p.flags.length
    ? p.flags.map((f) => `<div class="flag ${esc(f.severity)}"><b>${esc(f.title)}</b>${esc(f.detail)}${f.line ? ` <span class="mono">(${esc(f.line)})</span>` : ""}</div>`).join("")
    : `<div class="muted">No flags.</div>`;
  const ids = p.identifiers.map((i) => `<span class="tag"><span class="muted">${esc(i.type)}</span> <span class="mono">${esc(i.value)}</span> ${i.systems.map(sysChip).join(" ")}</span>`).join("");
  const others = people.slice(1).map((d) => `<div class="muted" style="font-size:12.5px">Also registered as <b>${fmt(d.full_name)}</b> (CRM ${d.customer_id}, IC ${fmt(d.ic_number)}, ${fmt(d.city)})</div>`).join("");

  const sections = SYSTEMS.filter((s) => sec[s]).map((s) => sectionHtml(sec[s], focus)).join("");
  const timeline = p.timeline.map((e) => `<li><time>${fmt(e.at)}</time><span>${sysChip(e.system)}</span><span>${esc(e.summary)}${e.line ? ` <span class="mono muted">${esc(e.line)}</span>` : ""}</span></li>`).join("");

  return `
    <div class="summary-line">
      <span>Found in <b>${ms(r.elapsed_ms)}</b> · four systems queried in parallel (slowest ${ms(slowest)}) · no LLM</span>
      <span style="flex:1"></span>${revealCtl}
    </div>
    <div class="card">
      <div class="customer">
        <div>
          <h1>${fmt(c.full_name)}</h1>
          <div class="muted" style="margin-bottom:10px">Customer ${p.customer_id}${p.crm_ids.length > 1 ? ` · CRM records ${p.crm_ids.join(", ")}` : ""} · ${fmt(c.status)}</div>
          <dl class="kv">
            ${kv("IC / passport", `<span class="mono">${fmt(c.ic_number)}</span>`)}
            ${kv("Date of birth", fmt(c.date_of_birth))}
            ${kv("Gender · nationality", `${fmt(c.gender)} · ${fmt(c.nationality)}`)}
            ${kv("Mobile (CRM)", `<span class="mono">${fmt(c.mobile_no)}</span>`)}
            ${kv("Email", fmt(c.email))}
            ${kv("Address", address)}
            ${kv("Customer since", fmt(c.customer_since))}
          </dl>
          ${others}
        </div>
        <div><div class="flags">${flags}</div></div>
      </div>
      <details><summary>Identifiers found across systems (${p.identifiers.length})</summary><div style="margin-top:6px">${ids}</div></details>
    </div>
    <div class="sections">${sections}</div>
    <div class="card" style="margin-top:14px"><h2>Combined timeline <span class="spacer"></span><span class="muted" style="text-transform:none;letter-spacing:0">${plural(p.timeline.length, "event")}</span></h2><ul class="timeline">${timeline}</ul></div>`;
}

function sectionHtml(s, focus) {
  const rows = Object.values(s.tables).reduce((n, t) => n + t.length, 0);
  const isFocus = focus.some((f) => f in s.tables);
  const subs = Object.entries(s.tables).map(([name, t]) => {
    const highlight = focus.includes(name) ? ' style="color:var(--accent)"' : "";
    return `<div class="subtable"><h3${highlight}>${esc(name.split(".")[1].replace(/_/g, " "))} <span class="muted">${t.length}</span></h3>${table(t, { wrap: ["notes"] })}</div>`;
  }).join("");
  const sql = s.queries.map((q) => `-- ${q.name}: ${q.row_count} rows, ${ms(q.elapsed_ms)}\n${q.sql}`).join("\n\n");
  return `<div class="card${isFocus ? " focus" : ""}">
    <h2>${sysChip(s.system)} <span>${esc(s.label)} system</span><span class="spacer"></span><span class="muted" style="text-transform:none;letter-spacing:0">${plural(rows, "row")} · ${ms(s.elapsed_ms)}</span></h2>
    ${subs}
    <details><summary>SQL (${s.queries.length} fixed, parameterized queries)</summary><pre>${esc(sql)}</pre></details>
  </div>`;
}

// ------------------------------------------------------------------------------ reveal
function bindReveal(root) {
  root.querySelectorAll("[data-reveal]").forEach((b) => (b.onclick = openReveal));
}

function openReveal() {
  const dlg = $("#reveal-dialog");
  $("#reveal-reason").value = "";
  dlg.returnValue = "";
  dlg.showModal();
}

async function doReveal(reason) {
  const cur = state.current;
  if (!cur) return;
  const ctx = context();
  try {
    const data = await api("/api/reveal", { ...ctx, result_id: cur.resultId, reason });
    cur.revealed = true;
    if (cur.kind === "lookup") renderLookup(cur.target, data.result, { revealed: true });
    else if (cur.kind === "ask") renderAsk(cur.target, data.result, { revealed: true });
    else if (cur.kind === "intake") renderIntake(cur.target, cur.data, data.kind === "lookup" ? { lookup: data.result } : { ask: data.result }, true);
  } catch (e) {
    alert(`Reveal failed: ${e.message}`);
  }
}

// ------------------------------------------------------------------------------ ask / intake
async function submitAsk(mode) {
  const out = $("#ask-out");
  const ctx = needTicket(out);
  if (!ctx) return;
  const text = $("#ask-text").value.trim();
  if (text.length < 5) return;
  const btn = mode === "intake" ? $("#ask-intake") : $("#ask-agent");
  out.innerHTML = `<div class="status">${mode === "intake" ? "Filing the request (identifiers are tokenized first)…" : "The agent is working (it only sees tokens and hidden values)…"}</div>`;
  try {
    if (mode === "intake") {
      const data = await busy(btn, "Working…", () => api("/api/intake", { ...ctx, text }));
      state.current = { kind: "intake", resultId: data.result_id, data, target: out };
      renderIntake(out, data, { lookup: data.lookup, ask: data.ask }, false);
    } else {
      const data = await busy(btn, "Working…", () => api("/api/ask", { ...ctx, question: text }));
      state.current = { kind: "ask", resultId: data.result_id, data: data.result, target: out };
      renderAsk(out, data.result, { resultId: data.result_id });
    }
  } catch (e) {
    out.innerHTML = `<div class="card error">${esc(e.message)}</div>`;
  }
}

function renderIntake(out, data, parts, revealed) {
  const r = data.result;
  const x = r.extracted;
  const chips = [
    `<span class="tag"><span class="muted">type</span> <b>${esc(x.request_type.replace(/_/g, " "))}</b></span>`,
    ...x.identifiers.map((i) => `<span class="tag"><span class="muted">identifier</span> <span class="mono">${esc(i)}</span></span>`),
    x.date_from || x.date_to ? `<span class="tag"><span class="muted">period</span> ${esc(x.date_from || "…")} → ${esc(x.date_to || "…")}</span>` : "",
    ...x.fields.map((f) => `<span class="tag">${esc(f)}</span>`),
  ].join("");
  const route = r.route === "lookup" ? "Lookup lane (no further LLM calls)" : r.route === "agent" ? "Agent" : "Not routed";
  out.innerHTML = `
    <div class="card">
      <h2>Filed request <span class="spacer"></span><span class="muted" style="text-transform:none;letter-spacing:0">${r.method === "llm" ? "classified by the LLM (1 call, tokens only)" : "classified by keyword rules (LLM unavailable)"}</span></h2>
      <div class="chips-row">${chips}</div>
      <div><b>Route:</b> ${esc(route)} <span class="muted">· ${esc(r.reason)}</span></div>
      <details><summary>What the LLM received</summary><pre>${esc(r.tokenized_text)}</pre></details>
    </div>
    <div id="intake-detail"></div>`;
  const detail = $("#intake-detail", out);
  if (parts.lookup) renderLookup(detail, parts.lookup, { resultId: revealed ? null : data.result_id, revealed, focus: r.focus });
  if (parts.ask) renderAsk(detail, parts.ask, { resultId: revealed ? null : data.result_id, revealed });
  bindReveal(out);
}

function renderAsk(out, d, { resultId, revealed = false } = {}) {
  const revealCtl = revealed
    ? `<span class="revealed">Revealed · logged</span>`
    : resultId && JSON.stringify([d.rows, d.answer, d.sql]).includes("***") ? `<button class="secondary" data-reveal>Reveal personal data</button>` : "";
  const tokens = Object.entries(d.tokens || {});
  const privacy = d.privacy
    ? `<div class="chips-row"><span class="badge">Privacy on</span>${tokens.length ? `<span class="muted">The model saw</span> ${tokens.map(([t, k]) => `<span class="tag mono">${esc(t)}</span><span class="muted">${esc(k)}</span>`).join(" ")}` : `<span class="muted">No identifiers in the request.</span>`}<span class="muted">· PII columns came back to it as &lt;hidden&gt;</span></div>`
    : `<div class="chips-row"><span class="badge off">Privacy off</span><span class="muted">The model saw real values.</span></div>`;
  let html = `<div class="card"><h2>Answer <span class="spacer"></span>${revealCtl}</h2>${privacy}`;
  html += d.answer ? `<div class="answer">${esc(d.answer)}</div>` : "";
  html += d.error ? `<div class="error">${esc(d.error)}</div>` : "";
  html += d.assumptions?.length ? `<div class="muted" style="margin-top:8px">Assumptions: ${d.assumptions.map(esc).join("; ")}</div>` : "";
  html += `</div>`;
  if (d.chart) html += `<div class="card"><h2>Chart</h2><div id="chart"></div></div>`;
  if (d.columns?.length) html += `<div class="card"><h2>Result · ${plural(d.row_count, "row")}${d.truncated ? " (truncated)" : ""}</h2>${gridTable(d.columns, d.rows)}</div>`;

  const modelSql = d.steps.filter((s) => s.tool === "run_sql" && typeof s.arguments === "object").map((s) => s.arguments.sql);
  const steps = d.steps.map((s) => `<li><span class="${s.ok ? "ok" : "bad"}">${s.ok ? "✓" : "✗"}</span> <b>${esc(s.tool)}</b> · ${esc(s.summary)}</li>`).join("");
  html += `<div class="card"><h2>How it was answered</h2>
    <div class="muted" style="font-size:12.5px">Schema retrieved: ${d.retrieved_tables.map(esc).join(", ")}</div>
    <ul class="steps">${steps}</ul>
    <div class="muted" style="font-size:12.5px;margin-top:6px">${d.usage.llm_calls} LLM calls · ${(d.usage.prompt_tokens + d.usage.completion_tokens).toLocaleString()} tokens · ${ms(d.latency_ms)}</div>
    ${d.sql ? `<details><summary>SQL that ran${revealed ? "" : " (identifiers masked)"}</summary><pre>${esc(d.sql)}</pre></details>` : ""}
    ${modelSql.length ? `<details><summary>SQL the model wrote (${modelSql.length})</summary><pre>${esc(modelSql.join("\n\n"))}</pre></details>` : ""}
    <details><summary>What the model saw (${d.model_view.length} messages)</summary>${modelViewHtml(d.model_view)}</details>
  </div>`;
  if (d.follow_up_questions?.length) html += `<div class="card"><h2>Follow-ups</h2>${d.follow_up_questions.map((q) => `<span class="try" data-q="${esc(q)}">${esc(q)}</span>`).join("")}</div>`;
  out.innerHTML = html;
  bindReveal(out);
  out.querySelectorAll("[data-q]").forEach((el) => (el.onclick = () => { $("#ask-text").value = el.dataset.q; submitAsk("agent"); }));
  if (d.chart && window.vegaEmbed) vegaEmbed("#chart", d.chart, { actions: false });
}

function modelViewHtml(messages) {
  return messages.map((m) => {
    let body = m.content || "";
    if (m.role === "tool") {
      try { body = JSON.stringify(JSON.parse(body), null, 1); } catch { /* keep raw */ }
    }
    const calls = (m.tool_calls || []).map((c) => {
      let args = c.function.arguments;
      try { const a = JSON.parse(args); args = a.sql || JSON.stringify(a, null, 1); } catch { /* keep raw */ }
      return `${c.function.name}:\n${args}`;
    }).join("\n\n");
    const text = [body, calls].filter(Boolean).join("\n\n");
    if (m.role === "system") return `<div class="msg"><details><summary>system prompt (${text.length.toLocaleString()} chars: schema and rules)</summary><pre>${esc(text)}</pre></details></div>`;
    return `<div class="msg ${esc(m.role)}"><div class="role">${esc(m.role)}</div><pre>${esc(text)}</pre></div>`;
  }).join("");
}

// ------------------------------------------------------------------------------ audit
async function loadAudit() {
  const out = $("#audit-out");
  const params = new URLSearchParams({ operator: $("#operator").value });
  const t = $("#audit-ticket").value.trim();
  if (t) params.set("ticket_ref", t);
  if ($("#audit-operator").value) params.set("filter_operator", $("#audit-operator").value);
  if ($("#audit-lane").value) params.set("lane", $("#audit-lane").value);
  try {
    const { events } = await api(`/api/audit?${params}`);
    if (!events.length) { out.innerHTML = `<div class="card muted">No events.</div>`; return; }
    const rows = events.map((e) => `<tr>
      <td>${fmt(e.occurred_at)}</td><td>${esc(e.operator)}</td><td class="mono">${fmt(e.ticket_ref)}</td>
      <td><span class="tag">${esc(e.lane)}</span></td><td>${esc(e.action)}</td><td class="mono">${fmt(e.identifiers)}</td>
      <td>${fmt(e.row_count)}</td><td>${e.duration_ms != null ? ms(e.duration_ms) : "—"}</td>
      <td class="wrap">${fmt(e.reason || e.detail)}${e.sql_text ? `<details><summary>SQL</summary><pre>${esc(e.sql_text)}</pre></details>` : ""}</td></tr>`).join("");
    out.innerHTML = `<div class="card"><h2>${plural(events.length, "event")}</h2><div class="scroll tall"><table><thead><tr><th>Time (UTC)</th><th>Operator</th><th>Ticket</th><th>Lane</th><th>Action</th><th>Identifiers (masked)</th><th>Rows</th><th>Time</th><th>Reason / detail</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
  } catch (e) {
    out.innerHTML = `<div class="card error">${esc(e.message)}</div>`;
  }
}

// ------------------------------------------------------------------------------ systems
async function loadSystems() {
  const out = $("#systems-out");
  try {
    const { systems } = await api("/api/systems");
    out.innerHTML = `<div class="systems">${systems.map((s) => `
      <div class="card"><h2>${sysChip(s.schema)} <span>${s.schema === "identity" ? "identity index (hub)" : `${esc(s.schema)}_db via postgres_fdw`}</span></h2>
        ${s.tables.map((t) => `<details class="tbl"><summary>${esc(t.name)} <span class="muted">· ${(t.row_count ?? 0).toLocaleString()} rows</span></summary>
          <div class="muted" style="margin:4px 0 6px">${esc(t.description)}</div>
          <div class="scroll"><table><thead><tr><th>column</th><th>type</th><th>description</th></tr></thead><tbody>
          ${t.columns.map((c) => `<tr><td class="mono">${esc(c.name)} ${c.pii ? '<span class="chip pii">PII</span>' : ""}</td><td class="muted">${esc(c.type)}</td><td class="wrap">${esc(c.description)}${c.links.length ? `<div class="muted">links: ${c.links.map(esc).join(", ")}</div>` : ""}</td></tr>`).join("")}
          </tbody></table></div></details>`).join("")}
      </div>`).join("")}</div>`;
  } catch (e) {
    out.innerHTML = `<div class="card error">${esc(e.message)}</div>`;
  }
}

async function whereIs() {
  const q = $("#where-q").value.trim();
  const out = $("#where-out");
  if (q.length < 2) return;
  try {
    const { matches } = await api(`/api/systems/search?${new URLSearchParams({ q })}`);
    const rows = matches.map((m) => `<tr><td>${sysChip(m.table.split(".")[0])}</td><td class="mono">${esc(m.table)}.<b>${esc(m.column)}</b> ${m.pii ? '<span class="chip pii">PII</span>' : ""}</td><td class="wrap">${esc(m.description)}</td><td class="muted">${m.score.toFixed(2)}</td></tr>`).join("");
    out.innerHTML = `<div class="card"><h2>Where “${esc(q)}” is stored</h2><table><thead><tr><th>System</th><th>Column</th><th>Meaning</th><th>Score</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  } catch (e) {
    out.innerHTML = `<div class="card error">${esc(e.message)}</div>`;
  }
}

// ------------------------------------------------------------------------------ start
function exampleTickets(ex) {
  const list = [];
  if (ex.sim_swap_port_out) list.push(["SIM swap request", `Hi team,\nPlease send the SIM swap history for ${ex.sim_swap_port_out} from 2026-01-01 to 2026-11-30. The customer says the line stopped working.\nThanks, Fraud desk`]);
  if (ex.port_out_unpaid) list.push(["Rejected port-out", `Dear data team,\nCustomer IC ${ex.port_out_unpaid} complains that their port-out was rejected. Please provide the billing statement and outstanding amount for the last 6 months.\nRegards, Customer Care`]);
  list.push(["Fraud pattern (agent)", "How many SIM swaps were followed by a port-out of the same number within 48 hours, per month in 2026?"]);
  list.push(["Overdue by state (agent)", "Which 5 states have the most customers with overdue invoices, and what is the total outstanding amount in each?"]);
  return list;
}

async function init() {
  window.addEventListener("hashchange", () => show(location.hash.slice(1)));
  $("#lookup-form").onsubmit = (e) => { e.preventDefault(); const v = $("#identifier").value.trim(); if (v) lookup(v); };
  $("#ask-form").onsubmit = (e) => { e.preventDefault(); submitAsk("intake"); };
  $("#ask-agent").onclick = () => submitAsk("agent");
  $("#audit-form").onsubmit = (e) => { e.preventDefault(); loadAudit(); };
  $("#where-form").onsubmit = (e) => { e.preventDefault(); whereIs(); };
  $("#ticket").addEventListener("input", () => $("#ticket").classList.remove("missing"));
  $("#reveal-dialog").addEventListener("close", () => {
    const reason = $("#reveal-reason").value.trim();
    if ($("#reveal-dialog").returnValue === "ok" && reason.length >= 8) doReveal(reason);
  });

  try {
    const meta = (state.meta = await api("/api/telco/meta"));
    $("#operator").innerHTML = meta.operators.map((o) => `<option>${esc(o)}</option>`).join("");
    $("#audit-operator").innerHTML += meta.operators.map((o) => `<option>${esc(o)}</option>`).join("");
    $("#auth-note").textContent = `${meta.auth_note} Data is synthetic; "today" is ${meta.reference_date}. LLM: ${meta.llm === "ready" ? meta.model : meta.llm}.`;
    if (!meta.privacy_mode) { $("#privacy-badge").textContent = "Privacy off"; $("#privacy-badge").classList.add("off"); }
    const ex = meta.examples || {};
    const tries = [
      ["SIM swap → port-out", ex.sim_swap_port_out], ["Port-out rejected (IC)", ex.port_out_unpaid],
      ["Account", ex.account], ["Duplicate CRM id", ex.duplicate_crm], ["Porting-style number", ex.porting_format],
    ].filter(([, v]) => v);
    $("#lookup-examples").innerHTML = "Try: " + tries.map(([label, v]) => `<button class="try" data-id="${esc(v)}" title="${esc(label)}">${esc(v)}</button>`).join("");
    document.querySelectorAll("[data-id]").forEach((b) => (b.onclick = () => { $("#identifier").value = b.dataset.id; lookup(b.dataset.id); }));
    $("#ask-examples").innerHTML = "Examples: " + exampleTickets(ex).map(([label, text], i) => `<button type="button" class="try" data-ex="${i}">${esc(label)}</button>`).join("");
    const exs = exampleTickets(ex);
    document.querySelectorAll("[data-ex]").forEach((b) => (b.onclick = () => { $("#ask-text").value = exs[Number(b.dataset.ex)][1]; }));
  } catch (e) {
    $("#auth-note").textContent = `Could not load settings: ${e.message}`;
  }
  $("#ticket").value = localStorage.getItem("qm.ticket") || "";
  const op = localStorage.getItem("qm.operator");
  if (op && [...$("#operator").options].some((o) => o.value === op)) $("#operator").value = op;
  show(location.hash.slice(1) || "lookup");
}

init();
