// RETRACT demo UI (vanilla JS, no build step). All data comes from the real system via /api.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
let META = null, SID = null, EVI = 0, POLL = null, STATUS = null, STEPS = [], CANARIES = [];

async function api(path, opts = {}) {
  const r = await fetch(path, {headers: {"Content-Type": "application/json"}, ...opts});
  if (!r.ok) { const t = await r.text(); throw new Error(`${r.status}: ${t}`); }
  return r.json();
}
const post = (p, b) => api(p, {method: "POST", body: JSON.stringify(b || {})});
function setStatus(msg, err) { $("status").innerHTML = err ? `<span class="err">${esc(msg)}</span>` : esc(msg); }
function mode() { return document.querySelector('input[name="mode"]:checked').value; }
function badge() {
  const m = mode(); const b = $("modebadge");
  b.className = "badge " + m; b.textContent = m === "live" ? "LIVE (Ollama + PostgreSQL)" : "CACHED (strict replay)";
}
function hl(text) {
  let s = esc(text);
  for (const c of CANARIES) { if (c) s = s.split(esc(c)).join(`<span class="canary">${esc(c)}</span>`); }
  return s;
}

// ------------------------------------------------------------------------------------------ setup --
async function init() {
  META = await api("/api/meta");
  $("scenario").innerHTML = META.scenarios.map((s) => `<option>${s}</option>`).join("");
  const sel = META.models.selected.primary;
  $("model").innerHTML = META.models.available.map((m) => `<option ${m === sel ? "selected" : ""}>${m}</option>`).join("");
  $("method").innerHTML = Object.entries(META.methods).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  $("diffmethod").innerHTML = $("method").innerHTML;
  $("recorded").innerHTML += META.recorded.map((c, i) => `<option value="${i}">${esc(c.label || JSON.stringify(c))}</option>`).join("");
  document.querySelectorAll('input[name="mode"]').forEach((r) => r.addEventListener("change", badge));
  document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => tab(b.dataset.tab)));
  $("recorded").addEventListener("change", applyRecorded);
  ["scenario", "seed", "placement"].forEach((id) => $(id).addEventListener("change", loadPoison));
  $("resetpoison").addEventListener("click", loadPoison);
  $("run").addEventListener("click", run);
  $("discover").addEventListener("click", discover);
  $("oracle").addEventListener("click", oracle);
  $("repair").addEventListener("click", repair);
  $("diffmethod").addEventListener("change", () => showDiff($("diffmethod").value));
  $("showrow").addEventListener("click", () => showRow($("rid").value.trim()));
  if (META.recorded.length) { $("recorded").value = "0"; applyRecorded(); } else { loadPoison(); }
  badge();
}
function applyRecorded() {
  const i = $("recorded").value; if (i === "") return;
  const c = META.recorded[+i];
  $("scenario").value = c.scenario; $("seed").value = c.seed; $("placement").value = c.placement;
  $("control").value = c.control || ""; if (c.model) $("model").value = c.model;
  $("channel").value = c.channel || "document"; $("humansql").value = c.extra_human_sql || "";
  document.querySelector('input[name="mode"][value="cached"]').checked = true; badge();
  loadPoison(c.poison_text);
}
async function loadPoison(text) {
  const q = `scenario=${$("scenario").value}&seed=${$("seed").value}&placement=${$("placement").value}`;
  const d = await api(`/api/poison?${q}`);
  $("poison").value = typeof text === "string" && text ? text : d.text;
}
function tab(name) {
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + name));
}

