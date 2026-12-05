import { api, day, fromLocalInput, km, leftText, localInput, type MaintItem, numOrNull, type Readings, refreshUpkeep } from "./upkeep";

interface Service { id: number; item_id: number; name: string; ts: number; odometer: number | null; engine_hours: number | null; cost: number | null; note: string; }

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);
const STATUS: Record<string, string> = { ok: "OK", soon: "Due soon", overdue: "Overdue", unknown: "Not tracked yet" };

function every(i: MaintItem): string {
  const p: string[] = [];
  if (i.every_km) p.push(`${i.every_km.toLocaleString()} km`);
  if (i.every_h) p.push(`${i.every_h} engine h`);
  if (i.every_months) p.push(`${i.every_months} months`);
  return p.length ? `Every ${p.join(" or ")}` : "";
}

// Service page: odometer and engine hours, service items with what's due, and the service history.
export function mountService(root: HTMLElement, toast: (t: string) => void): { show: () => void } {
  root.innerHTML = `<div class="up-side">
      <h3>Odometer and engine hours</h3>
      <div class="readings"></div>
      <form class="up-form read-form">
        <label>Odometer now<input name="odo" inputmode="numeric" placeholder="km on the cluster"></label>
        <label>Engine hours now<input name="hours" inputmode="decimal" placeholder="from the cluster info display"></label>
        <button type="submit">Update</button>
      </form>
      <p class="up-help">A 2011 truck doesn't report these over OBD, so the dash counts distance and engine time from the last reading you typed in. Readings at fill-ups and services keep it accurate, and two readings 200 km or more apart also correct for tire size.</p>
      <h3>History</h3>
      <div class="history"></div>
    </div>
    <div class="up-main">
      <h3>Service items <button class="add">Add item</button></h3>
      <p class="up-help">Starting intervals are severe-service (towing) figures for a gas GM HD truck. Check your owner's manual and edit them. The Oil Life Monitor on the cluster still has the final say on oil.</p>
      <div class="items"></div>
    </div>`;
  const readings = root.querySelector<HTMLElement>(".readings")!;
  const readForm = root.querySelector<HTMLFormElement>(".read-form")!;
  const itemsEl = root.querySelector<HTMLElement>(".items")!;
  const history = root.querySelector<HTMLElement>(".history")!;
  let items: MaintItem[] = [];
  let r: Readings | null = null;
  let open: { id: number; mode: "done" | "edit" } | null = null;

  function showReadings(x: Readings) {
    r = x;
    readings.innerHTML = `<div class="cal-row"><span>Odometer</span><b>${x.odometer_km !== null ? `${km(x.odometer_km)} km` : "not set"}</b></div>
      <div class="cal-row"><span>Engine hours</span><b>${x.engine_hours !== null ? x.engine_hours.toFixed(1) : "not set"}</b></div>
      <div class="cal-row dim"><span>Logged by the dash</span><span>${km(x.logged_km)} km · ${x.logged_engine_h.toFixed(1)} h</span></div>
      ${x.distance_scale ? `<div class="cal-row dim"><span>Speed vs. cluster</span><span>${((x.distance_scale - 1) * 100).toFixed(1)} %</span></div>` : ""}`;
  }

  const doneForm = (i: MaintItem) => `<form class="up-form inline" data-done="${i.id}">
      <label>Date<input type="datetime-local" name="when" value="${localInput(Date.now() / 1000)}"></label>
      <label>Odometer<input name="odo" inputmode="numeric" placeholder="${r?.odometer_km !== null && r ? km(r.odometer_km) : "km"}"></label>
      ${i.every_h ? `<label>Engine hours<input name="hours" inputmode="decimal" placeholder="${r?.engine_hours ?? ""}"></label>` : ""}
      <label>Cost<input name="cost" inputmode="decimal" placeholder="optional"></label>
      <label>Note<input name="note" maxlength="200" placeholder="oil type, shop, parts…"></label>
      <div class="row"><button type="submit">Save service</button><button type="button" class="cancel">Cancel</button></div></form>`;
  const editForm = (i: MaintItem) => `<form class="up-form inline" data-edit="${i.id}">
      <label>Name<input name="name" value="${esc(i.name)}" maxlength="60"></label>
      <label>Every km<input name="every_km" inputmode="numeric" value="${i.every_km ?? ""}"></label>
      <label>Every engine hours<input name="every_h" inputmode="numeric" value="${i.every_h ?? ""}"></label>
      <label>Every months<input name="every_months" inputmode="numeric" value="${i.every_months ?? ""}"></label>
      <label>Note<input name="note" maxlength="200" value="${esc(i.note)}"></label>
      <div class="row"><button type="submit">Save</button><button type="button" class="cancel">Cancel</button><button type="button" class="remove">Delete item</button></div></form>`;

  function render() {
    itemsEl.innerHTML = items.map((i) => {
      const life = i.life === null ? 0 : Math.max(0, Math.min(1, i.life));
      return `<div class="mitem ${i.status}" data-id="${i.id}">
        <div class="mhead"><b>${esc(i.name)}</b><span class="chip">${STATUS[i.status]}</span></div>
        <div class="bar"><i style="width:${(life * 100).toFixed(0)}%"></i></div>
        <div class="mline"><span>${leftText(i.left, i.status)}</span><span>${every(i)}</span></div>
        <div class="mline dim"><span>${i.last_ts ? `Last done ${day(i.last_ts)}${i.last_odo !== null ? ` at ${km(i.last_odo)} km` : ""}` : "No service logged"}</span>
          <span><button class="done">Done</button><button class="edit">Edit</button></span></div>
        ${i.note ? `<div class="mnote">${esc(i.note)}</div>` : ""}
        ${open?.id === i.id ? (open.mode === "done" ? doneForm(i) : editForm(i)) : ""}
      </div>`;
    }).join("");
  }

  async function load() {
    let data: { items: MaintItem[]; history: Service[]; readings: Readings };
    try { data = await api("GET", "/api/maintenance"); } catch { return; }
    items = data.items;
    showReadings(data.readings);
    render();
    history.innerHTML = data.history.length ? data.history.map((h) => `<div class="hrow">
        <span>${day(h.ts)}</span><b>${esc(h.name)}</b><span>${h.odometer !== null ? `${km(h.odometer)} km` : ""}${h.cost !== null ? ` · $${h.cost.toFixed(2)}` : ""}</span>
        <button data-undo="${h.id}" aria-label="Delete">✕</button>${h.note ? `<small>${esc(h.note)}</small>` : ""}</div>`).join("")
      : `<p class="empty">Nothing logged yet. Tap Done on an item when it's serviced; for the last service before the dash, set the date and odometer.</p>`;
  }

  const fail = (e: unknown) => toast(String((e as Error).message));
  const after = (msg: string) => { open = null; toast(msg); load(); refreshUpkeep(); };

  itemsEl.onclick = async (e) => {
    const t = e.target as HTMLElement;
    const card = t.closest<HTMLElement>(".mitem");
    if (!card || t.tagName !== "BUTTON") return;
    const id = Number(card.dataset.id);
    if (t.classList.contains("done")) { open = { id, mode: "done" }; render(); }
    else if (t.classList.contains("edit")) { open = { id, mode: "edit" }; render(); }
    else if (t.classList.contains("cancel")) { open = null; render(); }
    else if (t.classList.contains("remove")) {
      if (!confirm("Delete this item and its service history?")) return;
      try { await api("DELETE", `/api/maintenance/items/${id}`); after("Item deleted"); } catch (err) { fail(err); }
    }
  };
  itemsEl.onsubmit = async (e) => {
    e.preventDefault();
    const form = e.target as HTMLFormElement;
    const v = (n: string) => form.elements.namedItem(n) as HTMLInputElement | null;
    try {
      if (form.dataset.done) {
        await api("POST", `/api/maintenance/items/${form.dataset.done}/done`, {
          ts: fromLocalInput(v("when")!.value), odometer: numOrNull(v("odo")!), engine_hours: v("hours") ? numOrNull(v("hours")!) : null,
          cost: numOrNull(v("cost")!), note: v("note")!.value });
        after("Service logged");
      } else if (form.dataset.edit) {
        await api("PUT", `/api/maintenance/items/${form.dataset.edit}`, {
          name: v("name")!.value, every_km: numOrNull(v("every_km")!), every_h: numOrNull(v("every_h")!),
          every_months: numOrNull(v("every_months")!), note: v("note")!.value });
        after("Saved");
      }
    } catch (err) { fail(err); }
  };
  root.querySelector<HTMLButtonElement>(".add")!.onclick = async () => {
    const name = prompt("Name of the service item (you can set the interval next)");
    if (!name) return;
    try {
      const it = await api<MaintItem>("POST", "/api/maintenance/items", { name, every_months: 12 });
      open = { id: it.id, mode: "edit" };
      await load();
    } catch (err) { fail(err); }
  };
  history.onclick = async (e) => {
    const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-undo]");
    if (!b || !confirm("Delete this service entry?")) return;
    try { await api("DELETE", `/api/maintenance/log/${b.dataset.undo}`); after("Entry deleted"); } catch (err) { fail(err); }
  };
  readForm.onsubmit = async (e) => {
    e.preventDefault();
    const odo = numOrNull(readForm.elements.namedItem("odo") as HTMLInputElement);
    const hours = numOrNull(readForm.elements.namedItem("hours") as HTMLInputElement);
    if (odo === null && hours === null) { toast("Type the odometer, the engine hours or both"); return; }
    try { showReadings(await api<Readings>("POST", "/api/readings", { odometer_km: odo, engine_hours: hours })); readForm.reset(); after("Readings updated"); }
    catch (err) { fail(err); }
  };

  return { show: load };
}
