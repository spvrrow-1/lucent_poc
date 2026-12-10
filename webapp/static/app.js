// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Luca Knaak
// All data is written with textContent, never innerHTML.
const $ = (id) => document.getElementById(id);

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = String(text);
  if (cls) e.className = cls;
  return e;
}

let hasReport = false;

function say(text) { $("msg").textContent = text; }

async function api(path, options) {
  const res = await fetch(path, Object.assign({ credentials: "same-origin" }, options));
  const body = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== "/api/login") showLogin();
  if (!res.ok) throw new Error(body.detail || res.statusText);
  return body;
}

function post(path, data) {
  const options = { method: "POST" };
  if (data !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(data);
  }
  return api(path, options);
}

function money(v) {
  return v === null || v === undefined ? "" : Number(v).toFixed(2);
}

function reviewCell(row) {
  const td = el("td", null, "review");
  if (row.status === "missing") return td;
  if (row.review) td.appendChild(el("span", row.review.decision + " "));
  for (const decision of ["confirmed", "rejected"]) {
    const b = el("button", decision === "confirmed" ? "confirm" : "reject");
    b.addEventListener("click", async () => {
      try {
        await post("/api/review/" + row.id, { decision });
        await load();
        say(decision + ": " + row.vendor);
      } catch (e) { say(e.message); }
    });
    td.appendChild(b);
  }
  return td;
}

function render(rep) {
  hasReport = true;
  const s = rep.summary;
  const summary = $("summary");
  summary.replaceChildren();
  for (const [label, key] of [["receipts", "receipts"], ["charges", "charges"], ["found", "found"],
      ["needs review", "needs_review"], ["missing", "missing"], ["ignored", "ignored"],
      ["unmatched receipts", "unmatched_receipts"]]) {
    const d = el("div");
    d.appendChild(el("b", s[key]));
    d.appendChild(el("span", label));
    summary.appendChild(d);
  }
  const tbody = $("rows");
  tbody.replaceChildren();
  for (const r of rep.rows) {
    const tr = el("tr");
    tr.appendChild(el("td", r.status, "s-" + r.status));
    tr.appendChild(el("td", r.date));
    tr.appendChild(el("td", r.bucket));
    tr.appendChild(el("td", money(r.amount), "num"));
    tr.appendChild(el("td", r.vendor));
    tr.appendChild(el("td", r.files.join(", ")));
    tr.appendChild(el("td", r.suggested_names.join(", ")));
    tr.appendChild(el("td", r.notes));
    tr.appendChild(reviewCell(r));
    tbody.appendChild(tr);
  }
  const list = (id, items, fmt) => {
    const ul = $(id);
    ul.replaceChildren();
    for (const it of items) ul.appendChild(el("li", fmt(it)));
    if (!items.length) ul.appendChild(el("li", "none"));
  };
  list("missing", rep.missing_invoices, (r) => `${r.date}  EUR ${money(r.amount)}  ${r.descriptor}`);
  list("unmatched", rep.unmatched_receipts, (r) => `${r.file}  ${r.vendor}  ${money(r.amount)}  ${r.date}`);
  list("ignored", rep.ignored, (r) => `${r.date}  EUR ${money(r.amount)}  ${r.descriptor}  (${r.reason})`);
}

async function load() {
  try { render(await api("/api/report")); }
  catch (e) { say(e.message); }
}

async function upload(input, path) {
  if (!input.files.length) return;
  const form = new FormData();
  form.append("file", input.files[0]);
  try { const r = await api(path, { method: "POST", body: form }); say("stored " + r.stored); }
  catch (e) { say(e.message); }
  input.value = "";
}

async function runPass() {
  say("running...");
  try { render(await post("/api/run")); say("done"); }
  catch (e) { say(e.message); }
}

function showLogin() {
  $("app").hidden = true;
  $("logout").hidden = true;
  $("login").hidden = false;
  $("token").focus();
}

async function start() {
  try {
    const st = await api("/api/session");
    if (st.auth_required && !st.authenticated) { showLogin(); return; }
    $("login").hidden = true;
    $("app").hidden = false;
    $("logout").hidden = !st.auth_required;
    const h = await api("/api/health");
    $("mode").textContent = "extraction: " + h.extraction;
    $("crypt").textContent = "encryption at rest: " + (h.encryption ? "on" : "off");
    await load();
  } catch (e) { say(e.message); }
}

$("login").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await post("/api/login", { token: $("token").value });
    $("token").value = "";
    say("");
    start();
  } catch (err) { say(err.message); $("app").hidden = true; }
});
$("logout").addEventListener("click", async () => {
  try { await post("/api/logout"); } catch (e) { /* signed out either way */ }
  showLogin();
});
$("demo").addEventListener("click", async () => {
  try {
    const r = await post("/api/demo");
    say(r.copied + " demo files copied");
    await runPass();
  } catch (e) { say(e.message); }
});
$("run").addEventListener("click", runPass);
$("export").addEventListener("click", (e) => {
  if (!hasReport) { e.preventDefault(); say("Run a reconciliation first."); }
});
$("receipt").addEventListener("change", (e) => upload(e.target, "/api/receipts"));
$("statement").addEventListener("change", (e) => upload(e.target, "/api/statements"));

start();
