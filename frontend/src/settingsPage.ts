import { DEFAULTS, onSettings, saveSettings, settings, type Settings } from "./settings";
import { deleteTrailer, kg, loadTow, onTow, saveTrailer, type Trailer } from "./tow";

type Field = { key: keyof Settings; label: string; hint?: string; step?: number; unit?: string; options?: [string, string][] };
const SECTIONS: { title: string; fields: Field[] }[] = [
  { title: "Display", fields: [
    { key: "night", label: "Night mode", hint: "Auto switches at dusk for where the truck is." },
    { key: "night_brightness", label: "Night brightness", step: 0.05, hint: "0.2 is very dim, 1.0 is no dimming." },
    { key: "alert_sound", label: "Beep on critical alerts", hint: "On the iPad, sound works after you've tapped the screen once." },
    { key: "voice", label: "Spoken turn-by-turn prompts", hint: "Uses the iPad's built-in voice. Turn the iPad volume up; the mute switch silences it." },
    { key: "map_view", label: "Map orientation", hint: "When not navigating. The compass button on the map switches it too." },
    { key: "map_view_nav", label: "Map orientation while navigating", hint: "3D tilts the map and looks ahead along the road." },
    { key: "auto_tow_view", label: "Switch to the Tow view when the transmission runs hot", hint: "Only if trans temp isn't already on screen, once per hot spell. Swipe the gauges to change views; long-press a gauge to change what it shows." },
  ] },
  { title: "Towing", fields: [
    { key: "grade_warn_pct", label: "Flag hills this steep", unit: "%", step: 1, hint: "Stretches of 800 m or more at this grade or steeper are marked on the route. 6 % is a typical mountain-pass warning sign." },
    { key: "grade_voice", label: "Speak hill warnings while towing", hint: "About 2 km before a steep descent or long climb, once per hill. Needs elevation data (just nav-elevation)." },
  ] },
  { title: "Fuel", fields: [
    { key: "tank_l", label: "Tank size", unit: "L", step: 1, hint: "Check your owner's manual. 2011 Silverado: 98 L (1500 standard), 129 L (1500 long box), 136 L (HD long box)." },
    { key: "fuel_cal", label: "Fuel calibration", step: 0.01, hint: "Litres pumped ÷ litres the dash estimated since the last fill. 1.00 = no correction." },
  ] },
  { title: "Online maps (need internet)", fields: [
    { key: "esri_key", label: "ArcGIS key for satellite", hint: "Optional. Free from developers.arcgis.com (Location Platform). Without it the public imagery endpoint is used." },
    { key: "mapillary_token", label: "Mapillary token for street photos", hint: "Free: mapillary.com/dashboard/developers, register an app, copy the client token (MLY|…)." },
  ] },
  { title: "Voice assistant (needs internet)", fields: [
    { key: "anthropic_key", label: "Anthropic API key", hint: "From console.anthropic.com, API keys. Basic commands (navigate home, stop, recenter, gauge readings) work without it. Stored only on the dash computer." },
    { key: "assistant_model", label: "Claude model", hint: "Haiku 5.5 (default) is the fastest and well under a cent per question; Opus 5.5 handles open-ended questions best but is slower and about 3-5 cents." },
  ] },
  { title: "Remote check-in (needs internet on the Pi)", fields: [
    { key: "checkin_push", label: "Send notifications to my phone", hint: "\"Parked\" with where and battery voltage after each drive, and serious problems while driving (check engine, not charging, overheating). Sent through ntfy when the Pi has internet (phone tethered by USB). Live status from anywhere is a separate step: see docs/remote-checkin.md." },
    { key: "checkin_ntfy_url", label: "ntfy topic address", hint: "e.g. https://ntfy.sh/ followed by a long random name only you know. Subscribe to the same topic in the ntfy app on your phone. Anyone who knows a public topic name can read it, so make it long and random, or use a token." },
    { key: "checkin_ntfy_token", label: "ntfy access token (optional)", hint: "Only for a protected topic (ntfy account or your own server). Stored only on the dash computer." },
    { key: "checkin_ntfy_location", label: "Include the truck's location", hint: "Adds the position and an OpenStreetMap link. Turn off to send only distance, battery and problems." },
  ] },
  { title: "Dashcam", fields: [
    { key: "dashcam", label: "Record", hint: "Needs a Raspberry Pi camera on the Pi's camera port (see docs/dashcam.md). Records in 1-minute clips while the Pi is on, and overwrites the oldest." },
    { key: "dashcam_source", label: "Camera", options: [["pi", "Pi camera"], ["usb", "USB camera"]], hint: "Pi camera: on the Pi's camera port (ribbon cable). USB camera: any UVC webcam that does MJPEG." },
    { key: "dashcam_quality", label: "Quality", options: [["1080p", "1080p"], ["720p", "720p"]], hint: "1080p: about 2.2 GB an hour and one of the Pi's four CPU cores. 720p: about 1.3 GB an hour, less than half the CPU." },
    { key: "dashcam_cap_gb", label: "Loop size", unit: "GB", step: 1, hint: "How much the loop may use. Saved clips don't count and are never overwritten. Recording also stops if the disk gets below 3 GB free." },
    { key: "dashcam_flip", label: "Camera is upside down", hint: "Turn on if the picture is upside down (camera hung from the mirror mount with the cable at the top)." },
    { key: "dashcam_brake_g", label: "Save on hard braking above", unit: "g", step: 0.05, hint: "0.45 g is a hard stop; normal braking is under 0.3 g. Saves the 30 s before and after." },
  ] },
  { title: "Alert thresholds", fields: [
    { key: "coolant_warn", label: "Coolant warning", unit: "°C" }, { key: "coolant_bad", label: "Coolant critical", unit: "°C" },
    { key: "trans_warn", label: "Trans warning", unit: "°C" }, { key: "trans_bad", label: "Trans critical", unit: "°C" },
    { key: "volts_low", label: "Low charging warning", unit: "V", step: 0.1 },
    { key: "volts_bad", label: "Not charging (critical)", unit: "V", step: 0.1 },
    { key: "volts_high", label: "High voltage warning", unit: "V", step: 0.1 },
    { key: "oil_pressure_min", label: "Low oil pressure (critical)", unit: "kPa", step: 5 },
    { key: "oil_temp_warn", label: "Oil temp warning", unit: "°C" },
  ] },
];

