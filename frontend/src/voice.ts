import { saveSettings, settings } from "./settings";

// Voice button: the iPad's speech recognition turns speech into text, dashd answers
// (common commands locally, the rest via Claude), and the reply is spoken back.
// Speech recognition needs a secure page (HTTPS, or localhost) and, on the iPad, usually a connection.
//
// On the Pi's own screen (the kiosk opens ?screen=pi) Chromium has no speech recognition, so if dashd
// runs with --pi-voice the Pi does it: dashd listens and speaks through a USB speakerphone.

type Rec = {
  lang: string; interimResults: boolean; continuous: boolean;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onerror: ((e: { error: string }) => void) | null; onend: (() => void) | null;
  start(): void; stop(): void; abort(): void;
};

const PAGE: Record<string, string> = {
  show_dash: "#dash", show_trips: "#trips", show_truck: "#truck", show_diagnostics: "#diag", show_settings: "#settings",
};

export function runAction(a: string): void {
  if (a in PAGE) location.hash = PAGE[a];
  else if (a.startsWith("view_")) { location.hash = "#dash"; window.dispatchEvent(new CustomEvent("glassdash:view", { detail: a.slice(5) })); }
  else if (a === "recenter" || a === "zoom_in" || a === "zoom_out") window.dispatchEvent(new CustomEvent("glassdash:map", { detail: a }));
  else if (a === "satellite_map") saveSettings({ basemap: "satellite" });
  else if (a === "street_map") saveSettings({ basemap: "street" });
}

export const onPiScreen = new URLSearchParams(location.search).get("screen") === "pi";
let piVoice = false;   // dashd listens and speaks through the Pi's speakerphone

/** Say something through the Pi's speakerphone (Pi screen only). False if the Pi can't speak. */
export function piSay(text: string): boolean {
  if (!piVoice) return false;
  void piSpeak(text);
  return true;
}
/** Resolves when the Pi has finished saying it. */
function piSpeak(text: string): Promise<unknown> {
  return fetch("/api/pivoice/say", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ text }) })
    .catch(() => {});
}

type Choice = { name: string; city: string; distance_m: number | null };
const km = (m: number | null) => m == null ? "" : m >= 10000 ? `${Math.round(m / 1000)} km` : m >= 1000 ? `${(m / 1000).toFixed(1)} km` : `${Math.round(m / 10) * 10} m`;

