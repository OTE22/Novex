// Spoken approvals. A fixed list of words is matched here in the page; no model interprets them.
// Every spoken choice is read back and needs a spoken "yes" before anything is sent.
const CHOICES = {
  approve: ["approve", "approved", "approve it", "approve this", "yes", "yes approve", "yes approve it", "go ahead", "do it"],
  skip: ["skip", "skip it", "skip this", "skip this one", "skip that"],
  cancel: ["cancel", "cancel it", "no", "stop", "reject", "reject it", "deny"],
};
const CONFIRM = ["yes", "yes please", "yes confirm", "confirm", "yes do it", "yes approve", "yes approve it", "yeah", "yep"];

export const normalize = text => String(text || "").toLowerCase().replace(/[^a-z' ]+/g, " ").replace(/\s+/g, " ").trim();
export function spokenChoice(text) {
  const said = normalize(text);
  for (const [action, phrases] of Object.entries(CHOICES)) if (phrases.includes(said)) return action;
  return null;
}
export const confirmed = text => CONFIRM.includes(normalize(text));

export const voiceSupported = () => !!(window.SpeechRecognition || window.webkitSpeechRecognition);

// One utterance, as text; "" on silence. Times out after `seconds`.
export function listen(seconds = 8, language = navigator.language || "en-US") {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) return Promise.reject(Error("This browser cannot listen for speech."));
  return new Promise((resolve, reject) => {
    const r = new Recognition();
    let heard = "", done = false;
    const finish = (value, error) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      try { r.abort(); } catch {}
      error ? reject(error) : resolve(value);
    };
    const timer = setTimeout(() => finish(heard), seconds * 1000);
    r.lang = language;
    r.interimResults = false;
    r.maxAlternatives = 1;
    r.onresult = e => { heard = e.results[0]?.[0]?.transcript || ""; finish(heard); };
    r.onerror = e => e.error === "no-speech" || e.error === "aborted" ? finish("") :
      finish("", Error(e.error === "not-allowed" ? "Allow the microphone to approve by voice." : "Speech recognition failed."));
    r.onend = () => finish(heard);
    r.start();
  });
}

// Speak a line and resolve when it has been said (or at once without speech output).
export function say(text) {
  return new Promise(resolve => {
    const synth = window.speechSynthesis;
    if (!synth || !window.SpeechSynthesisUtterance) return resolve();
    synth.cancel();
    const line = new SpeechSynthesisUtterance(text);
    const timer = setTimeout(resolve, 8000);
    line.onend = line.onerror = () => { clearTimeout(timer); resolve(); };
    synth.speak(line);
  });
}