// Settings page: every change saves immediately.
export function mountSettings(root: HTMLElement): void {
  root.innerHTML = `<div class="settings-inner"><div class="settings-msg"></div></div>`;
  const inner = root.firstElementChild as HTMLElement;
  const msg = root.querySelector<HTMLElement>(".settings-msg")!;
  const inputs = new Map<keyof Settings, HTMLInputElement | HTMLSelectElement>();

  for (const sec of SECTIONS) {
    const s = document.createElement("section");
    s.innerHTML = `<h3>${sec.title}</h3>`;
    for (const f of sec.fields) {
      const row = document.createElement("label");
      row.className = "setting";
      const d = DEFAULTS[f.key];
      let input: HTMLInputElement | HTMLSelectElement;
      if (f.options) {
        input = document.createElement("select");
        input.innerHTML = f.options.map(([v, t]) => `<option value="${v}">${t}</option>`).join("");
      } else if (f.key === "night") {
        input = document.createElement("select");
        input.innerHTML = `<option value="auto">Auto</option><option value="on">On</option><option value="off">Off</option>`;
      } else if (f.key === "map_view" || f.key === "map_view_nav") {
        input = document.createElement("select");
        input.innerHTML = `<option value="north">North up</option><option value="heading">Direction of travel up</option><option value="3d">3D, direction of travel up</option>`;
      } else if (f.key === "assistant_model") {
        input = document.createElement("select");
        input.innerHTML = `<option value="claude-haiku-5-5">Claude Haiku 5.5 (fastest, cheapest)</option><option value="claude-sonnet-5-5">Claude Sonnet 5.5</option><option value="claude-opus-5-5">Claude Opus 5.5 (best for open questions)</option>`;
      } else if (typeof d === "string") {
        input = Object.assign(document.createElement("input"), { type: "text", autocapitalize: "off", spellcheck: false, placeholder: "not set" });
        input.className = "text";
      } else if (typeof d === "boolean") {
        input = Object.assign(document.createElement("input"), { type: "checkbox" });
      } else {
        input = Object.assign(document.createElement("input"), { type: "number", inputMode: "decimal", step: String(f.step ?? 1) });
      }
      row.innerHTML = `<span class="name">${f.label}${f.hint ? `<small>${f.hint}</small>` : ""}</span>`;
      const ctl = document.createElement("span");
      ctl.className = "ctl";
      ctl.appendChild(input);
      if (f.unit) ctl.insertAdjacentHTML("beforeend", `<em>${f.unit}</em>`);
      row.appendChild(ctl);
      s.appendChild(row);
      inputs.set(f.key, input);
      input.addEventListener("change", async () => {
        const value = input instanceof HTMLSelectElement ? input.value
          : input.type === "checkbox" ? input.checked : input.type === "text" ? input.value : Number(input.value);
        const err = await saveSettings({ [f.key]: value } as Partial<Settings>);
        msg.textContent = err ? `Not saved: ${err}` : `Saved ${f.label.toLowerCase()}.`;
        msg.className = "settings-msg" + (err ? " err" : "");
      });
    }
    inner.appendChild(s);
    if (sec.title.startsWith("Remote check-in")) mountCheckinTest(s, msg);
    if (sec.title === "Dashcam") mountDashcamStatus(s);
  }
  mountVehicle(inner, msg);
  mountTrailers(inner, msg);
  mountSimRoutes(inner, msg);
  const reset = document.createElement("button");
  reset.textContent = "Reset all to defaults";
  reset.onclick = async () => {
    if (!confirm("Reset every setting to its default?")) return;
    // keep the API key, the vehicle, the trailer and the check-in topic
    const { anthropic_key: _k, vehicle: _v, trailer: _tr, checkin_ntfy_url: _u, checkin_ntfy_token: _t, ...rest } = DEFAULTS;
    const err = await saveSettings(rest);
    msg.textContent = err ? `Not saved: ${err}` : "Defaults restored.";
  };
  inner.appendChild(reset);

  onSettings((c) => {
    for (const [k, input] of inputs) {
      if (document.activeElement === input) continue; // don't clobber what's being typed
      if (input instanceof HTMLInputElement && input.type === "checkbox") input.checked = Boolean(c[k]);
      else input.value = String(c[k]);
    }
  });
}

