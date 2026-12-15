import {useEffect, useId, useRef, useState} from "react";
import {Activity, Brain, Check, ChevronRight, FlaskConical, Gauge, History, KeyRound, Search, SlidersHorizontal, Wrench, X} from "lucide-react";
import {CheckpointsPanel, MemoryPanel, UsagePanel} from "./agent.jsx";
import {describeMetrics} from "../../agent-visualizer/metrics.js";
import * as ws from "./workspace.js";

export function Dialog({title, onClose, children, drawer = false}) {
  const ref = useRef(null);
  const titleId = useId();
  useEffect(() => {
    const node = ref.current;
    node.showModal();
    return () => node.close();
  }, []);
  return <dialog ref={ref} className={drawer ? "dialog drawer" : "dialog"} aria-labelledby={titleId}
    onCancel={e => { e.preventDefault(); onClose(); }} onClick={e => { if (e.target === ref.current) onClose(); }}>
    <div className="dialog-inner">
      <div className="dialog-heading"><h2 id={titleId}>{title}</h2>
        <button className="icon-button" aria-label="Close" onClick={onClose}><X size={19}/></button></div>
      {children}
    </div>
  </dialog>;
}

export function ConnectForm({onConnect, notice}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(e) {
    e.preventDefault();
    const token = e.currentTarget.elements.token.value.trim();
    if (busy || !token) return;
    setBusy(true);
    try { await onConnect(token); }
    catch (err) { setError(err.message); setBusy(false); }
  }
  return <form className="form-stack" onSubmit={submit}>
    <p>Run <code>novex web</code> in a terminal to open a signed-in browser, or paste the service token once.
      This browser then stays signed in for 30 days.</p>
    <label>Service token<input name="token" autoFocus type="password" autoComplete="off" required placeholder="Paste service token"/></label>
    {(error || notice) && <p className="error" role="alert">{error || notice}</p>}
    <button className="primary" disabled={busy}>{busy ? "Connecting…" : "Connect"}</button>
  </form>;
}

export function SearchChats({sessions, onChoose}) {
  const [query, setQuery] = useState("");
  const rows = sessions.filter(s => ws.titleOf(s).toLowerCase().includes(query.trim().toLowerCase()));
  return <><label className="search-field"><Search size={17}/><input autoFocus aria-label="Search conversations"
    value={query} onChange={e => setQuery(e.target.value)} placeholder="Search conversations…"/></label>
    <div className="result-list">{rows.map(s => <button key={s.id} onClick={() => onChoose(s.id)}>
      <span>{ws.titleOf(s)}</span><ChevronRight size={15}/></button>)}
      {!rows.length && <p className="subtle">{query ? "No matching conversations." : "No conversations yet."}</p>}</div></>;
}

export function ModelPanel({state}) {
  const current = state.profile.model || "";
  const defaultProvider = state.providers.find(p => current.startsWith(p.id + "/"))?.id || "";
  const [provider, setProvider] = useState(defaultProvider);
  const [selection, setSelection] = useState(current);
  const [filter, setFilter] = useState("");
  const [rows, setRows] = useState([]);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [replace, setReplace] = useState(false);
  const [reload, setReload] = useState(0);
  const info = state.providers.find(p => p.id === provider);
  const needsKey = !!info?.token_env && !info.ready;
  useEffect(() => {
    let active = true;
    setRows([]);
    if (!provider || needsKey) { setNotice(""); return; }
    setNotice("Loading models…");
    ws.api("/models/" + encodeURIComponent(provider)).then(models => {
      if (active) { setRows(models); setNotice(models.length + (models.length === 1 ? " model" : " models")); }
    }).catch(e => { if (active) setNotice(e.message); });
    return () => { active = false; };
  }, [provider, needsKey, reload]);
  async function save(e) {
    e.preventDefault();
    const field = e.currentTarget.elements.providerKey;
    setBusy(true);
    try {
      await ws.saveKey(provider, field.value.trim());
      field.value = "";
      setReplace(false);
      setReload(n => n + 1);
    } catch (err) { setNotice(err.message); }
    finally { setBusy(false); }
  }
  async function activate(e) {
    e.preventDefault();
    setBusy(true);
    try { await ws.useModel(selection.trim()); setNotice("Active model: " + selection.trim()); }
    catch (err) { setNotice(err.message); }
    finally { setBusy(false); }
  }
  const models = provider ? rows : [current, ...(state.profile.fallbacks || [])].filter(Boolean).map(id => ({id}));
  const visible = models.filter(m => (m.id + " " + (m.name || "")).toLowerCase().includes(filter.toLowerCase()));
  return <div className="form-stack">
    <label>Model provider<select value={provider} disabled={busy} onChange={e => {
      setProvider(e.target.value); setSelection(e.target.value ? "" : current); setFilter(""); setReplace(false);
    }}><option value="">Configured models</option>{state.providers.map(p => <option value={p.id} key={p.id}>{p.id}</option>)}</select></label>
    {info?.token_env && <div className="key-setup">{needsKey || replace ?
      <form onSubmit={save} key={provider} className="form-stack">{info.base_url && <small>{info.base_url}</small>}<label>Provider API key<input name="providerKey" type="password"
        autoComplete="off" required placeholder="Paste API key"/></label><button className="secondary" disabled={busy}><KeyRound size={15}/>Save key</button></form> :
      <button className="link-button" onClick={() => setReplace(true)}><KeyRound size={14}/>Replace configured key</button>}</div>}
    {!needsKey && <>
      {!!models.length && <><label className="search-field"><Search size={16}/><input aria-label="Filter models" placeholder="Filter models…"
        value={filter} onChange={e => setFilter(e.target.value)}/></label>
        <div className="result-list model-list">{visible.map(m => <button key={m.id} aria-pressed={selection === m.id}
          onClick={() => setSelection(m.id)}><span>{m.id}{m.usd_per_token && <small>USD/token · in {m.usd_per_token.prompt} / out {m.usd_per_token.completion}</small>}</span>
          {selection === m.id && <Check size={16}/>}</button>)}{!visible.length && <p className="subtle">No matching models.</p>}</div></>}
      <form className="form-stack" onSubmit={activate}><label>Primary model<input value={selection} placeholder="provider/model-id" required
        onChange={e => setSelection(e.target.value)}/></label><button className="primary" disabled={busy || !selection.trim()}>Use model</button></form></>}
    <output id="modelNotice" aria-live="polite">{notice}</output>
    <details><summary>Configuration JSON</summary><pre>{JSON.stringify(state.profile, null, 2)}</pre></details>
  </div>;
}