export async function mountVoice(wrap: HTMLElement): Promise<void> {
  // The Pi's own screen gets a voice button only when dashd has voice on (setup.sh --pi-voice).
  if (onPiScreen) {
    try { piVoice = (await (await fetch("/api/pivoice")).json()).enabled === true; } catch { piVoice = false; }
    if (!piVoice) return;
  }
  wrap.insertAdjacentHTML("beforeend", `
    <button id="voice" title="Talk to the dash" aria-label="Talk to the dash">
      <svg viewBox="0 0 24 24" width="34" height="34" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
        <rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>
    </button>
    <div id="voice-bubble" hidden><div class="heard"></div><div class="reply"></div><ol class="choices" hidden></ol>
      <form class="type"><input placeholder="or type a question" autocomplete="off"><button>Ask</button></form></div>`);
  const button = wrap.querySelector<HTMLButtonElement>("#voice")!;
  const bubble = wrap.querySelector<HTMLElement>("#voice-bubble")!;
  const heard = bubble.querySelector<HTMLElement>(".heard")!;
  const replyEl = bubble.querySelector<HTMLElement>(".reply")!;
  const choicesEl = bubble.querySelector<HTMLOListElement>(".choices")!;
  const form = bubble.querySelector<HTMLFormElement>("form")!;
  const typed = form.querySelector<HTMLInputElement>("input")!;
  const SR = (window as unknown as { SpeechRecognition?: new () => Rec; webkitSpeechRecognition?: new () => Rec })
    .SpeechRecognition ?? (window as unknown as { webkitSpeechRecognition?: new () => Rec }).webkitSpeechRecognition;
  let rec: Rec | null = null;
  let hideTimer: number | undefined;

  /** A hiccup while a list of places is up ("didn't hear anything") keeps the list, so the driver can still pick. */
  const show = (h: string, r: string, keep = false, keepList = false) => {
    bubble.hidden = false;
    if (!keepList) choicesEl.hidden = true;
    heard.textContent = h;
    replyEl.textContent = r;
    clearTimeout(hideTimer);
    if (!keep) hideTimer = window.setTimeout(() => { if (document.activeElement !== typed) bubble.hidden = true; }, 12000);
  };
  /** Say it (Pi speakerphone or the iPad's voice); then() runs when it has finished, or at once if silent. */
  const speak = (text: string, then?: () => void) => {
    if (!text || !settings.voice) { then?.(); return; }
    if (piVoice) { piSpeak(text).then(() => then?.()); return; }
    if (!("speechSynthesis" in window)) { then?.(); return; }
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "en-CA";
    if (then) { u.onend = () => then(); u.onerror = () => then(); }
    speechSynthesis.speak(u);
  };
  // After a question back ("Which one?"), listen again so the driver can just answer.
  const listenAgain = () => window.setTimeout(() => listen(true), 250);

  // Several places matched ("navigate to Best Buy"): list them; tap one, or say "the second one" / a town.
  function showChoices(said: string, reply: string, choices: Choice[]) {
    show(said, "Which one?", true);
    choicesEl.innerHTML = "";
    choices.forEach((c, i) => {
      const li = document.createElement("li");
      const b = document.createElement("button");
      b.type = "button";
      b.innerHTML = `<span class="n">${i + 1}</span><span class="what"></span><span class="far"></span>`;
      b.querySelector(".what")!.textContent = c.city ? `${c.name}, ${c.city}` : c.name;
      b.querySelector(".far")!.textContent = km(c.distance_m);
      b.onclick = () => send({ choice: i }, c.city ? `${c.name}, ${c.city}` : c.name);
      li.appendChild(b);
      choicesEl.appendChild(li);
    });
    choicesEl.hidden = false;
    hideTimer = window.setTimeout(() => { bubble.hidden = true; }, 90000); // dashd forgets the list after 90 s
    speak(reply, () => { if (!choicesEl.hidden) listenAgain(); });
  }

  async function send(body: { text?: string; choice?: number }, said: string) {
    show(`“${said}”`, "…", true);
    try {
      const r = await fetch("/api/assistant", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
      const out = r.ok ? await r.json() : { reply: "The dash didn't answer.", actions: [] };
      if (out.choices?.length) { showChoices(`“${said}”`, out.reply, out.choices); return; }
      show(`“${said}”`, out.reply, out.listen);
      speak(out.reply, out.listen ? listenAgain : undefined);
      for (const a of out.actions ?? []) runAction(a);
    } catch {
      show(`“${said}”`, "Can't reach the dash computer.");
    }
  }
  const ask = (text: string) => send({ text }, text);

  form.onsubmit = (e) => {
    e.preventDefault();
    const t = typed.value.trim();
    typed.value = "";
    if (t) ask(t);
  };

  let piListening = false;
  async function piListen() {
    if (piListening) { fetch("/api/pivoice/stop", { method: "POST" }).catch(() => {}); return; }
    piListening = true;
    button.classList.add("listening");
    heard.textContent = "Listening…";
    bubble.hidden = false;
    try {
      const r = await fetch("/api/pivoice/listen", { method: "POST" });
      const out = r.ok ? await r.json() : { text: "", error: "The dash didn't answer." };
      const listing = !choicesEl.hidden;
      if (out.text) ask(out.text); else show("", out.error || "I didn't catch that.", listing, listing);
    } catch {
      show("", "Can't reach the dash computer.");
    } finally {
      piListening = false;
      button.classList.remove("listening");
    }
  }

  /** Listen once. auto: started by the dash after a question, not by a tap (keeps the list on screen). */
  function listen(auto = false) {
    if (piVoice) { if (!auto || !piListening) piListen(); return; }
    if (rec) { if (!auto) rec.stop(); return; }
    if (!window.isSecureContext) {
      if (!auto) show("", "The microphone needs the dash opened over HTTPS. See the README: just https-cert. You can type below.", true);
      return;
    }
    if (!SR) { if (!auto) show("", "This browser has no speech recognition. You can type below.", true); return; }
    rec = new SR();
    rec.lang = "en-CA";
    rec.interimResults = true;
    rec.continuous = false;
    let finalText = "";
    button.classList.add("listening");
    heard.textContent = "Listening…";
    bubble.hidden = false;
    clearTimeout(hideTimer);
    rec.onresult = (e) => {
      let text = "";
      for (let i = 0; i < e.results.length; i++) {
        text += e.results[i][0].transcript;
        if (e.results[i].isFinal) finalText = text;
      }
      heard.textContent = text;
    };
    rec.onerror = (e) => {
      // Safari may not let the page start listening by itself: then the driver taps the mic to answer.
      const why = e.error === "not-allowed" ? (auto ? "Tap the mic to answer." : "Microphone permission was refused. Allow it for this site in Safari settings.")
        : e.error === "network" ? "Speech recognition needs a connection." : e.error === "no-speech" ? "I didn't hear anything." : `Speech error: ${e.error}`;
      const listing = !choicesEl.hidden;
      show("", why, auto || listing, listing);
    };
    rec.onend = () => {
      button.classList.remove("listening");
      rec = null;
      const t = finalText.trim() || heard.textContent?.replace(/^Listening…$/, "").trim();
      if (t) ask(t);
    };
    try { rec.start(); } catch { rec = null; button.classList.remove("listening"); }
  }

  button.onclick = () => {
    if (!piVoice && "speechSynthesis" in window) { speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance("")); } // unlock iPad speech
    listen();
  };
}