// Simulator route picker. Only shown when dashd runs with --sim.
async function mountSimRoutes(inner: HTMLElement, msg: HTMLElement): Promise<void> {
  let info: { sim: boolean; current: string | null; routes: { id: string; name: string }[] };
  try { info = await (await fetch("/api/sim/routes")).json(); } catch { return; }
  if (!info.sim) return;
  const s = document.createElement("section");
  s.innerHTML = `<h3>Simulator</h3>`;
  const row = document.createElement("label");
  row.className = "setting";
  row.innerHTML = `<span class="name">Route<small>The sim drives it at road speeds, parks at the end, then starts over. Make more with: just route NAME "from" "to"</small></span>`;
  const select = document.createElement("select");
  select.innerHTML = (info.current ? "" : `<option value="">Scripted loop</option>`) +
    info.routes.map((r) => `<option value="${r.id}">${r.name.replace(/</g, "&lt;")}</option>`).join("");
  select.value = info.current ?? "";
  select.addEventListener("change", async () => {
    const r = await fetch("/api/sim/route", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: select.value }) });
    const err = r.ok ? "" : (await r.json().catch(() => ({}))).detail ?? r.statusText;
    msg.textContent = err ? `Route not changed: ${err}` : `Driving ${select.selectedOptions[0].text}.`;
    msg.className = "settings-msg" + (err ? " err" : "");
  });
  const ctl = document.createElement("span");
  ctl.className = "ctl";
  ctl.appendChild(select);
  row.appendChild(ctl);
  s.appendChild(row);
  inner.insertBefore(s, inner.querySelector(":scope > button"));
}

// Vehicle profile picker, with what the profile covers and how much of it has been checked on a real vehicle.
async function mountVehicle(inner: HTMLElement, msg: HTMLElement): Promise<void> {
  type Row = { id: string; name: string; error?: string; verified?: number; signals?: number };
  let info: { current: string | null; profiles: Row[] };
  try { info = await (await fetch("/api/vehicles")).json(); } catch { return; }
  const esc = (t: string) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const s = document.createElement("section");
  s.innerHTML = `<h3>Vehicle</h3>`;
  const row = document.createElement("label");
  row.className = "setting";
  row.innerHTML = `<span class="name">Vehicle profile<small class="vinfo"></small></span>`;
  const select = document.createElement("select");
  select.className = "wide";
  select.innerHTML = info.profiles.map((p) => `<option value="${esc(p.id)}" ${p.error ? "disabled" : ""}>${esc(p.name)}${p.error ? " (broken)" : ""}</option>`).join("");
  select.value = info.current ?? "";
  const vinfo = row.querySelector<HTMLElement>(".vinfo")!;
  const describe = () => {
    const p = info.profiles.find((x) => x.id === select.value);
    vinfo.textContent = p && !p.error ? `${p.signals} signals, ${p.verified} verified on a real vehicle. Profile file: vehicles/${p.id}.yaml` : "";
  };
  describe();
  select.addEventListener("change", async () => {
    const err = await saveSettings({ vehicle: select.value });
    msg.textContent = err ? `Vehicle not changed: ${err}` : `Now reading the ${select.selectedOptions[0].text}.`;
    msg.className = "settings-msg" + (err ? " err" : "");
    if (err) select.value = info.current ?? ""; else info.current = select.value;
    describe();
  });
  const ctl = document.createElement("span");
  ctl.className = "ctl";
  ctl.appendChild(select);
  row.appendChild(ctl);
  s.appendChild(row);
  const learn = document.createElement("div");
  learn.className = "setting";
  learn.innerHTML = `<span class="name">Map a signal<small>Find which CAN frame and bit follows a door, lock or light on your vehicle, and get the profile lines to add it. See CONTRIBUTING.md to share it.</small></span><span class="ctl"><a class="btn" href="#learn">Open</a></span>`;
  s.appendChild(learn);
  inner.insertBefore(s, inner.children[1] ?? null);
}