export function Details({state, session, onAction}) {
  const replay = state.replay;
  const event = replay?.rows[replay.index];
  const endAllowed = session && !replay && !session.archived && !["ended","uncertain"].includes(session.status) &&
    !(session.status === "executing" && session.pending?.policy === "confirm");
  return <div className="details-content">
    <section><h3><Activity/>Activity</h3><ol id="activity">{state.events.map(e =>
      <li key={e.sequence}><small>{e.sequence}</small>{e.kind}</li>)}</ol>
      {!state.events.length && <p className="subtle">No events yet.</p>}
      {session && <button className="secondary" onClick={() => ws.toggleReplay().catch(ws.warn)}><History size={16}/>
        {replay ? "Return to live" : "Replay session"}</button>}
      {replay && !!replay.rows.length && <label className="scrubber">Event <input type="range" id="scrub" min="0" max={replay.rows.length-1}
        value={replay.index} onChange={e => ws.scrub(Number(e.target.value))}/><small>{event.sequence} · {event.kind}</small></label>}</section>
    <section><h3><Gauge/>Usage and context</h3><UsagePanel state={state} session={session}/></section>
    <section><h3><Brain/>Session memory</h3><MemoryPanel session={session}/></section>
    <section><h3><History/>File checkpoints</h3><CheckpointsPanel session={session}/></section>
    <section><h3><SlidersHorizontal/>Session metrics</h3><p>{session ? describeMetrics(session) : "Choose a conversation to see metrics."}</p></section>
    <section><h3><Wrench/>Connected tools</h3>{state.tools.length ? state.tools.map(t => <p key={t.name}>{t.name} <small>{t.policy}</small></p>) :
      <p className="subtle">No tools configured.</p>}</section>
    <section><h3><FlaskConical/>Evaluation reports</h3>{state.reports.length ? state.reports.map(r =>
      <p key={r.name}>{r.name} · {r.passed}/{r.cases} passed</p>) : <p className="subtle">No evaluation runs recorded.</p>}</section>
    {endAllowed && <button className="secondary" onClick={() => onAction("end")}>End session</button>}
  </div>;
}

export function VoiceSettings({modes}) {
  const prefs = ws.voice.preferences;
  return <div className="form-stack">
    <label>Speech language<select defaultValue={prefs.language} onChange={e => { prefs.language = e.target.value; }}>
      <option value="en-US">English</option><option value="ar-LB">العربية اللبنانية</option><option value="ar-SA">العربية الفصحى</option></select></label>
    <label className="check"><input type="checkbox" defaultChecked={prefs.speak}
      onChange={e => { prefs.speak = e.target.checked; if (!prefs.speak) ws.voice.silence(); }}/>Speak replies</label>
    {modes.webrtc && <label className="check"><input type="checkbox" defaultChecked={prefs.rtc}
      onChange={e => { prefs.rtc = e.target.checked; }}/>WebRTC</label>}
    {modes.native && <label className="check"><input type="checkbox" defaultChecked={prefs.native}
      onChange={e => { prefs.native = e.target.checked; }}/>Native voice</label>}
  </div>;
}

// Account panel: approval notifications on this phone or computer.
export function PhoneNotifications() {
  const [status, setStatus] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const load = () => ws.notificationStatus().then(setStatus).catch(e => setMessage(e.status === 404 ? "" : e.message));
  useEffect(() => { load(); }, []);
  if (!status) return message ? <p className="subtle">{message}</p> : null;
  async function run(fn, done) {
    setBusy(true); setMessage("");
    try { await fn(); await load(); if (done) setMessage(done); } catch (e) { setMessage(e.message || String(e)); }
    finally { setBusy(false); }
  }
  return <section className="notifications" aria-label="Approval notifications">
    <h4>Approval notifications</h4>
    <p className="subtle">When Novex waits for your approval for {status.delay} seconds, this device gets a notification.
      It shows only the action and file name; tap it to review and approve.</p>
    {status.reason ? <p className="subtle" role="note">{status.reason}</p> :
      <label className="toggle"><input type="checkbox" checked={status.on} disabled={busy}
        onChange={e => run(e.target.checked ? ws.enableNotifications : ws.disableNotifications)}/>
        Notify me on this device</label>}
    {status.on && <button className="secondary" disabled={busy}
      onClick={() => run(ws.testNotification, "Test sent. It can take a few seconds to arrive.")}>Send a test notification</button>}
    <p className="subtle">{status.devices} {status.devices === 1 ? "device gets" : "devices get"} notifications.</p>
    {message && <p className="subtle" role="status">{message}</p>}
  </section>;
}
