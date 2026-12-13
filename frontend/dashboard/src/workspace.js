import {eventData} from "../../session-monitor/events.js";
import {createVoice} from "../../audio/voice.js";

export const titleOf = session => session?.name ||
  session?.history?.find(message => message.role === "user" && message.content)?.content || "New chat";

const initial = {
  connected: false, sessions: [], session: null, events: [], replay: null, removed: false,
  profile: {}, providers: [], tools: [], reports: [], modes: {}, recording: false, partial: "", analyser: null, notice: "",
  progress: null, thought: null, account: null, restoring: false
};
export const MODES = ["manual", "accept-edits", "plan", "auto"];
export const ROUTES = ["off", "quality", "balanced", "economy", "local"];
export const modeOf = session => session?.plan_mode ? "plan" : session?.approval_mode || "manual";
let state = initial, credential = "", generation = 0, stream, retry, loginAttempt = 0, restoring = null;
const listeners = new Set();
const receipts = new Map();
export const subscribe = fn => { listeners.add(fn); return () => listeners.delete(fn); };
export const snapshot = () => state;
function update(changes) {
  state = {...state, ...changes};
  listeners.forEach(fn => fn());
}
export const warn = err => update({notice: err?.message || String(err || "")});

// The browser signs in once through /auth/login or a terminal link; the service then keeps an
// HttpOnly cookie, so the page never stores the token. A bearer token is sent only if one was set.
const auth = (token = credential) => token ? {Authorization: "Bearer " + token} : {};
async function request(path, {body, method, signal, token = credential} = {}) {
  const headers = auth(token);
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, {method: method || (body === undefined ? "GET" : "POST"),
    headers, signal, body: body === undefined ? undefined : JSON.stringify(body), redirect: "error"});
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    let message = typeof data.detail === "string" ? data.detail : "Request failed (" + res.status + ").";
    if (path.endsWith("/key")) {
      message = res.status === 404 ? "Restart the updated Novex service to enable provider key setup." :
        "Could not save the provider key. Check operator access and key format.";
    }
    const error = Error(message);
    error.status = res.status;
    throw error;
  }
  return res.json();
}
export const api = (path, body, method) => request(path, {body, method});

export async function refreshSessions() {
  if (!state.connected) return;
  const attempt = loginAttempt, before = state.sessions;
  const sessions = await api("/sessions");
  if (attempt === loginAttempt && before === state.sessions) update({sessions});
}

async function command(path, body) {
  const key = JSON.stringify([path, body]);
  // Persist only a digest and an opaque command ID until the receipt arrives.
  let slot, saved;
  try {
    const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key));
    slot = "novex.pending." + btoa(String.fromCharCode(...new Uint8Array(bytes)));
    saved = sessionStorage.getItem(slot);
  } catch { /* Storage can be disabled. In-memory retries still use the original ID. */ }
  const id = receipts.get(key) || saved || crypto.randomUUID();
  receipts.set(key, id);
  try { if (slot) sessionStorage.setItem(slot, id); } catch {}
  function forget() {
    receipts.delete(key);
    try { if (slot && sessionStorage.getItem(slot) === id) sessionStorage.removeItem(slot); } catch {}
  }
  try {
    const send = () => api(path, {...body, command_id: id});
    const result = await send().catch(error => {
      if ((error.status && ![502, 503, 504].includes(error.status)) || receipts.get(key) !== id) throw error;
      return send();
    });
    forget();
    return result;
  } catch (e) {
    if (e.status && e.status < 500) forget();
    throw e;
  }
}

const learningCommand = /^\/(rate|feedback|reflect|learn|learning|improvements|regressions|rollback)(\s|$)/;
export const voice = createVoice({current: () => state.session, api, token: () => credential,
  submit: text => learningCommand.test(text.trim()) ? Promise.reject(Error("Type learning commands to confirm them.")) : send(text),
  update, warn});