// "Send a test" for the check-in notifications, plus where the phone page is.
function mountCheckinTest(s: HTMLElement, msg: HTMLElement): void {
  const row = document.createElement("div");
  row.className = "setting";
  row.innerHTML = `<span class="name">Test<small>Sends a test notification now (the Pi needs internet). The phone status page is <a href="/checkin.html">/checkin.html</a> on this dash.</small></span><span class="ctl"><button>Send a test</button></span>`;
  const btn = row.querySelector("button")!;
  btn.onclick = async () => {
    btn.disabled = true;
    try {
      const r = await (await fetch("/api/checkin/test", { method: "POST" })).json();
      msg.textContent = r.ok ? "Test sent. It should be on your phone in a few seconds." : `Test not sent: ${r.error}`;
      msg.className = "settings-msg" + (r.ok ? "" : " err");
    } catch { msg.textContent = "Test not sent: dash not reachable"; msg.className = "settings-msg err"; }
    btn.disabled = false;
  };
  s.appendChild(row);
}

// Dashcam: what it's doing, and a link to the clips.
function mountDashcamStatus(s: HTMLElement): void {
  const row = document.createElement("div");
  row.className = "setting";
  row.innerHTML = `<span class="name">Status<small class="dc-status">checking…</small></span><span class="ctl"><a class="btn" href="#clips">Clips</a></span>`;
  const st = row.querySelector<HTMLElement>(".dc-status")!;
  const refresh = async () => {
    try {
      const d = await (await fetch("/api/dashcam")).json();
      st.textContent = d.summary;
    } catch { st.textContent = "dash not reachable"; }
  };
  refresh();
  setInterval(() => { if (!s.closest("[hidden]")) refresh(); }, 5000);
  s.appendChild(row);
}

