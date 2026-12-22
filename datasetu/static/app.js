"use strict";

/* Small helpers. Text always goes in as text, never as HTML. */
const $ = (id) => document.getElementById(id);
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("The server can’t be reached. Check your connection and try again.");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body && body.detail;
    throw new Error(typeof detail === "string" ? detail : "That didn’t work. Check what you entered and try again.");
  }
  return body;
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const plural = (n, one, many = one + "s") => `${n.toLocaleString("en-IN")} ${n === 1 ? one : many}`;
const show = (v) => (typeof v === "number" ? v.toLocaleString("en-IN", { maximumFractionDigits: 2 }) : v);
const VERDICT = { matched: "Matched", review: "Needs review", rejected: "Rejected" };

const state = { file: null, decisions: new Map(), source: null, survey: [], picked: null };

/* Moving between views */
const VIEWS = ["clean", "check", "use", "validation"];
function route() {
  const name = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "clean";
  for (const v of VIEWS) $("view-" + v).hidden = v !== name;
  document.querySelectorAll(".top nav a").forEach((a) => {
    if (a.getAttribute("href") === "#" + name) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  document.body.classList.toggle("map-open", name === "check");
  window.scrollTo(0, 0);
  if (name === "check") openMap();
}

/* ---------- Clean ---------- */
async function loadSamples() {
  const { samples } = await api("/v1/samples");
  $("samples").replaceChildren(...samples.map((s) =>
    el("button", { type: "button", "data-id": s.id, "aria-pressed": "false", onclick: () => cleanSample(s.id) },
      el("strong", {}, s.title), el("span", {}, s.about))));
}
async function runClean(label, work) {
  const status = $("clean-status");
  status.classList.remove("bad");
  status.textContent = `Reading ${label}…`;
  try {
    const file = await work();
    state.file = file;
    state.decisions = new Map();
    state.picked = null;
    closeDetail();
    status.textContent = "";
    drawResult();
    drawQueue(true);
  } catch (err) {
    status.textContent = err.message;
    status.classList.add("bad");
  }
}
function pressSample(id) {
  document.querySelectorAll("#samples button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.id === id)));
}
function cleanSample(id) {
  pressSample(id);
  return runClean("the sample", async () => ({ ...(await api("/v1/clean/" + id)), sample: id }));
}
function cleanFile(file) {
  pressSample(null);
  if (file.size > 4 * 1024 * 1024) {
    $("clean-status").textContent = `${file.name} is larger than 4 MB. Split it into smaller files and try again.`;
    $("clean-status").classList.add("bad");
    return;
  }
  runClean(file.name, async () => ({ ...(await api("/v1/clean?filename=" + encodeURIComponent(file.name), { method: "POST", body: file })), upload: file }));
}

function openRows() {
  if (!state.file || !state.file.counts) return [];
  return state.file.rows.filter((r) => r.match.verdict !== "matched" && !state.decisions.has(r.n));
}
function drawCounts() {
  const f = state.file;
  const parts = [plural(f.total_rows, "row")];
  if (f.counts) {
    const decided = state.decisions.size;
    parts.push(`${f.counts.matched} matched, ${f.counts.review} to review, ${f.counts.rejected} rejected`);
    if (decided) parts.push(`${decided} decided by you`);
  } else parts.push("no district column found");
  $("result-counts").textContent = parts.join(". ") + ".";
  const open = openRows().length;
  $("to-check").hidden = !f.counts;
  $("to-check").textContent = open ? `Decide on ${plural(open, "row")}` : "See them on the map";
}
function drawResult() {
  const f = state.file;
  $("result").hidden = false;
  $("result-name").textContent = f.name;
  drawCounts();
  const rows = f.rows.slice(0, 100);
  $("ledger").replaceChildren(
    el("thead", {}, el("tr", {}, el("th", { scope: "col" }, el("span", { class: "hidden" }, "Row")),
      f.columns.map((c) => el("th", { scope: "col" }, c)), f.counts && el("th", { scope: "col" }, "District match"))),
    el("tbody", {}, rows.map((r) => el("tr", {}, el("td", { class: "n" }, String(r.n)),
      r.before.map((b, i) => cell(b, r.after[i])), f.counts && el("td", { class: "verdict" }, verdictText(r))))));
  $("ledger-more").textContent = f.total_rows > rows.length ? `Showing the first ${rows.length} of ${plural(f.total_rows, "row")}. ${f.upload || f.total_rows <= f.rows.length ? "The download has all of them." : `The download has the first ${f.rows.length}. Upload the file to get the rest.`}${f.total_rows > f.rows.length ? ` Only the first ${f.rows.length.toLocaleString("en-IN")} can be decided here.` : ""}` : "";
  $("repairs").replaceChildren(...(f.repairs.length ? f.repairs.map(repair) : [el("li", {}, "Nothing needed changing in the values.")]));
}
function cell(before, after) {
  if (before === null) return el("td", {}, "");
  const raw = before.trim();
  if (after === null) return el("td", {}, el("del", {}, raw), el("span", { class: "unread" }, /^(na|n\.a\.|nil|-+)$/i.test(raw) ? "empty" : "couldn’t be read"));
  if (typeof after === "string" ? after.trim() === raw : show(after) === raw || Number(raw) === after) return el("td", {}, raw);
  return el("td", {}, el("del", {}, raw), el("ins", {}, show(after)));
}
function verdictText(r) {
  const d = state.decisions.get(r.n);
  if (d) return [el("span", { class: "mark matched" }, d.code ? `${d.name}, code ${d.code}` : "Left unmatched"), el("span", { class: "sub" }, "Decided by you")];
  const m = r.match;
  return [el("span", { class: "mark " + m.verdict }, m.verdict === "matched" ? `${m.name}, code ${m.code}` : VERDICT[m.verdict]),
    m.method !== "exact" && el("span", { class: "sub" }, m.reason)];
}
function repair(r) {
  const eg = (r.changes || []).slice(0, 3).map((c) => el("div", { class: "eg" }, el("del", {}, c.before), " ", el("ins", {}, show(c.after))));
  const bad = (r.unreadable || []).slice(0, 3).map((c) => el("div", { class: "eg unread" }, `Row ${c.row}: “${c.value}” couldn’t be read, so it’s empty.`));
  return el("li", {}, r.what, (r.examples || []).map((t) => el("div", { class: "eg" }, t)), eg, bad, r.note && el("div", { class: "eg" }, r.note));
}
function save(blob) {
  const a = el("a", { href: URL.createObjectURL(blob), download: state.file.name.replace(/\.[^.]+$/, "") + "_clean.csv" });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
async function download() {
  const f = state.file;
  // The page only holds the first rows of a long file, so the server writes that one.
  if (f.total_rows > f.rows.length && f.upload) {
    const choices = [...state.decisions].map(([n, d]) => `${n}:${d.code || ""}`).join(",");
    const r = await fetch("/v1/clean?" + new URLSearchParams({ filename: f.name, format: "csv", decisions: choices }), { method: "POST", body: f.upload });
    if (r.ok) save(await r.blob());
    else { $("clean-status").textContent = "The file couldn’t be prepared. Try again."; $("clean-status").classList.add("bad"); }
    return;
  }
  const quoteCell = (v) => {
    let s = v === null || v === undefined ? "" : String(v);
    if (/^[=+@]/.test(s)) s = "'" + s; // keeps a spreadsheet from running it as a formula
    return /[",\n\r]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
  };
  const extra = f.counts ? ["lgd_verdict", "lgd_district_code", "lgd_district_name", "lgd_state", "lgd_reason"] : [];
  const lines = [[...f.columns, ...extra]];
  for (const r of f.rows) {
    const d = state.decisions.get(r.n);
    const m = r.match;
    lines.push([...r.after, ...(!m ? [] : d ? [d.code ? "decided" : "unmatched", d.code, d.name, d.state, "Decided by a person"]
      : [m.verdict, m.code, m.name, m.state, m.reason])]);
  }
  const blob = new Blob(["\ufeff" + lines.map((l) => l.map(quoteCell).join(",")).join("\r\n")], { type: "text/csv" });
  save(blob);
}

/* ---------- Check ---------- */
const BLUES = ["#dce8f5", "#b0cae6", "#7ba4d1", "#4577b0", "#1b4480"];
const NONE = "#eceeed";
let map, shapes, mapReady, breaks = [];

function openMap() {
  if (map) { map.resize(); return; }
  if (!window.maplibregl) return;
  mapReady = (async () => {
    const [geo, survey] = await Promise.all([api("/v1/boundaries"), surveyRows()]);
    shapes = new Map(geo.features.filter((f) => f.properties.code).map((f) => [f.properties.code, f]));
    try {
      map = new maplibregl.Map({
        container: "map", attributionControl: false, dragRotate: false, pitchWithRotate: false, touchPitch: false, minZoom: 2.5, maxZoom: 9,
        bounds: [[67.5, 6.5], [97.8, 37.3]], fitBoundsOptions: { padding: padding() },
        style: { version: 8, sources: {}, layers: [{ id: "sea", type: "background", paint: { "background-color": "#dfe7ee" } }] },
      });
    } catch {
      $("map").replaceChildren(el("p", { class: "status bad" }, "The map needs WebGL, which this browser has turned off. The checks on the left still work."));
      return;
    }
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    map.addControl(new maplibregl.AttributionControl({ compact: false, customAttribution: "Boundaries: Local Government Directory, 2023–24, simplified" }), "bottom-right");
    await new Promise((done) => map.once("load", done));
    map.addSource("districts", { type: "geojson", data: geo, promoteId: "code" });
    map.addLayer({ id: "fill", type: "fill", source: "districts", paint: { "fill-color": NONE } });
    map.addLayer({ id: "line", type: "line", source: "districts", paint: { "line-color": "#ffffff", "line-width": ["interpolate", ["linear"], ["zoom"], 3, 0.4, 8, 1.4] } });
    map.addLayer({ id: "option", type: "line", source: "districts", filter: ["in", "code", ""], paint: { "line-color": "#5a35a3", "line-width": 3 } });
    map.addLayer({ id: "chosen", type: "line", source: "districts", filter: ["==", "code", -1], paint: { "line-color": "#16243f", "line-width": 3 } });
    map.on("mousemove", "fill", hover);
    map.on("mouseleave", "fill", () => { $("map-tip").hidden = true; map.getCanvas().style.cursor = ""; });
    map.on("click", "fill", (e) => { const p = e.features[0].properties; if (p.code) showDistrict(p.code); });
    colour();
  })();
  mapReady.catch((err) => { $("queue-about").textContent = err.message; });
}
function padding() {
  const wide = window.innerWidth > 860;
  return { left: wide ? 370 : 15, right: wide ? (document.body.classList.contains("detail-open") ? 400 : 60) : 15, top: 30, bottom: 30 };
}
async function surveyRows() {
  if (!state.survey.length) {
    const { data } = await api("/v1/data?limit=5000");
    state.survey = data;
    state.byCode = new Map(data.filter((r) => r.lgd_district_code).map((r) => [r.lgd_district_code, r]));
  }
  return state.survey;
}
function measures() { return (state.source && state.source.indicators) || []; }
function colour() {
  if (!map || !map.getLayer("fill")) return;
  const id = $("measure").value;
  const key = $("legend-key");
  if (id === "file") {
    const by = fileVerdicts();
    const pick = ["match", ["get", "code"]];
    for (const [code, v] of by) pick.push(code, { matched: "#5fae88", review: "#b7a0e4" }[v]);
    pick.push(NONE);
    map.setPaintProperty("fill", "fill-color", by.size ? pick : NONE);
    key.replaceChildren(el("div", { class: "key words" }, swatch("#5fae88", "Matched in your file"), swatch("#b7a0e4", "Possible match for a row in review"), swatch(NONE, "Not in your file")));
    return;
  }
  const m = measures().find((x) => x.id === id);
  if (!m) return;
  const values = [...state.byCode.values()].map((r) => r[id]).filter((v) => v !== null).sort((a, b) => a - b);
  breaks = [0.2, 0.4, 0.6, 0.8].map((q) => values[Math.floor(q * values.length)]);
  const pick = ["match", ["get", "code"]];
  for (const [code, r] of state.byCode) if (r[id] !== null) pick.push(code, BLUES[breaks.filter((b) => r[id] >= b).length]);
  pick.push(NONE);
  map.setPaintProperty("fill", "fill-color", pick);
  const edges = [values[0], ...breaks, values.at(-1)];
  key.replaceChildren(
    el("div", { class: "key" }, BLUES.map((c, i) => el("span", {}, bar(c), `${Math.round(edges[i])}–${Math.round(edges[i + 1])}%`))),
    el("p", {}, `${m.definition}. Survey of 2019–21. Pale grey means no figure.`));
}
function bar(c) { const i = el("i"); i.style.background = c; return i; }
function swatch(c, t) { return el("span", {}, bar(c), t); }
function fileVerdicts() {
  const by = new Map();
  if (!state.file || !state.file.counts) return by;
  for (const r of state.file.rows) {
    const d = state.decisions.get(r.n);
    if (d) { if (d.code) by.set(d.code, "matched"); }
    else if (r.match.code) by.set(r.match.code, "matched");
    else for (const c of r.match.candidates) if (!by.has(c.district_code)) by.set(c.district_code, "review");
  }
  return by;
}
function drawMeasures(fresh) {
  const before = $("measure").value;
  const own = state.file && state.file.counts && state.file.sample !== "nfhs-5";
  $("measure").replaceChildren(...(own ? [el("option", { value: "file" }, `Matches in ${state.file.name}`)] : []),
    ...measures().map((m) => el("option", { value: m.id }, m.label)));
  // Start on the file's own matches for an upload. After that, keep the person's choice.
  if (fresh && own && !state.file.sample) $("measure").value = "file";
  else if ([...$("measure").options].some((o) => o.value === before)) $("measure").value = before;
  else if (measures().length) $("measure").value = measures()[0].id;
}
function hover(e) {
  const p = e.features[0].properties;
  const tip = $("map-tip");
  map.getCanvas().style.cursor = p.code ? "pointer" : "";
  const id = $("measure").value;
  const m = measures().find((x) => x.id === id);
  const row = state.byCode.get(p.code);
  const value = m && row && row[id] !== null ? `${m.label}: ${row[id]}%` : m ? "No survey figure" : p.state;
  tip.replaceChildren(el("strong", {}, p.name), el("br"), value);
  tip.hidden = false;
  const box = $("map").getBoundingClientRect();
  tip.style.left = Math.min(e.point.x + 14, box.width - 230) + "px";
  tip.style.top = e.point.y + ($("map").offsetTop || 0) + 14 + "px";
}
async function focusOn(codes, chosen) {
  await mapReady;
  if (!map || !map.getLayer("option")) return;
  const found = codes.filter((c) => shapes.has(c));
  map.setFilter("option", ["in", ["get", "code"], ["literal", chosen ? [] : found]]);
  map.setFilter("chosen", ["==", ["get", "code"], chosen ? found[0] ?? -1 : -1]);
  if (!found.length) return;
  const b = new maplibregl.LngLatBounds();
  const walk = (c) => (typeof c[0] === "number" ? b.extend(c) : c.forEach(walk));
  found.forEach((c) => walk(shapes.get(c).geometry.coordinates));
  map.fitBounds(b, { padding: padding(), maxZoom: 6.6, animate: !matchMedia("(prefers-reduced-motion: reduce)").matches, duration: 500 });
}

function drawQueue(fresh = false) {
  drawMeasures(fresh);
  colour();
  const f = state.file;
  if (!f || !f.counts) {
    $("queue-about").textContent = f ? "This file has no district column, so there’s nothing to decide." : "Clean a file first, and its open rows appear here.";
    $("queue").replaceChildren();
    return;
  }
  const open = openRows().sort((a, b) => (a.match.verdict === "review" ? 0 : 1) - (b.match.verdict === "review" ? 0 : 1) || a.n - b.n);
  const total = f.counts.review + f.counts.rejected;
  $("queue-about").textContent = open.length ? `${f.name}: ${open.length} of ${total} left to decide.`
    : total ? `${f.name}: every row is decided. Download it from the Clean page.` : `${f.name}: every district matched.`;
  $("queue").replaceChildren(...open.map((r) => el("li", {}, el("button", { type: "button", "aria-current": state.picked === r.n ? "true" : null, onclick: () => showRow(r) },
    el("span", { class: "mark " + r.match.verdict }, nameInFile(r)), el("span", { class: "sub" }, `Row ${r.n}. ${VERDICT[r.match.verdict]}`)))));
}
function nameInFile(r) {
  const f = state.file;
  const at = (c) => (c ? r.before[f.columns.indexOf(c)] : null);
  const d = (at(f.district_column) || "(empty)").trim();
  const s = at(f.state_column);
  return s ? `${d}, ${s.trim()}` : d;
}
function openDetail(...content) {
  $("detail").replaceChildren(el("button", { type: "button", class: "close plain", "aria-label": "Close", onclick: closeDetail }, "×"), ...content.flat().filter(Boolean));
  $("detail").hidden = false;
  document.body.classList.add("detail-open");
  if (window.innerWidth <= 860) $("detail").scrollIntoView({ block: "nearest" });
}
function closeDetail() {
  $("detail").hidden = true;
  document.body.classList.remove("detail-open");
  if (map && map.getLayer("option")) { map.setFilter("option", ["in", "code", ""]); map.setFilter("chosen", ["==", "code", -1]); }
}
function showRow(r) {
  state.picked = r.n;
  drawQueue();
  const m = r.match;
  openDetail(
    el("p", { class: "verdict-line mark " + m.verdict }, VERDICT[m.verdict]),
    el("p", {}, `Row ${r.n}: ${nameInFile(r)}`),
    el("p", { class: "why" }, m.reason),
    el("h3", {}, "Your decision"),
    el("div", { class: "options" },
      m.candidates.map((c) => el("button", { type: "button", class: "plain", onclick: () => decide(r, c) }, `${c.name} `, el("span", {}, `${c.state}, code ${c.district_code}`))),
      el("button", { type: "button", class: "plain", onclick: () => decide(r, null) }, "Leave it unmatched")),
    el("p", { class: "sub" }, "To use a different district, click it on the map."));
  focusOn(m.candidates.map((c) => c.district_code), false);
}
function decide(r, c) {
  state.decisions.set(r.n, c ? { code: c.district_code, name: c.name, state: c.state } : { code: null, name: null, state: null });
  state.picked = null;
  drawResult();
  const next = openRows()[0];
  closeDetail();
  drawQueue();
  if (next) showRow(next);
}
async function showDistrict(code) {
  await surveyRows();
  const p = shapes.get(code).properties;
  const row = state.byCode.get(code);
  const picking = state.file && state.picked !== null && state.file.rows.find((r) => r.n === state.picked);
  openDetail(
    el("p", { class: "verdict-line" }, p.name),
    el("p", {}, `${p.state}. LGD code ${p.code}.`),
    picking && el("div", { class: "options" }, el("button", { type: "button", onclick: () => decide(picking, { district_code: code, name: p.name, state: p.state }) }, `Use this for row ${picking.n}`)),
    row ? [el("p", { class: "why" }, row.lgd_reason),
      el("h3", {}, "From the 2019–21 survey"),
      el("dl", {}, measures().flatMap((m) => {
        const flag = row[m.id.replace("_pct", "_flag")];
        return [el("dt", {}, m.label, flag === "small_sample" && el("span", { class: "sub" }, "small sample")),
          el("dd", {}, row[m.id] === null ? "not published" : row[m.id] + "%")];
      }))]
      : el("p", { class: "why" }, "The survey has no row for this district. It may have been created or renamed since."));
  focusOn([code], true);
}
async function checkName(e) {
  e.preventDefault();
  const params = new URLSearchParams({ district: $("check-district").value.trim() });
  if ($("check-state").value.trim()) params.set("state", $("check-state").value.trim());
  try {
    const m = await api("/v1/check?" + params);
    state.picked = null;
    drawQueue();
    openDetail(
      el("p", { class: "verdict-line mark " + m.verdict }, m.verdict === "matched" ? m.canonical_name : VERDICT[m.verdict]),
      m.verdict === "matched" && el("p", {}, `${m.state_name}. LGD code ${m.district_code}.`),
      el("p", { class: "why" }, m.reason),
      m.candidates.length > 0 && [el("h3", {}, "It could be"), el("div", { class: "options" }, m.candidates.map((c) =>
        el("button", { type: "button", class: "plain", onclick: () => { $("check-district").value = c.name; $("check-state").value = c.state; $("check-form").requestSubmit(); } },
          `${c.name} `, el("span", {}, `${c.state}, code ${c.district_code}`))))]);
    focusOn(m.verdict === "matched" ? [m.district_code] : m.candidates.map((c) => c.district_code), m.verdict === "matched");
  } catch (err) {
    openDetail(el("p", { class: "unread" }, err.message));
  }
}

/* ---------- Use ---------- */
const QUERIES = [
  ["Best sanitation by state", "SELECT state, round(avg(improved_sanitation_pct), 1) AS average, count(*) AS districts\nFROM dataset\nGROUP BY state\nORDER BY average DESC"],
  ["Sanitation against stunting", "SELECT round(corr(improved_sanitation_pct, stunted_pct), 2) AS correlation, count(*) AS districts\nFROM dataset"],
  ["Rows to review", "SELECT state, district, lgd_reason\nFROM dataset\nWHERE lgd_verdict <> 'matched'"],
];
const CALLS = [
  ["Filter rows", "/v1/data?state=KA&sort=-stunted_pct&fields=district,stunted_pct&limit=5"],
  ["Check a district", "/v1/check?district=Poona&state=Maharashtra"],
  ["Average by state", "/v1/data/summary?group_by=state&metric=avg:stunted_pct"],
  ["Look up the directory", "/v1/districts?state=Goa"],
  ["Rows that need review", "/v1/review"],
  ["Clean a file", "/v1/clean", "file"],
];
const SNIPPETS = {
  Python: (u, f) => f ? `import requests\n\nwith open("spending.csv", "rb") as f:\n    r = requests.post("${u}", params={"filename": "spending.csv"}, data=f)\nprint(r.json()["counts"])`
    : `import requests\n\nr = requests.get("${u}")\nprint(r.json())`,
  JavaScript: (u, f) => f ? `const file = input.files[0];\nconst r = await fetch("${u}?filename=" + encodeURIComponent(file.name), { method: "POST", body: file });\nconsole.log((await r.json()).counts);`
    : `const r = await fetch("${u}");\nconsole.log(await r.json());`,
  curl: (u, f) => f ? `curl --data-binary @spending.csv "${u}?filename=spending.csv"` : `curl "${u}"`,
};
let call = CALLS[0], lang = "Python";

function table(rows) {
  if (!rows.length) return el("p", { class: "sub" }, "No rows.");
  const cols = Object.keys(rows[0]).filter((c) => rows.some((r) => r[c] !== null));
  const numeric = (c) => rows.every((r) => r[c] === null || typeof r[c] === "number");
  return el("div", { class: "grid-table", tabindex: "0", role: "region", "aria-label": "Rows" }, el("table", {},
    el("thead", {}, el("tr", {}, cols.map((c) => el("th", { scope: "col", class: numeric(c) ? "num" : "" }, c)))),
    el("tbody", {}, rows.slice(0, 200).map((r) => el("tr", {}, cols.map((c) => el("td", { class: numeric(c) ? "num" : "" }, r[c] === null ? "" : String(r[c]))))))));
}
async function ask(question) {
  $("question").value = question;
  const out = $("answer");
  out.replaceChildren(el("p", { class: "sub" }, "Looking…"));
  try {
    const a = await post("/v1/ask", { question });
    out.replaceChildren(a.answered
      ? el("div", { class: "answer" }, el("p", {}, a.answer), a.rows.length > 1 && table(a.rows),
          el("ul", {}, a.caveats.map((c) => el("li", {}, c))),
          el("details", {}, el("summary", {}, "How this was worked out"), el("pre", {}, a.sql),
            el("p", { class: "sub" }, `${a.method}. Source: ${a.source.title}. `, el("a", { href: a.source.via_url }, "See the source"))))
      : el("div", { class: "answer no" }, el("p", {}, "I can’t answer that. " + a.answer),
          el("p", { class: "sub" }, "The survey covers: " + a.measures.map((m) => m.label.toLowerCase()).join(", ") + ".")));
  } catch (err) {
    out.replaceChildren(el("p", { class: "unread" }, err.message));
  }
}
async function runSql() {
  const out = $("sql-result");
  try {
    const r = await post("/v1/sql", { query: $("sql").value });
    out.replaceChildren(el("p", { class: "sub" }, `${plural(r.total_rows, "row")}${r.truncated ? " shown, more were left out" : ""}, in ${r.query_ms} ms`), table(r.rows));
  } catch (err) {
    out.replaceChildren(el("p", { class: "unread" }, err.message));
  }
}
function drawCall() {
  $("endpoints").replaceChildren(...CALLS.map((c) => el("li", {}, el("button", { type: "button", "aria-current": c === call ? "true" : null, onclick: () => { call = c; $("call-result").hidden = true; drawCall(); } },
    c[0], el("code", {}, `${c[2] ? "POST" : "GET"} ${c[1].split("?")[0]}`)))));
  $("langs").replaceChildren(...Object.keys(SNIPPETS).map((l) => el("button", { type: "button", "aria-pressed": String(l === lang), onclick: () => { lang = l; drawCall(); } }, l)));
  $("snippet").textContent = SNIPPETS[lang](location.origin + call[1], call[2]);
  $("run-call").hidden = Boolean(call[2]);
}
async function runCall() {
  const out = $("call-result");
  out.hidden = false;
  try { out.textContent = JSON.stringify(await api(call[1]), null, 2).slice(0, 6000); } catch (err) { out.textContent = err.message; }
}

/* ---------- Validation ---------- */
async function drawValidation() {
  const v = await api("/v1/validation");
  $("checks").replaceChildren(...v.checks.map((c) => el("div", { class: "checkline" },
    el("div", { class: "figure" }, c.agree.toLocaleString("en-IN"), el("small", {}, `of ${c.compared.toLocaleString("en-IN")} agree`)),
    el("div", {}, el("h3", {}, c.title), el("p", {}, c.detail), el("a", { href: c.source }, "See their work"),
      c.differences.length > 0 && el("details", {}, el("summary", {}, `The ${c.differences.length} that differ`), el("ul", {}, c.differences.map((d) => el("li", {}, d)))),
      c.left_for_review && c.left_for_review.length > 0 && el("details", {}, el("summary", {}, `The ${c.left_for_review.length} left open`), el("ul", {}, c.left_for_review.map((d) => el("li", {}, d))))))));
  $("limits").replaceChildren(...v.limits.map((l) => el("li", {}, l)));
}
function drawSource() {
  const s = state.source;
  if (!s.bundled) {
    $("ask-block").hidden = true;
    $("use-about").textContent = `This server is running on ${s.title}, with ${plural(s.rows, "row")}.`;
    $("provenance").replaceChildren(el("p", {}, `The loaded table is ${s.title}.`));
    return;
  }
  $("use-about").textContent = `${s.rows} districts, 12 measures of health and living conditions, from the National Family Health Survey of 2019 to 2021. Free to use, with no key.`;
  $("examples").replaceChildren(...s.examples.map((q) => el("button", { type: "button", onclick: () => ask(q) }, q)));
  $("provenance").replaceChildren(
    el("p", {}, `Figures: ${s.survey}, by the ${s.publisher}. They were copied from the district fact sheets by `, el("a", { href: s.via_url }, "India Geodata"), `, under ${s.licence}. ${s.status}`),
    el("p", {}, "District codes and boundaries: Local Government Directory, 2023–24. Older district names: Census of India 2001 and 2011."),
    el("p", {}, "The “Made-up example” on the Clean page is invented, and is labelled that way inside the file."));
}

/* ---------- Start ---------- */
async function start() {
  window.addEventListener("hashchange", route);
  $("file").addEventListener("change", (e) => { if (e.target.files[0]) cleanFile(e.target.files[0]); e.target.value = ""; });
  const drop = $("drop");
  for (const type of ["dragover", "dragleave", "drop"]) drop.addEventListener(type, (e) => {
    e.preventDefault();
    drop.classList.toggle("over", type === "dragover");
    if (type === "drop" && e.dataTransfer.files[0]) cleanFile(e.dataTransfer.files[0]);
  });
  $("source-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const url = $("url").value.trim();
    if (!url) { $("url").focus(); return; }
    pressSample(null);
    runClean("the link", () => post("/v1/clean-link", { url }));
  });
  $("download").addEventListener("click", download);
  $("check-form").addEventListener("submit", checkName);
  $("measure").addEventListener("change", colour);
  $("ask-form").addEventListener("submit", (e) => { e.preventDefault(); const q = $("question").value.trim(); if (q) ask(q); });
  $("sql-form").addEventListener("submit", (e) => { e.preventDefault(); runSql(); });
  $("queries").replaceChildren(...QUERIES.map(([name, q]) => el("button", { type: "button", onclick: () => { $("sql").value = q; runSql(); } }, name)));
  $("sql").value = QUERIES[0][1];
  $("run-call").addEventListener("click", runCall);
  $("copy-call").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    try { await navigator.clipboard.writeText($("snippet").textContent); b.textContent = "Copied"; } catch { b.textContent = "Select the text to copy it"; }
    setTimeout(() => { b.textContent = "Copy"; }, 1500);
  });
  drawCall();
  try {
    state.source = await api("/v1/source");
    drawSource();
    route();
    await Promise.all([
      loadSamples().then(() => cleanSample("messy-example")),
      drawValidation(),
      api("/v1/districts").then(({ districts }) => $("states").replaceChildren(...[...new Set(districts.map((d) => d.state_name))].sort().map((s) => el("option", { value: s })))),
    ]);
  } catch (err) {
    route();
    $("clean-status").textContent = err.message;
    $("clean-status").classList.add("bad");
  }
}
document.addEventListener("DOMContentLoaded", start);