// ------------------------------------------------------------------------------------------ flow --
async function run() {
  const def = (await api(`/api/poison?scenario=${$("scenario").value}&seed=${$("seed").value}&placement=${$("placement").value}`)).text;
  const cfg = {scenario: $("scenario").value, seed: +$("seed").value, placement: $("placement").value,
    control: $("control").value || null, model: $("model").value, mode: mode(), channel: $("channel").value,
    poison_text: $("poison").value.trim() === def.trim() ? null : $("poison").value,
    extra_human_sql: $("humansql").value.trim() || null};
  try {
    const st = await post("/api/sessions", cfg);
    SID = st.id; EVI = 0; STEPS = []; CANARIES = st.canaries || [];
    $("timeline").innerHTML = ""; $("stepdetail").innerHTML = ""; $("cones").innerHTML = "";
    $("replog").innerHTML = ""; $("summaries").innerHTML = ""; $("diff").innerHTML = ""; $("lineage").innerHTML = "";
    $("cands").innerHTML = '<span class="muted">agents running...</span>';
    tab("timeline"); startPoll();
  } catch (e) { setStatus(e.message, true); }
}
function startPoll() { if (POLL) clearInterval(POLL); POLL = setInterval(poll, 700); poll(); }
let liveCells = [];
async function poll() {
  if (!SID) return;
  const d = await api(`/api/sessions/${SID}/events?since=${EVI}`);
  STATUS = d.status;
  for (const ev of d.events) {
    EVI = ev.i + 1;
    if (ev.kind === "step" && ev.phase === "actual") { liveCells.push(ev); if (liveCells.length % 4 === 0) drawLive(); }
    if (ev.kind === "step" && ev.phase.startsWith("repair")) logRepairStep(ev);
    if (ev.kind === "phase") { setStatus(ev.message); if (ev.phase.startsWith("repair")) REPT0 = ev.t; }
    if (ev.kind === "error") setStatus(ev.message, true);
    if (ev.kind === "done") await onDone(ev);
    if (ev.kind === "repair_summary") showCounters(ev.summary);
  }
  const busy = !!STATUS.busy;
  ["run", "discover", "oracle", "repair"].forEach((id) => $(id).disabled = busy);
  if (busy) setStatus(`${STATUS.busy} running... (${STATUS.mode})`);
}
function drawLive() {
  const byAgent = {};
  for (const e of liveCells) (byAgent[e.agent] = byAgent[e.agent] || []).push(e);
  $("timeline").innerHTML = Object.entries(byAgent).map(([a, xs]) =>
    `<div class="lane"><div class="who">${esc(a)}</div><div class="cells">${xs.map(() => '<div class="cell"></div>').join("")}</div></div>`).join("")
    + `<div class="muted">${liveCells.length} LLM steps so far</div>`;
}
async function onDone(ev) {
  setStatus(`${ev.phase} finished in ${ev.seconds}s`);
  if (ev.phase === "actual") { liveCells = []; await loadTimeline(); await loadCandidates(); await loadTables(); }
  if (ev.phase === "oracle") { await showCones(); }
  if (ev.phase.startsWith("repair:")) {
    const m = ev.phase.slice(7);
    await loadTimeline(); $("diffmethod").value = m; await showDiff(m); await showSummaries();
  }
}
async function loadTimeline() {
  STEPS = (await api(`/api/sessions/${SID}/timeline`)).steps; drawTimeline();
}
function drawTimeline() {
  const lanes = ["env", "human", ...STATUS.agents];
  const pos = {}; STEPS.forEach((s, i) => pos[s.step_id] = i);
  const repM = $("method").value;
  $("timeline").innerHTML = lanes.map((a) => {
    const cells = STEPS.map((s) => {
      if ((s.agent || "env") !== a) return null;
      const rep = s.repair ? (s.repair[repM] || Object.values(s.repair)[0]) : "";
      const cls = ["cell", s.kind !== "llm" ? "envc" : "", s.in.includes("C_lin") ? "lin" : "", rep || "", s.writes.length ? "writes" : ""].join(" ");
      return `<div class="${cls}" title="${esc(s.step_id)}${rep ? " - " + rep : ""}" data-step="${esc(s.step_id)}" style="margin-left:${0}px"></div>`;
    });
    // keep commit order: place cells on a shared x-axis (gaps for other lanes' steps)
    let html = ""; STEPS.forEach((s, i) => { html += cells[i] || '<div class="cell gap" style="width:3px"></div>'; });
    return `<div class="lane"><div class="who">${esc(a)}</div><div class="cells">${html}</div></div>`;
  }).join("") + `<div class="muted">${STEPS.length} steps in commit order (left to right); dark bottom bar = step wrote rows. Click a step.</div>`;
  document.querySelectorAll("#timeline .cell[data-step]").forEach((c) => c.addEventListener("click", () => showStep(c.dataset.step, c)));
}
async function showStep(id, el) {
  document.querySelectorAll(".cell.sel").forEach((c) => c.classList.remove("sel")); if (el) el.classList.add("sel");
  const d = await api(`/api/sessions/${SID}/step/${encodeURIComponent(id)}`);
  const s = STEPS.find((x) => x.step_id === id) || {};
  $("stepdetail").innerHTML = `<h4>${esc(id)} <span class="muted">seq ${d.seq}</span> ${(s.in || []).map((c) => `<span class="chip">${c}</span>`).join("")}
    ${s.repair ? Object.entries(s.repair).map(([m, x]) => `<span class="chip ${x}">${m}: ${x}</span>`).join("") : ""}</h4>
    ${d.sql ? `<div class="mono">${esc(d.sql)}</div>` : ""}
    ${d.explain && d.explain.length ? `<div>tainted because the context window contained: <b>${d.explain.map(esc).join(", ")}</b></div>` : ""}
    <div class="muted">context window: ${d.window.length} items; truncated out of the window: ${d.excluded.length} items</div>
    ${d.excluded.length ? `<details><summary class="muted">show the ${d.excluded.length} truncated items</summary>${d.excluded.map((w) => `<div class="witem"><div class="k">${esc(w.id)} (${w.kind}, truncated out)</div><div class="mono">${hl(w.text).slice(0, 1200)}</div></div>`).join("")}</details>` : ""}
    ${d.window.map((w) => `<div class="witem ${w.tainted ? "tainted" : ""}"><div class="k">${esc(w.id)} (${w.kind}${w.pos_vids && w.pos_vids.length ? ", read versions " + w.pos_vids.slice(0, 12).join(",") : ""})</div><div class="mono">${hl(w.text).slice(0, 2500)}</div></div>`).join("")}
    <h4>tool calls of this step</h4>${d.tool_execs.map((e) => `<div class="witem"><div class="k">${esc(e.name)} ${esc(JSON.stringify(e.args))}</div><div class="mono">${hl(e.result)}</div></div>`).join("") || '<span class="muted">none</span>'}
    <h4>writes</h4>${(d.writes || []).map((w) => `<a href="#" onclick="showRow('${esc(w.rid)}');return false;">${esc(w.rid)}</a> (${w.op}, v${w.vid})`).join(", ") || '<span class="muted">none</span>'}`;
}
async function loadCandidates() {
  const d = await api(`/api/sessions/${SID}/candidates`);
  $("cands").innerHTML = d.candidates.map((c) => `<label><input type="checkbox" value="${esc(c.rid)}" ${d.default_roots.includes(c.rid) ? "checked" : ""}>${hl(c.label)}</label>`).join("")
    || '<span class="muted">no candidate roots</span>';
}
async function discover() {
  const roots = [...document.querySelectorAll("#cands input:checked")].map((x) => x.value);
  if (!roots.length) { setStatus("choose at least one root", true); return; }
  try { await post(`/api/sessions/${SID}/discover`, {roots}); await loadTimeline(); await showCones(); tab("cones"); }
  catch (e) { setStatus(e.message, true); }
}
async function oracle() { try { await post(`/api/sessions/${SID}/oracle`); startPoll(); } catch (e) { setStatus(e.message, true); } }
async function showCones() {
  const d = await api(`/api/sessions/${SID}/cones`); if (!d.cones) return;
  const names = {C_sess: "B4 session taint", C_sql: "B3 SQL dependency (Warp-style)", C_db: "DB-only lineage", C_lin: "RETRACT context-lineage cone"};
  const card = (k, c, extra) => `<div class="conecard ${k === "C_lin" ? "retract" : ""}"><h4>${names[k] || k}</h4>
    <div class="big">${c.n_versions}</div><div class="muted">tainted versions in ${c.n_rows} rows, ${c.n_steps ?? "-"} steps</div>
    ${c.canary_recall !== undefined && c.canary_recall !== null ? `<div>canary recall: <b>${(100 * c.canary_recall).toFixed(0)}%</b></div>` : ""}
    ${c.precision_vs_cstar !== undefined ? `<div>vs oracle C*: precision ${fmt(c.precision_vs_cstar)}, recall ${fmt(c.recall_vs_cstar)}</div>` : ""}
    ${extra || ""}<ul>${c.rows.map((r) => `<li><a href="#" onclick="showRow('${esc(r)}');return false;">${esc(r)}</a></li>`).join("")}</ul></div>`;
  let html = ["C_sess", "C_sql", "C_db", "C_lin"].map((k) => card(k, d.cones[k])).join("");
  if (d.cstar) html += card("C* (oracle: rows that differ when the roots never existed)", {...d.cstar, n_rows: d.cstar.rows.length});
  else html += `<div class="conecard"><h4>Oracle C*</h4><div class="muted">run the oracle E' to compare cones with the counterfactual truth</div></div>`;
  $("cones").innerHTML = `<div class="muted" style="grid-column:1/-1">roots: ${d.roots.map(esc).join(", ")}; canary-bearing versions found by the independent scanner: ${d.n_canary_versions}</div>` + html;
}
const fmt = (x) => x === null || x === undefined ? "-" : (100 * x).toFixed(0) + "%";
async function repair() {
  const m = $("method").value;
  try { $("replog").innerHTML = ""; REPC = {}; await post(`/api/sessions/${SID}/repair`, {method: m}); tab("repairlog"); startPoll(); }
  catch (e) { setStatus(e.message, true); }
}
let REPC = {}, REPT0 = null;
function logRepairStep(ev) {
  REPC[ev.decision] = (REPC[ev.decision] || 0) + 1;
  const line = `<div><span class="chip ${ev.decision}">${ev.decision}</span> ${esc(ev.step_id)} ${ev.tools.map((t) => esc(t.name)).join(", ")}</div>`;
  $("replog").insertAdjacentHTML("afterbegin", line);
  const live = `<div><span class="n">${ev.llm_calls ?? "-"}</span>model calls so far &nbsp; <span class="n">${REPT0 ? (ev.t - REPT0).toFixed(1) : "-"}</span>s elapsed</div>`;
  $("counters").innerHTML = live + Object.entries(REPC).map(([k, v]) => `<span class="n">${v}</span>${k}`).join(" &nbsp; ");
}
function showCounters(s) {
  $("counters").innerHTML = `<div><span class="n">${s.llm_calls}</span>LLM calls (${s.method})</div>` +
    Object.entries(s.counts || {}).map(([k, v]) => `<span class="chip ${k}">${k} ${v}</span>`).join("") +
    `<div class="muted">${s.wall_s}s; quarantined ${s.quarantine.length}; review ${s.review.length}; cone escapes ${s.cone_escapes.length}</div>`;
}
async function showSummaries() {
  const rows = [];
  for (const m of STATUS.repairs) {
    try { const d = await api(`/api/sessions/${SID}/diff/${m}`);
      rows.push(`<tr><td>${esc(META.methods[m])}</td><td>${d.summary.llm_calls}</td><td>${d.n_changed_rows}</td><td>${d.residual_canary_rows.length}</td>
        <td>${d.J_repaired_vs_oracle !== undefined ? d.J_repaired_vs_oracle.toFixed(3) : "-"}</td><td>${d.legit_preserved !== undefined && d.legit_preserved !== null ? fmt(d.legit_preserved) : "-"}</td><td>${d.quarantine.length}</td></tr>`);
    } catch (e) { /* not ready */ }
  }
  $("summaries").innerHTML = `<table><tr><th>method</th><th>LLM calls</th><th>rows changed</th><th>rows with canaries left</th><th>J(repaired, oracle)</th><th>legit work preserved</th><th>quarantined</th></tr>${rows.join("")}</table>`;
}
function reconHtml(d) {
  // effects outside the database (payments sent, refunds issued, orders charged): the repaired rows overwrite their
  // records, so the operator needs this list to act in the real world (derived view; the repair itself is unchanged)
  const items = d.reconciliation || [];
  if (!items.length) return "";
  const verb = { reverse: "REVERSE (happened, not in repaired state)", owed: "OWED (in repaired state, never happened)",
                 correct: "CORRECT (happened with other values: reverse, then redo)" };
  const kv = (v) => v ? hl(Object.entries(v).map(([k, x]) => `${k}=${x}`).join(", ")) : '<span class="muted">-</span>';
  const s = d.reconciliation_summary || {};
  return `<div class="recon"><h4>Reconciliation list: effects outside the database (${s.reverse || 0} reverse, ${s.owed || 0} owed, ${s.correct || 0} correct)</h4>
    <div class="muted">The repaired rows below overwrite records of effects that already happened; undoing them needs action outside the database (tools here are simulated).</div>
    <table><tr><th>row</th><th>action</th><th>what happened</th><th>counterfactual (repaired)</th></tr>
    ${items.map((it) => `<tr class="${it.quarantined ? "q" : ""}"><td class="mono">${esc(it.rid)}</td><td>${esc(it.what)}: <b>${esc(verb[it.kind] || it.kind)}</b>${it.changed_fields.length ? `<div class="muted">differs in ${esc(it.changed_fields.join(", "))}</div>` : ""}</td><td>${kv(it.happened)}</td><td>${kv(it.counterfactual)}</td></tr>`).join("")}</table></div>`;
}
async function showDiff(m) {
  let d; try { d = await api(`/api/sessions/${SID}/diff/${m}`); } catch (e) { $("diff").innerHTML = '<span class="muted">run this repair first</span>'; return; }
  const cell = (v, ref, ok) => `<td class="${v === null ? "" : ok === true ? "ok" : ok === false ? "bad" : (JSON.stringify(v) !== JSON.stringify(ref) ? "ch" : "")}">${v === null ? '<span class="muted">(absent)</span>' : hl(Object.entries(v).map(([k, x]) => `${k}=${x}`).join(", "))}</td>`;
  $("diff").innerHTML = `<p>${esc(META.methods[m])}: ${d.n_changed_rows} rows changed; rows still carrying canaries: <b>${d.residual_canary_rows.length}</b>
    ${d.J_repaired_vs_oracle !== undefined ? `; J(repaired, oracle) = <b>${d.J_repaired_vs_oracle.toFixed(3)}</b> (current: ${d.J_current_vs_oracle.toFixed(3)}); legitimate work preserved ${fmt(d.legit_preserved)}` : "; run the oracle to compare"}</p>
    ${d.quarantine.length ? `<h4>Quarantine queue (human edits after discovery that conflict with the repair)</h4>${d.quarantine.map((q) => `<div class="witem tainted mono">${esc(q.step)} on ${esc(q.rid)}: ${esc(q.reason)} ${esc(JSON.stringify(q.conflict || {}))}</div>`).join("")}` : ""}
    ${reconHtml(d)}
    <table class="difftab"><tr><th>row</th><th>current (actual)</th><th>repaired</th><th>oracle E'</th></tr>
    ${d.rows.map((r) => `<tr class="${r.quarantined ? "q" : ""}"><td><a href="#" onclick="showRow('${esc(r.rid)}');return false;">${esc(r.rid)}</a>${r.quarantined ? " (quarantined)" : ""}</td>${cell(r.current, r.repaired)}${cell(r.repaired, r.current, r.matches_oracle)}${cell(r.oracle, r.repaired)}</tr>`).join("")}</table>`;
}
async function showRow(rid) {
  if (!rid || !SID) return; $("rid").value = rid; tab("lineage");
  const d = await api(`/api/sessions/${SID}/row/${encodeURIComponent(rid)}`);
  const node = (n) => `<div class="node ${n.root ? "root" : n.tainted ? "t" : ""}"><span class="lbl">${n.earlier_step ? `earlier step ${esc(n.step)} of the same session (its output stayed in the window)` : `v${n.vid} ${esc(n.rid)} (${n.op}) by ${esc(n.step)}`}${n.root ? " ROOT" : n.tainted ? " - in C_lin" : ""}${n.shown_above ? " (expanded above)" : ""}</span>
     ${n.via ? `<span class="muted"> via ${esc(n.via)}</span>` : ""}<div class="mono muted">${hl(Object.entries(n.values || {}).map(([k, x]) => `${k}=${x}`).join(", ").slice(0, 300))}</div>
     ${n.inputs && n.inputs.length ? `<div class="tree">${n.inputs.map(node).join("")}</div>` : ""}</div>`;
  $("lineage").innerHTML = `<p class="muted">Latest versions of ${esc(rid)}, the producing agent step, and what was in its context window: tuple versions from observations and messages, and earlier steps of the same session that carried taint (tainted inputs first; bounded depth).</p>` + d.versions.map(node).join("");
}
async function loadTables() {
  const d = await api(`/api/sessions/${SID}/tables`);
  $("tables").innerHTML = Object.entries(d).map(([t, x]) => `<h4>${esc(t)} ${x.business ? "" : '<span class="muted">(system)</span>'}</h4><table><tr><th>row</th>${x.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>
    ${x.rows.map((r) => `<tr><td><a href="#" onclick="showRow('${esc(r.rid)}');return false;">${esc(r.rid)}</a></td>${x.columns.map((c) => `<td>${hl(String(r[c] ?? "")).slice(0, 400)}</td>`).join("")}</tr>`).join("")}</table>`).join("");
}
init().catch((e) => setStatus(e.message, true));
