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

async function api(path, options) {
  const res = await fetch(path, options);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || res.statusText);
  return body;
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
      await api("/api/review/" + row.id, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      });
      load();
    });
    td.appendChild(b);
  }
  return td;
}

function render(rep) {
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
  try { render(await api("/api/report")); $("msg").textContent = ""; }
  catch (e) { $("msg").textContent = e.message; }
}

async function upload(input, path) {
  if (!input.files.length) return;
  const form = new FormData();
  form.append("file", input.files[0]);
  try { const r = await api(path, { method: "POST", body: form }); $("msg").textContent = "stored " + r.stored; }
  catch (e) { $("msg").textContent = e.message; }
  input.value = "";
}

$("run").addEventListener("click", async () => {
  $("msg").textContent = "running...";
  try { render(await api("/api/run", { method: "POST" })); $("msg").textContent = "done"; }
  catch (e) { $("msg").textContent = e.message; }
});
$("receipt").addEventListener("change", (e) => upload(e.target, "/api/receipts"));
$("statement").addEventListener("change", (e) => upload(e.target, "/api/statements"));

api("/api/health").then((h) => { $("mode").textContent = "extraction: " + h.extraction; });
load();