function invalidate() {
  generation++;
  stream?.abort();
  clearTimeout(retry);
  voice.reset();
  return generation;
}
function apply(session) {
  if (session.id !== state.session?.id || state.replay || session.sequence < state.session.sequence) return;
  update({session, sessions: state.sessions.map(row => row.id === session.id ? session : row)});
}
function link(id) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("session", id);
  else url.searchParams.delete("session");
  history.replaceState(null, "", url);
}
function activate(session, g) {
  if (g !== generation) return;
  update({session, events: [], replay: null, removed: false, progress: null, thought: null});
  link(session.id);
  follow(g, session.id, session.sequence, 0);
}
export async function choose(id) {
  const g = invalidate();
  update({session: null, replay: null, events: [], removed: false});
  activate(await api("/sessions/" + encodeURIComponent(id)), g);
}
export async function newChat() {
  const g = invalidate();
  update({session: null, replay: null, events: [], removed: false});
  const session = await command("/sessions", {timezone: Intl.DateTimeFormat().resolvedOptions().timeZone});
  if (g !== generation) return;
  update({sessions: [session, ...state.sessions.filter(s => s.id !== session.id)]});
  activate(session, g);
  return session;
}
export async function signIn(token) {
  const res = await fetch("/auth/login", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({token}), redirect: "error"});
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw Error(typeof data.detail === "string" ? data.detail : "Sign-in failed (" + res.status + ").");
  }
}
// Resume a cookie sign-in when the page opens. Until it settles the page is "restoring", not signed
// out, so a message typed meanwhile waits for it instead of asking for a token.
export function restore() {
  restoring = (async () => {
    update({restoring: true});
    try {
      const res = await fetch("/auth/session", {redirect: "error"}).catch(() => null);
      if (!res?.ok) return false;
      await connect();
      return true;
    } finally { update({restoring: false}); }
  })();
  return restoring;
}
// Resolves once any sign-in restore in progress has finished; true when the page is connected.
export async function ready() {
  if (restoring) await restoring.catch(() => {});
  return state.connected;
}
export async function connect(token, fresh = false) {
  if (token) await signIn(token);
  const attempt = ++loginAttempt;
  const get = path => request(path, {token: ""});
  // Tool discovery asks every MCP server and can take seconds, so it loads after the page is usable.
  const [sessions, profile, modes, providers] = await Promise.all(
    ["/sessions", "/configuration", "/speech", "/models"].map(get));
  if (attempt !== loginAttempt) return;
  credential = "";
  update({connected: true, sessions, profile, modes, providers, notice: ""});
  Promise.all(["/tools", "/evaluations"].map(get)).then(([tools, reports]) => {
    if (attempt === loginAttempt) update({tools, reports});
  }).catch(warn);
  const requested = new URLSearchParams(location.search).get("session");
  if (requested && !sessions.some(s => s.id === requested)) {
    warn(Error("The linked conversation is unavailable. Choose an accessible chat."));
  } else if (requested || (!fresh && sessions.length)) await choose(requested || sessions[0].id);
}
export function disconnect() {
  ++loginAttempt;
  invalidate();
  receipts.clear();
  try {
    for (const k of Object.keys(sessionStorage)) if (k.startsWith("novex.pending.")) sessionStorage.removeItem(k);
  } catch {}
  credential = "";
  link(null);
  update(initial);
  fetch("/auth/logout", {method: "POST", redirect: "error"}).catch(() => {});
}
async function follow(g, id, initialSequence, after) {
  if (g !== generation) return;
  stream = new AbortController();
  async function removed() {
    invalidate();
    link(null);
    update({session: null, removed: true, events: [], sessions: state.sessions.filter(s => s.id !== id)});
  }
  try {
    const res = await fetch("/sessions/" + id + "/live?after=" + after,
      {headers: auth(), signal: stream.signal, redirect: "error"});
    if (g !== generation) return;
    if (res.status === 404) { await removed(); return; }
    if (!res.ok) throw Error("Conversation stream unavailable.");
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    while (g === generation) {
      const {value, done} = await reader.read();
      if (done || g !== generation) break;
      buffer += value;
      let end;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        const event = eventData(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        if (!event) continue;
        if (event.kind === "session_removed") { await removed(); return; }
        if (event.kind === "progress") { showProgress(event.progress); continue; }
        if (event.sequence <= after) continue;
        after = event.sequence;
        update({events: [...state.events.slice(-249), {sequence: after, kind: event.kind}]});
        apply(event.state);
        if (after > initialSequence) voice.onEvent(event, state.modes);
      }
    }
  } catch (err) { if (g === generation && err.name !== "AbortError") warn(err); }
  if (g === generation) retry = setTimeout(() => follow(g, id, initialSequence, after), 500);
}
function showProgress(progress) {
  if (!progress || state.replay) return;
  // Keep the finished call's thinking so the transcript can show "Thought for Ns" after it ends.
  const thought = progress.thinking_chars ? progress : state.thought;
  update({progress, thought});
}
export async function setMode(session, mode) {
  if (!MODES.includes(mode)) throw Error("Unknown mode.");
  const result = await command("/sessions/" + session.id + "/manage", {action: "mode", value: mode, revision: session.revision});
  apply(result);
  return result;
}
export async function setRouting(session, value) {
  if (!ROUTES.includes(value)) throw Error("Unknown routing choice.");
  apply(await command("/sessions/" + session.id + "/manage", {action: "routing", value, revision: session.revision}));
}
export async function raiseBudget(session) {
  apply(await command("/sessions/" + session.id + "/manage", {action: "budget", value: "raise", revision: session.revision}));
}
export async function approveAndSwitch(session, mode) {
  const updated = await setMode(session, mode);
  apply(await command("/sessions/" + session.id + "/decisions", {action: "approve", revision: updated.revision}));
}
export async function refreshAccount() {
  const account = await api("/configuration/account").catch(() => null);
  update({account});
}
export async function compact(session) {
  apply(await command("/sessions/" + session.id + "/compact", {revision: session.revision}));
}
export async function send(text) {
  if (!text.trim() || !state.connected || state.replay) return;
  const session = state.session || await newChat();
  if (!session || state.session?.id !== session.id) return;
  if (learningCommand.test(text.trim())) {
    await learning(session, text);
    return session.id;
  }
  voice.interrupt();
  const result = await command("/sessions/" + session.id + "/turns", {text, revision: session.revision});
  update({thought: null});
  apply(result);
  return session.id;
}
export async function learning(session, text) {
  if (!learningCommand.test(text.trim()) || state.session?.id !== session.id ||
      state.session.revision !== session.revision || state.replay) {
    throw Error("This conversation changed. Review the latest session.");
  }
  apply(await command("/sessions/" + session.id + "/turns", {text, revision: session.revision}));
}
export async function refreshTools() {
  const id = state.session?.id;
  const selection = state.session?.shared_path?.path;
  const tools = await api(id ? "/tools?session=" + encodeURIComponent(id) : "/tools");
  if (id === state.session?.id && selection === state.session?.shared_path?.path) update({tools});
}
export async function act(session, action) {
  if (state.session?.id !== session.id || state.session.revision !== session.revision || state.replay) {
    throw Error("This conversation changed. Check its current state before continuing.");
  }
  const ending = action === "end";
  const result = await command("/sessions/" + session.id + (ending ? "/end" : "/decisions"),
    ending ? {revision: session.revision} : {action, revision: session.revision});
  apply(result);
  if (ending && state.session?.id === session.id) voice.reset();
}
export async function rewind(session, turn) {
  if (state.session?.id !== session.id || state.session.revision !== session.revision || state.replay) {
    throw Error("This conversation changed. Check its current state before continuing.");
  }
  apply(await command("/sessions/" + session.id + "/rewind", {turn, revision: session.revision}));
}
export async function toggleReplay() {
  const session = state.session;
  if (!session) return;
  if (state.replay) return choose(session.id);
  const g = invalidate();
  update({replay: {rows: [], index: 0}});
  const rows = [];
  try {
    let after = 0;
    while (after < session.sequence) {
      const page = await api("/sessions/" + session.id + "/events?after=" + after);
      if (g !== generation) return;
      if (!page.length || page.at(-1).sequence <= after) break;
      rows.push(...page.filter(e => e.sequence <= session.sequence));
      after = page.at(-1).sequence;
    }
    update({replay: {rows, index: 0}});
  } catch (err) { if (g === generation) { await choose(session.id); throw err; } }
}
export const scrub = index => update({replay: {...state.replay, index}});
export async function useModel(selection) {
  const attempt = loginAttempt;
  const profile = await api("/configuration/model", {model: selection});
  if (attempt === loginAttempt) update({profile});
}
export async function saveKey(provider, key) {
  if (!window.isSecureContext) throw Error("Open Novex on HTTPS or localhost to enter a provider key.");
  const attempt = loginAttempt;
  await api("/configuration/providers/" + encodeURIComponent(provider) + "/key", {key}, "PUT");
  if (attempt === loginAttempt) update({providers: state.providers.map(p => p.id === provider ? {...p, ready: true} : p)});
}
const previews = new Map();
export const isImage = artifact => /\.(png|jpe?g|webp)$/i.test(artifact?.name || "");
export async function artifactPreview(sid, artifact) {
  const key = sid + "/" + artifact.id;
  if (!previews.has(key)) {
    previews.set(key, fetch("/sessions/" + sid + "/artifacts/" + encodeURIComponent(artifact.id), {headers: auth(), redirect: "error"})
      .then(r => { if (!r.ok) throw Error("Screenshot unavailable."); return r.blob(); })
      .then(blob => URL.createObjectURL(blob.type ? blob : new Blob([blob], {type: "image/png"})))
      .catch(e => { previews.delete(key); throw e; }));
  }
  return previews.get(key);
}
export async function downloadArtifact(sid, artifact) {
  const response = await fetch("/sessions/" + sid + "/artifacts/" + encodeURIComponent(artifact.id),
    {headers: auth(), redirect: "error"});
  if (!response.ok) throw Error("Artifact unavailable.");
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = artifact.name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
