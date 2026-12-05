import { when } from "./fmt";

// Health page: engine and transmission trends per drive against the truck's own baseline,
// misfire counts per cylinder (Mode 06), and the battery voltage dip of each engine start.

interface Point { trip_id: number; ts: number; value: number; }
interface Measure {
  id: string; label: string; unit: string; group: string; bad: "up" | "down" | "both"; note: string;
  pid_unverified: boolean; limit: [number | null, number | null]; decimals: number;
  status: "learning" | "ok" | "watch" | "drifting"; why: string; side?: "high" | "low"; limit_hit?: boolean;
  baseline: { median: number; lo: number; hi: number; n: number } | null;
  last: number | null; live: number | null; current: number | null; history: Point[];
}
interface Crank { ts: number; trip_id: number | null; rest_v: number | null; min_v: number | null; crank_s: number | null; throttled: number | null; }
interface Report {
  measures: Measure[]; drives: number; baseline_min: number; in_drive: boolean;
  misfire: { current: Record<string, number>; avg: Record<string, number>; ts: number } | null;
  cranks: Crank[];
}

const STATUS_LABEL = { learning: "learning", ok: "normal", watch: "watch", drifting: "drifting" } as const;
const f = (m: Measure, v: number | null | undefined) => (v === null || v === undefined ? "--" : v.toFixed(m.decimals));