// Trailers: pick the one hitched up, and add or edit each one's size and weight. Routing uses them to avoid
// low bridges, weight limits and too-short turns; the Tow view shows the one that's hitched up.
function mountTrailers(inner: HTMLElement, msg: HTMLElement): void {
  const esc = (t: string) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
  const s = document.createElement("section");
  s.className = "trailers";
  const towing = Array.from(inner.querySelectorAll("section")).find((x) => x.querySelector("h3")?.textContent === "Towing");
  inner.insertBefore(s, towing?.nextSibling ?? null);
  const say = (text: string, err = false) => { msg.textContent = text; msg.className = "settings-msg" + (err ? " err" : ""); };
  const F: { k: keyof Trailer; label: string; unit: string; step: number; hint?: string }[] = [
    { k: "weight_kg", label: "Weight, loaded", unit: "kg", step: 50, hint: "What it weighs ready to go (scale ticket), not the brochure's dry weight." },
    { k: "length_m", label: "Length", unit: "m", step: 0.1, hint: "Coupler to back bumper." },
    { k: "height_m", label: "Height", unit: "m", step: 0.05, hint: "Ground to the highest point: A/C, vents, solar, a boat's tower." },
    { k: "width_m", label: "Width", unit: "m", step: 0.05 },
    { k: "axles", label: "Axles", unit: "", step: 1 },
    { k: "max_speed_kmh", label: "Top speed", unit: "km/h", step: 5, hint: "Routes are timed at no more than this. ST trailer tires are usually rated 105 km/h." },
  ];
  let editing: string | null = null; // trailer id, "new", or null

  function render() {
    const st = towState;
    const list = st?.trailers ?? [];
    const truck = st?.truck ?? {};
    const rig = st?.rig;
    s.innerHTML = `<h3>Trailers</h3>
      <label class="setting"><span class="name">Hitched up now<small>${rig ? esc(st!.describe) : ""}${rig?.warnings.length ? `<b class="warn"> ${esc(rig.warnings.join("; "))}</b>` : ""}</small></span>
        <span class="ctl"><select class="wide active"><option value="">No trailer</option>${list.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("")}</select></span></label>
      ${list.map((t) => `<div class="setting trailer"><span class="name">${esc(t.name)}<small>${kg(t.weight_kg)} · ${t.length_m} m long · ${t.height_m} m high · ${t.width_m} m wide · ${t.axles} axle${t.axles === 1 ? "" : "s"}${t.brake_gain ? ` · brake gain ${esc(t.brake_gain)}` : ""}</small></span>
        <span class="ctl"><button data-edit="${t.id}">Edit</button></span></div>${editing === t.id ? form(t) : ""}`).join("")}
      ${editing === "new" ? form(null) : `<div class="setting"><span class="name">Add a trailer<small>Truck on its own: ${truck.length_m ?? "?"} m long, ${truck.height_m ?? "?"} m high (vehicle profile). Routes add the trailer's size to it.</small></span><span class="ctl"><button data-edit="new">Add</button></span></div>`}`;
    const sel = s.querySelector<HTMLSelectElement>("select.active")!;
    sel.value = settings.trailer;
    sel.onchange = async () => {
      const err = await saveSettings({ trailer: sel.value });
      say(err ? `Not changed: ${err}` : sel.value ? `Towing ${sel.selectedOptions[0].text}. New routes are planned for it.` : "Not towing.", !!err);
    };
  }

  function form(t: Trailer | null): string {
    const v = (k: keyof Trailer) => (t ? t[k] : ({ weight_kg: 3000, length_m: 8, height_m: 3.2, width_m: 2.5, axles: 2, max_speed_kmh: 105 } as Record<string, number>)[k]);
    return `<div class="trailer-form" data-id="${t?.id ?? ""}">
      <label class="setting"><span class="name">Name</span><span class="ctl"><input class="text" data-k="name" maxlength="40" value="${esc(t?.name ?? "")}" placeholder="e.g. Travel trailer"></span></label>
      ${F.map((f) => `<label class="setting"><span class="name">${f.label}${f.hint ? `<small>${f.hint}</small>` : ""}</span><span class="ctl"><input type="number" inputmode="decimal" step="${f.step}" data-k="${f.k}" value="${v(f.k)}"><em>${f.unit}</em></span></label>`).join("")}
      <label class="setting"><span class="name">Brake controller gain<small>A note for yourself, e.g. "6.0 loaded, 4.5 empty".</small></span><span class="ctl"><input class="text" data-k="brake_gain" maxlength="80" value="${esc(t?.brake_gain ?? "")}"></span></label>
      <div class="row">${t ? `<button data-del="${t.id}" class="del">Delete</button>` : ""}<span></span><button data-cancel>Cancel</button><button data-save class="save">Save</button></div></div>`;
  }

  s.addEventListener("click", async (e) => {
    const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
    if (!b) return;
    e.preventDefault();
    if (b.dataset.edit) { editing = editing === b.dataset.edit ? null : b.dataset.edit; render(); return; }
    if (b.hasAttribute("data-cancel")) { editing = null; render(); return; }
    if (b.dataset.del) {
      if (!confirm("Delete this trailer?")) return;
      await deleteTrailer(b.dataset.del);
      editing = null;
      say("Trailer deleted.");
      return;
    }
    if (b.hasAttribute("data-save")) {
      const box = b.closest<HTMLElement>(".trailer-form")!;
      const body: Record<string, unknown> = {};
      box.querySelectorAll<HTMLInputElement>("input[data-k]").forEach((i) => { body[i.dataset.k!] = i.type === "number" ? Number(i.value) : i.value; });
      const id = box.dataset.id || undefined;
      const err = await saveTrailer({ ...(body as Partial<Trailer>), id });
      if (err) { say(`Not saved: ${err}`, true); return; }
      editing = null;
      say(`Saved ${String(body.name)}.`);
    }
  });

  let towState: import("./tow").TowState | null = null;
  onTow((t) => { towState = t; if (!s.querySelector(".trailer-form input:focus")) render(); });
  onSettings(() => { const sel = s.querySelector<HTMLSelectElement>("select.active"); if (sel) sel.value = settings.trailer; });
  render();
  loadTow();
}
