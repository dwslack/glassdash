import type { Snapshot } from "./types";

// Dashcam clips: saved ones (hard braking, or kept by hand) first, then the rolling loop.
// Tap to play, download to keep a copy on the iPad. The REC button in the footer keeps the clip
// being recorded (plus the one before, and the next if it's near the end).

interface Clip { kind: "loop" | "saved"; name: string; bytes: number; mtime: number; start_ts: number; reason: string; recording: boolean; }

const REASON: Record<string, string> = { brake: "Hard braking", manual: "Saved by hand", kept: "Kept" };
const esc = (t: string) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;");
const mb = (b: number) => `${(b / 1024 / 1024).toFixed(0)} MB`;
const when = (ts: number) => new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });

export function mountClips(root: HTMLElement, rec: HTMLButtonElement, toast: (t: string) => void) {
  root.innerHTML = `<div class="clips-inner">
    <div class="clips-head"><h3>Dashcam</h3><span class="clips-status"></span><button class="clips-save">Keep this clip</button></div>
    <video class="clips-player" controls playsinline hidden></video>
    <div class="clips-list"></div>
  </div>`;
  const status = root.querySelector<HTMLElement>(".clips-status")!;
  const list = root.querySelector<HTMLElement>(".clips-list")!;
  const player = root.querySelector<HTMLVideoElement>(".clips-player")!;
  const saveBtn = root.querySelector<HTMLButtonElement>(".clips-save")!;
  let lastSaved: number | null = null;

  async function save() {
    try {
      const r = await (await fetch("/api/dashcam/save", { method: "POST" })).json();
      toast(r.ok ? "Clip kept" : `Not kept: ${r.error}`);
      if (!root.hidden) load();
    } catch { toast("Not kept: dash not reachable"); }
  }
  rec.onclick = save;
  saveBtn.onclick = save;

  async function load() {
    let st: { summary: string; recording: boolean }, clips: Clip[] = [];
    try {
      st = await (await fetch("/api/dashcam")).json();
      const r = await fetch("/api/dashcam/clips");
      if (r.ok) clips = await r.json();
    } catch { status.textContent = "Dash not reachable."; return; }
    status.textContent = st.summary;
    saveBtn.hidden = !st.recording;
    const row = (c: Clip) => {
      const url = `/api/dashcam/clips/${c.kind}/${encodeURIComponent(c.name)}`;
      return `<div class="clip ${c.kind}" data-url="${url}">
        <span class="clip-when">${when(c.start_ts)}</span>
        <span class="clip-what">${c.recording ? "Recording now" : c.kind === "saved" ? esc(REASON[c.reason] ?? "Saved") : ""}</span>
        <span class="clip-size">${mb(c.bytes)}</span>
        <span class="clip-btns">${c.recording ? "" : `<button data-act="play">Play</button>`}
          <a class="btn" href="${url}?download=true" download="${esc(c.name)}">Download</a>
          ${c.kind === "loop" && !c.recording ? `<button data-act="keep">Keep</button>` : ""}
          ${c.recording ? "" : `<button data-act="del">Delete</button>`}</span></div>`;
    };
    const saved = clips.filter((c) => c.kind === "saved"), loop = clips.filter((c) => c.kind === "loop");
    list.innerHTML = `<h4>Saved (${saved.length}) <small>never overwritten</small></h4>${saved.map(row).join("") || "<p class='clips-none'>None yet.</p>"}
      <h4>Loop (${loop.length}) <small>oldest overwritten first</small></h4>${loop.map(row).join("") || `<p class='clips-none'>${st.recording ? "Nothing in the loop yet (the clip being recorded was kept)." : "Nothing recorded."}</p>`}`;
  }

  list.addEventListener("click", async (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-act]");
    const url = btn?.closest<HTMLElement>(".clip")?.dataset.url;
    if (!btn || !url) return;
    if (btn.dataset.act === "play") { player.hidden = false; player.src = url; player.play().catch(() => {}); return; }
    if (btn.dataset.act === "del" && !confirm("Delete this clip?")) return;
    const r = btn.dataset.act === "keep" ? await fetch(`${url}/keep`, { method: "POST" }) : await fetch(url, { method: "DELETE" });
    if (!r.ok) toast("Didn't work: " + ((await r.json().catch(() => ({}))).detail ?? r.statusText));
    if (player.src.endsWith(url)) { player.removeAttribute("src"); player.hidden = true; }
    load();
  });

  return {
    show: load,
    update(s: Snapshot) {
      rec.hidden = !s.dashcam?.recording;
      const t = s.dashcam?.saved_ts ?? null;
      if (t !== lastSaved) {
        if (lastSaved !== null && t !== null) toast("Dashcam clip kept");
        lastSaved = t;
        if (!root.hidden) load();
      }
    },
  };
}