// One dot per drive, the baseline band shaded, the current drive as an open dot at the end.
function trend(m: Measure): string {
  const W = 220, H = 44, pad = 4;
  const pts = m.history.map((p) => p.value);
  const cur = m.current ?? m.live;
  const all = [...pts, ...(cur !== null && cur !== undefined ? [cur] : [])];
  if (!all.length) return `<svg viewBox="0 0 ${W} ${H}"></svg>`;
  const b = m.baseline;
  let lo = Math.min(...all, ...(b ? [b.lo] : [])), hi = Math.max(...all, ...(b ? [b.hi] : []));
  if (hi - lo < 1e-6) { lo -= 1; hi += 1; }
  const y = (v: number) => (H - pad - ((v - lo) / (hi - lo)) * (H - 2 * pad)).toFixed(1);
  const n = all.length;
  const x = (i: number) => (n === 1 ? W / 2 : pad + (i / (n - 1)) * (W - 2 * pad)).toFixed(1);
  const band = b ? `<rect x="0" width="${W}" y="${y(b.hi)}" height="${(+y(b.lo) - +y(b.hi)).toFixed(1)}" class="band"/>` +
    `<line x1="0" x2="${W}" y1="${y(b.median)}" y2="${y(b.median)}" class="med"/>` : "";
  const line = pts.length > 1 ? `<polyline points="${pts.map((v, i) => `${x(i)},${y(v)}`).join(" ")}" class="ln"/>` : "";
  const out = (v: number) => b && ((v > b.hi && m.bad !== "down") || (v < b.lo && m.bad !== "up"));
  const dots = pts.map((v, i) => `<circle cx="${x(i)}" cy="${y(v)}" r="2.6" class="${out(v) ? "out" : "pt"}"/>`).join("");
  const now = cur !== null && cur !== undefined ? `<circle cx="${x(n - 1)}" cy="${y(cur)}" r="3.6" class="now${out(cur) ? " out" : ""}"/>` : "";
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${band}${line}${dots}${now}</svg>`;
}

export function mountHealth(root: HTMLElement): { show: () => void } {
  root.innerHTML = `
    <div class="health-main">
      <div class="health-sum"></div>
      <div class="health-list"></div>
    </div>
    <div class="health-side">
      <section class="misfire"><h3>Misfires by cylinder</h3><div class="mf-body"></div></section>
      <section class="cranks"><h3>Engine starts</h3><div class="cr-body"></div></section>
    </div>`;
  const sum = root.querySelector<HTMLElement>(".health-sum")!;
  const list = root.querySelector<HTMLElement>(".health-list")!;
  const mf = root.querySelector<HTMLElement>(".mf-body")!;
  const cr = root.querySelector<HTMLElement>(".cr-body")!;
  const open = new Set<string>();

  function renderMeasures(r: Report) {
    const shown = r.measures.filter((m) => m.history.length || m.current !== null || m.live !== null);
    const drifting = r.measures.filter((m) => m.status === "drifting");
    const watch = r.measures.filter((m) => m.status === "watch");
    sum.innerHTML = (drifting.length || watch.length
      ? `<b class="${drifting.length ? "drifting" : "watch"}">${[drifting.length && `${drifting.length} drifting`, watch.length && `${watch.length} to watch`].filter(Boolean).join(", ")}</b>`
      : `<b class="ok">Nothing drifting</b>`) +
      `<span>Each drive compared with this truck's own last ${Math.min(20, r.drives)} drives` +
      `${r.drives < r.baseline_min ? `; baselines need ${r.baseline_min} drives (${r.drives} so far)` : ""}.` +
      `${r.in_drive ? " The open dot is this drive so far." : ""}</span>`;
    const groups = [...new Set(shown.map((m) => m.group))];
    list.innerHTML = groups.map((g) => `<h3>${g}</h3>` + shown.filter((m) => m.group === g).map((m) => {
      const val = m.current ?? m.last;
      const b = m.baseline;
      const range = !b ? "" : m.bad === "up" ? `up to ${f(m, b.hi)}` : m.bad === "down" ? `down to ${f(m, b.lo)}` : `${f(m, b.lo)} to ${f(m, b.hi)}`;
      const base = b ? `usual ${f(m, b.median)} <small>(fine ${range})</small>` : "no baseline yet";
      return `<div class="hm ${m.status}${open.has(m.id) ? " open" : ""}" data-id="${m.id}">
        <div class="hm-head"><span class="hm-name">${m.label}${m.pid_unverified ? ' <span class="unv" title="GM-specific PID, not yet checked on the truck">?</span>' : ""}</span>
          <span class="pill ${m.status}">${STATUS_LABEL[m.status]}</span></div>
        <div class="hm-row"><div class="hm-val"><b>${f(m, val)}</b> ${m.unit}<small>${m.current !== null ? "this drive" : m.last !== null ? "last drive" : ""}</small></div>
          <div class="hm-base">${base}</div>${trend(m)}</div>
        ${m.why ? `<div class="hm-why">${m.why}</div>` : ""}
        <div class="hm-note">${m.note}</div>
      </div>`;
    }).join("")).join("");
    const hidden = r.measures.length - shown.length;
    if (hidden) list.insertAdjacentHTML("beforeend", `<p class="note">${hidden} more appear once there's data (for example trans temp at heavy load, when towing).</p>`);
  }

  function renderMisfire(r: Report) {
    const m = r.misfire;
    if (!m) {
      mf.innerHTML = `<p class="note">No Mode 06 answer yet. It's read once a minute with the engine running; if the ECM never answers, this truck doesn't report misfire counts this way.</p>`;
      return;
    }
    const cyl = Object.keys(m.current).sort((a, b) => +a - +b);
    const top = Math.max(10, ...cyl.map((c) => Math.max(m.current[c], m.avg[c] ?? 0)));
    mf.innerHTML = `<div class="mf-bars">${cyl.map((c) => `<div class="mf-cyl${m.current[c] >= 10 ? " hot" : ""}">
        <div class="mf-bar"><i style="height:${(100 * m.current[c] / top).toFixed(0)}%"></i><u style="bottom:${(100 * (m.avg[c] ?? 0) / top).toFixed(0)}%"></u></div>
        <b>${m.current[c]}</b><small>${c}</small></div>`).join("")}</div>
      <p class="note">Bars: this driving cycle. Line: average of recent cycles. Odd cylinders are bank 1 (driver side), even are bank 2. Read ${when(m.ts)}.</p>`;
  }

  function renderCranks(r: Report) {
    if (!r.cranks.length) { cr.innerHTML = `<p class="note">No starts logged yet. Each start records the battery voltage before cranking and the lowest it reaches.</p>`; return; }
    const uv = (t: number | null) => (t === null ? "" : t & 0x1 ? ' <span class="bad">Pi under-voltage now</span>' : t & 0x10000 ? ' <span class="warn">Pi under-voltage since boot</span>' : "");
    cr.innerHTML = `<table><thead><tr><th>Start</th><th>Before</th><th>Lowest</th><th>Crank</th></tr></thead><tbody>${r.cranks.map((c) =>
      `<tr><td>${when(c.ts)}${uv(c.throttled)}</td><td class="${c.rest_v !== null && c.rest_v < 12.2 ? "warn" : ""}">${c.rest_v?.toFixed(2) ?? "--"} V</td>` +
      `<td class="${c.min_v !== null && c.min_v < 9.6 ? "bad" : ""}">${c.min_v?.toFixed(2) ?? "--"} V</td><td>${c.crank_s?.toFixed(1) ?? "--"} s</td></tr>`).join("")}</tbody></table>
      <p class="note">A healthy battery reads 12.4 V or more before the start and stays above 9.6 V while cranking.</p>`;
  }

  async function load() {
    let r: Report;
    try {
      const res = await fetch("/api/health");
      if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText);
      r = await res.json();
    } catch (e) { sum.innerHTML = `<span>Health trends not available: ${(e as Error).message}</span>`; return; }
    renderMeasures(r);
    renderMisfire(r);
    renderCranks(r);
  }

  list.onclick = (e) => {
    const el = (e.target as HTMLElement).closest<HTMLElement>(".hm");
    if (!el) return;
    const id = el.dataset.id!;
    if (open.has(id)) open.delete(id); else open.add(id);
    el.classList.toggle("open");
  };
  setInterval(() => { if (!root.hidden) load(); }, 5000);
  return { show: load };
}
