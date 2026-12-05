import { api, type Calibration, day, fromLocalInput, km, localInput, numOrNull, type Readings, refreshUpkeep } from "./upkeep";

interface Tank {
  pumped_l: number; logged_l: number; raw_l: number; km: number; l_per_100km: number | null;
  factor: number | null; partials: number; used: boolean; skipped: string;
}
interface Fillup {
  id: number; ts: number; litres: number; price_per_l: number | null; cost: number | null; full: boolean;
  odometer: number | null; note: string; tank: Tank | null;
}

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

// Fuel page: log fill-ups; each full-to-full tank shows pumped vs. what the dash logged, and the
// fuel calibration (Settings > Fuel) follows the last few tanks automatically.
export function mountFuel(root: HTMLElement, toast: (t: string) => void): { show: () => void } {
  root.innerHTML = `<div class="up-side">
      <h3>Log a fill-up</h3>
      <form class="up-form fill-form">
        <label>Litres pumped<input name="litres" inputmode="decimal" required placeholder="e.g. 112.4"></label>
        <label>Price per litre<input name="price" inputmode="decimal" placeholder="optional"></label>
        <label class="check"><input type="checkbox" name="full" checked> Filled to full (pump clicked off)</label>
        <label>Odometer<input name="odo" inputmode="numeric" placeholder="optional"><small class="odo-hint"></small></label>
        <details><summary>Earlier fill-up or a note</summary>
          <label>When<input type="datetime-local" name="when"></label>
          <label>Note<input name="note" maxlength="200" placeholder="station, towing, winter gas…"></label>
        </details>
        <button type="submit">Save fill-up</button>
      </form>
      <h3>Fuel calibration</h3>
      <div class="cal-card"></div>
    </div>
    <div class="up-main">
      <h3>Fill-ups</h3>
      <p class="up-help">Fill to full each time if you can. Economy and the calibration come from full-to-full tanks; partial fills in between are added in.</p>
      <table class="up-table"><thead><tr><th>Date</th><th>Litres</th><th>Cost</th><th>Odometer</th><th>Tank km</th><th>L/100</th><th>Dash said</th><th>Factor</th><th></th></tr></thead><tbody></tbody></table>
      <p class="empty" hidden>No fill-ups yet.</p>
    </div>`;
  const form = root.querySelector<HTMLFormElement>(".fill-form")!;
  const f = (n: string) => form.elements.namedItem(n) as HTMLInputElement;
  const tbody = root.querySelector("tbody")!;
  const empty = root.querySelector<HTMLElement>(".empty")!;
  const cal = root.querySelector<HTMLElement>(".cal-card")!;
  const odoHint = root.querySelector<HTMLElement>(".odo-hint")!;

  function showCal(c: Calibration) {
    const pending = c.factor !== null && Math.abs(c.factor - c.current) >= 0.001;
    cal.innerHTML = `<div class="cal-row"><span>In use</span><b>${c.current.toFixed(3)}</b></div>
      <div class="cal-row"><span>From your fill-ups</span><b>${c.factor !== null ? c.factor.toFixed(3) : "--"}</b></div>
      <p class="up-help">${c.factor === null
        ? "Needs two full fills with driving in between. Until then the dash uses the Settings value."
        : `Average of the last ${c.tanks_used} good tank${c.tanks_used === 1 ? "" : "s"} (${c.tanks} logged). Above 1.00 means the engine burns more than MAF at a stoichiometric mix suggests, which is normal when towing.`}</p>
      ${!c.applies ? `<p class="up-warn">Simulator: worked out but not applied, so test fill-ups never change the real truck's setting.</p>` : ""}
      <label class="check"><input type="checkbox" class="auto"${c.auto ? " checked" : ""}> Update automatically after each full fill</label>
      ${!c.auto && pending && c.applies ? `<p class="up-help">Auto is off: set it by hand in Settings › Fuel if you want ${c.factor!.toFixed(3)}.</p>` : ""}`;
    cal.querySelector<HTMLInputElement>(".auto")!.onchange = async (e) => {
      const on = (e.target as HTMLInputElement).checked;
      try { showCal(await api<Calibration>("PUT", "/api/fuel-cal", { auto: on })); toast(on ? "Auto calibration on" : "Auto calibration off"); }
      catch (err) { toast(String((err as Error).message)); }
    };
  }

  function showOdo(r: Readings) {
    odoHint.textContent = r.odometer_km !== null
      ? `Dash estimate ${km(r.odometer_km)} km. Typing the real reading keeps it accurate.`
      : "Type it in once so the Service page and logbook can track distance.";
  }

  async function load() {
    let data: { fillups: Fillup[]; calibration: Calibration; readings: Readings };
    try { data = await api("GET", "/api/fillups"); } catch { return; }
    showCal(data.calibration);
    showOdo(data.readings);
    empty.hidden = data.fillups.length > 0;
    tbody.innerHTML = data.fillups.map((x) => {
      const t = x.tank;
      const cls = t ? (t.used ? "" : "skip") : "";
      return `<tr class="${cls}" title="${esc(t?.skipped ? `Not used for calibration: ${t.skipped}` : x.note)}">
        <td>${day(x.ts)}${x.full ? "" : ` <i>partial</i>`}${x.note ? `<br><small>${esc(x.note)}</small>` : ""}</td>
        <td>${x.litres.toFixed(1)}</td><td>${x.cost !== null ? `$${x.cost.toFixed(2)}` : ""}</td><td>${km(x.odometer)}</td>
        <td>${t ? km(t.km) : ""}</td><td>${t?.l_per_100km ?? ""}</td>
        <td>${t ? `${t.logged_l.toFixed(1)} L` : ""}</td>
        <td>${t?.factor ? t.factor.toFixed(3) + (t.used ? "" : " ✕") : ""}</td>
        <td><button data-del="${x.id}" aria-label="Delete">✕</button></td></tr>`;
    }).join("");
  }

  tbody.onclick = async (e) => {
    const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-del]");
    if (!b || !confirm("Delete this fill-up?")) return;
    try { await api("DELETE", `/api/fillups/${b.dataset.del}`); toast("Fill-up deleted"); load(); refreshUpkeep(); }
    catch (err) { toast(String((err as Error).message)); }
  };

  form.onsubmit = async (e) => {
    e.preventDefault();
    const litres = numOrNull(f("litres"));
    if (litres === null) { toast("Enter the litres pumped"); return; }
    const body = { litres, price_per_l: numOrNull(f("price")), full: f("full").checked, odometer: numOrNull(f("odo")),
                   ts: fromLocalInput(f("when").value), note: f("note").value };
    try {
      const r = await api<{ fillup: Fillup }>("POST", "/api/fillups", body);
      const t = r.fillup.tank;
      toast(t?.l_per_100km ? `Saved: ${t.l_per_100km} L/100 km this tank` : "Fill-up saved");
      form.reset();
      f("full").checked = true;
      load(); refreshUpkeep();
    } catch (err) { toast(String((err as Error).message)); }
  };

  return { show: () => { if (!f("when").value) f("when").placeholder = localInput(Date.now() / 1000); load(); } };
}
