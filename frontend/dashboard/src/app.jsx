import {Fragment, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore} from "react";
import {createRoot} from "react-dom/client";
import Markdown from "react-markdown";
import {Activity, ArrowDownToLine, ArrowUp, AudioLines, BookOpen, ChevronDown, ChevronUp,
  CircleUserRound, ClipboardList, Code2, CornerDownLeft, Feather, ImagePlus, MessageSquare, Mic, PanelLeft,
  PenLine, Search, Settings2, Square, Wrench, X} from "lucide-react";
import {ConnectForm, Details, Dialog, ModelPanel, PhoneNotifications, SearchChats, VoiceSettings} from "./panels.jsx";
import {ApprovalCard, ModePicker, PhoneApproval, RoutingPicker, Thinking, ToolStep, TurnSummary, UsageFooter, Working, timeline} from "./agent.jsx";
import * as ws from "./workspace.js";

const mount = document.getElementById("root");
const name = mount.dataset.agent;
const markdownComponents = {
  img: ({src, alt}) => src ? <a href={src}>{alt || "Open image"}</a> : <span>{alt}</span>
};
const starters = [
  {label: "Write something", icon: Feather, color: "jade", prompt: "Help me draft "},
  {label: "Explore an idea", icon: BookOpen, color: "violet", prompt: "Help me understand "},
  {label: "Write code", icon: Code2, color: "blue", prompt: "Help me write code that "},
  {label: "Make a plan", icon: ClipboardList, color: "ochre", prompt: "Help me plan "}
];

function Mark({large = false}) {
  return <span aria-hidden="true" className={"mark" + (large ? " large" : "")}>
    {[0,1,2,3,4,5].map(i => <i key={i} style={{"--angle": i * 60 + "deg"}}/>)}</span>;
}
function Sidebar({state, open, close, onNew, onSearch, onChoose, onAccount}) {
  return <>{open && <button className="sidebar-scrim" aria-label="Close sidebar" onClick={close}/>}
    <aside className={"sidebar" + (open ? " expanded" : "")} aria-label="Conversation navigation" inert={!open}>
      <div className="brand"><Mark/><strong id="agentName">{name}</strong>
        <button className="icon-button" title="Collapse sidebar" aria-label="Collapse sidebar" onClick={close}><PanelLeft size={18}/></button></div>
      <div className="nav-actions">
        <button className="new-chat" aria-label="New session" onClick={onNew}><PenLine size={18}/>New chat</button>
        <button onClick={onSearch}><Search size={18}/>Search chats<kbd>Ctrl K</kbd></button>
      </div>
      <nav className="history" aria-label="Chat history"><h2>Conversations</h2>
        {state.sessions.map(s => <button key={s.id} className={s.id === state.session?.id ? "active" : ""} onClick={() => onChoose(s.id)}>
          <MessageSquare size={15}/><span>{ws.titleOf(s)}</span></button>)}
        {!state.sessions.length && <p>{state.connected ? "No conversations yet." : "Connect to see your chats."}</p>}</nav>
      <button className="account" aria-label={state.connected ? "Workspace connection" : "Connect to service"} onClick={onAccount}>
        <span className="account-icon"><CircleUserRound size={21}/></span><span><b>Workspace</b><small>
          <i className={state.connected ? "dot online" : "dot"}/>{state.connected ? "Connected" : "Connect to service"}</small></span><ChevronUp size={15}/></button>
    </aside></>;
}
function Waveform({analyser}) {
  const ref = useRef(null);
  useEffect(() => {
    if (!analyser) return;
    const canvas = ref.current, ctx = canvas.getContext("2d");
    const samples = new Uint8Array(256);
    let frame;
    function draw() {
      analyser.getByteTimeDomainData(samples);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.beginPath();
      samples.forEach((sample, i) => {
        const x = i * canvas.width / samples.length, y = sample * canvas.height / 256;
        if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
      });
      ctx.strokeStyle = "#18705a"; ctx.stroke();
      frame = requestAnimationFrame(draw);
    }
    draw();
    return () => cancelAnimationFrame(frame);
  }, [analyser]);
  return <canvas ref={ref} width={180} height={24} aria-label="Microphone input level"/>;
}
function Composer({draft, setDraft, input, onSend, onVoice, onPanel, state, busy, cancel, session, images, setImages}) {
  const picker = useRef(null);
  const [dragging, setDragging] = useState(false);
  async function attach(files) {
    const chosen = [...files].filter(f => f.type.startsWith("image/"));
    if (!chosen.length) return false;
    if (images.length + chosen.length > ws.MAX_IMAGES) { ws.warn(Error(`Attach at most ${ws.MAX_IMAGES} images to one message.`)); return true; }
    try {
      const read = await Promise.all(chosen.map(ws.readImage));
      setImages(current => [...current, ...read].slice(0, ws.MAX_IMAGES));
    } catch (e) { ws.warn(e); }
    return true;
  }
  function remove(index) {
    setImages(current => { URL.revokeObjectURL(current[index]?.url); return current.filter((_, i) => i !== index); });
  }
  useLayoutEffect(() => {
    if (input.current) {
      input.current.style.height = "auto";
      input.current.style.height = Math.min(input.current.scrollHeight, 160) + "px";
    }
  }, [draft, input]);
  return <form id="compose" className={"composer" + (dragging ? " dragging" : "")} onSubmit={e => { e.preventDefault(); onSend(); }}
    onDragOver={e => { if ([...e.dataTransfer.items].some(i => i.type.startsWith("image/"))) { e.preventDefault(); setDragging(true); } }}
    onDragLeave={() => setDragging(false)}
    onDrop={e => { setDragging(false); if (e.dataTransfer.files.length) { e.preventDefault(); attach(e.dataTransfer.files); } }}>
    {images.length > 0 && <div className="attachments" aria-label="Attached images">
      {images.map((image, i) => <figure key={image.url} className="attachment">
        <img src={image.url} alt={image.name}/>
        <button type="button" className="remove" aria-label={"Remove " + image.name} title="Remove"
          onClick={() => remove(i)}><X size={13}/></button></figure>)}</div>}
    <textarea ref={input} aria-label="Message" rows="1" placeholder={"Message " + name + "…"} value={draft}
      onPaste={e => { if (e.clipboardData.files.length && [...e.clipboardData.files].some(f => f.type.startsWith("image/"))) {
        e.preventDefault(); attach(e.clipboardData.files); } }}
      onChange={e => setDraft(e.target.value)} onKeyDown={e => {
        if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
          e.preventDefault(); onSend();
        }
        if (e.key === "Tab" && e.shiftKey && session) {
          e.preventDefault();
          const next = ws.MODES[(ws.MODES.indexOf(ws.modeOf(session)) + 1) % ws.MODES.length];
          ws.setMode(session, next).catch(ws.warn);
        }
        if (e.key === "Escape" && cancel && !draft) { e.preventDefault(); cancel(); }
      }}/>
    {state.recording && <div className="recording" role="status"><i className="dot online"/>Listening
      <Waveform analyser={state.analyser}/><span>{state.partial}</span></div>}
    <div className="composer-controls">
      <ModePicker session={session}/>
      <RoutingPicker session={session}/>
      <button type="button" className="tools-button" onClick={() => onPanel("details")}><Wrench size={15}/>Tools</button>
      <button type="button" className="icon-button attach" aria-label="Attach images" title="Attach images (or paste or drop them)"
        onClick={() => picker.current?.click()}><ImagePlus size={17}/></button>
      <input ref={picker} type="file" accept={ws.IMAGE_TYPES.join(",")} multiple hidden
        onChange={e => { attach(e.target.files); e.target.value = ""; }}/>
      <button type="button" className="icon-button voice-settings" title="Voice settings" aria-label="Voice settings"
        onClick={() => onPanel("voice")}><Settings2 size={17}/></button>
      <div className="grow"/>
      <button type="button" className={"icon-button mic" + (state.recording ? " recording-on" : "")}
        aria-label={state.recording ? "Stop voice" : "Start voice"} title={state.recording ? "Stop voice" : "Start voice"}
        onClick={onVoice}>{state.recording ? <AudioLines size={19}/> : <Mic size={18}/>}</button>
      {cancel && !draft.trim() && !images.length ? <button className="send" type="button" aria-label="Cancel task" title="Cancel task" onClick={cancel}><Square size={14}/></button> :
        <button className="send" aria-label="Send" title="Send message" disabled={busy || (!draft.trim() && !images.length)}><ArrowUp size={21}/></button>}
    </div>
  </form>;
}
function ArtifactImage({sid, artifact}) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    let live = true;
    ws.artifactPreview(sid, artifact).then(u => live && setUrl(u)).catch(() => {});
    return () => { live = false; };
  }, [sid, artifact.id]);
  return url ? <figure className="artifact-image"><img src={url} alt={"Screenshot " + artifact.name}/>
    <figcaption>{artifact.name}</figcaption></figure> : null;
}
function SentImages({sid, items}) {
  if (!items.length) return null;
  return <div className="sent-images">{items.map(a => <SentImage key={a.id} sid={sid} artifact={a}/>)}</div>;
}
function SentImage({sid, artifact}) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    let live = true;
    ws.artifactPreview(sid, artifact).then(u => live && setUrl(u)).catch(() => {});
    return () => { live = false; };
  }, [sid, artifact.id]);
  return url ? <img src={url} alt={"Attached " + artifact.name}/> : null;
}
// Artifact IDs are "<tool call id>-<index>", so each file belongs to the step that produced it.
function artifactsOf(session, callId) {
  return (session.artifacts || []).filter(a => typeof a.id === "string" && a.id.slice(0, a.id.lastIndexOf("-")) === callId);
}
function Artifacts({sid, items}) {
  if (!items.length) return null;
  return <div className="artifacts">
    {items.filter(ws.isImage).map(a => <ArtifactImage key={"img" + a.id} sid={sid} artifact={a}/>)}
    {items.map(a => <button className="secondary" key={a.id} onClick={() => ws.downloadArtifact(sid, a).catch(ws.warn)}>
      <ArrowDownToLine size={16}/>Download {a.name}</button>)}
  </div>;
}
function SessionFeedback({session}) {
  const [rating, setRating] = useState("");
  const [reason, setReason] = useState("");
  const [detail, setDetail] = useState("");
  const [busy, setBusy] = useState(false);
  const report = session.learning_result?.revision === session.revision ? session.learning_result : null;
  const canRate = session.turn_started_ns && session.rated_turn !== session.turn_started_ns &&
    !session.remote_turn && !session.learning_detached && !session.archived &&
    ["done","failed","cancelled","ended"].includes(session.status);
  async function send(text) {
    if (busy) return;
    setBusy(true);
    try { await ws.learning(session, text); }
    catch (e) { ws.warn(e); }
    finally { setBusy(false); }
  }
  if (!report && !canRate) return null;
  return <section aria-label="Session feedback" className="session-feedback">
    {canRate && <>
      <strong>How was this session?</strong>
      <div className="rating-options">
        {["bad", "fine", "good"].map(value => <button key={value} aria-pressed={rating === value}
          disabled={busy} onClick={() => setRating(value)}>{value[0].toUpperCase() + value.slice(1)}</button>)}
        <button disabled={busy} onClick={() => send("/rate skip")}>Skip</button>
      </div>
      {rating && <form onSubmit={e => {e.preventDefault(); send(["/rate", rating, reason, detail.trim()].filter(Boolean).join(" "));}}>
        <select aria-label="Feedback reason" value={reason} onChange={e => setReason(e.target.value)}>
          <option value="">Optional reason</option>
          {Object.entries({accuracy:"Accuracy",tools:"Tool choice",execution:"Execution",instructions:"Following instructions",
            speed:"Speed",tokens:"Token use",permissions:"Permissions",verify:"Verification",other:"Other"}).map(
              ([key,label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <input aria-label="Optional feedback" maxLength={300} placeholder="Optional explanation" value={detail}
          onChange={e => setDetail(e.target.value)}/>
        <button disabled={busy}>Save rating</button>
        <small>Your wording is discarded after classification. Only reviewed lessons change future guidance.</small>
      </form>}
    </>}
    {report && <div className="learning-report">
      <strong>{report.summary}</strong> <small>{report.scope}</small>
      {["facts","ratings","issues"].map(k => report[k] && <p key={k}>{Object.entries(report[k]).map(
        ([key,val]) => key.replaceAll("_"," ") + " " + val).join(" · ")}</p>)}
      {report.lines?.map((line, i) => <p key={"l" + i}>{line}</p>)}
      {report.recurring?.length > 0 && <p>Recurring · {report.recurring.join(", ")}</p>}
      {report.history?.map(r => <p key={r.version}>v{r.version} · {r.rating || r.status} · {r.reason}</p>)}
      {report.items.map(r => <div key={r.id} className="lesson">
        <small>{r.reason} · {r.status} · v{r.version} · {r.id}</small>
        <p>{r.advice}</p>
        {Object.keys(r.checks).length > 0 && <p>Passed checks · {Object.keys(r.checks).join(", ")}</p>}
        {r.status === "draft" && !r.stale && <button disabled={busy} onClick={() => send("/learn test " + r.id)}>
          Run offline Docker checks · python:3.12-slim</button>}
        {r.status === "tested" && !r.stale && <button disabled={busy} onClick={() => send("/learn approve " + r.id)}>
          Approve guidance for matching tasks</button>}
        {["draft","tested"].includes(r.status) && <button disabled={busy} onClick={() => send("/learn reject " + r.id)}>Reject</button>}
        {r.status === "active" && <button disabled={busy} onClick={() => send("/rollback " + r.id)}>Roll back</button>}
      </div>)}
    </div>}
  </section>;
}

function Transcript({session, replay, onAction, conversation, progress, thought}) {
  const stick = useRef(true);
  // Files whose step is no longer in the visible history (for example after compaction) are listed at the end.
  const shownCalls = new Set(conversation.filter(m => m.type === "tool").map(m => m.id));
  const unplaced = (session.artifacts || []).filter(a => !shownCalls.has(String(a.id).slice(0, String(a.id).lastIndexOf("-"))));
  const log = useRef(null);
  useLayoutEffect(() => { stick.current = true; }, [session.id, replay?.index]);
  useLayoutEffect(() => {
    if (stick.current && log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [session, replay]);
  return <div ref={log} className="scroll-log" onScroll={() => {
    const node = log.current;
    stick.current = node.scrollHeight - node.scrollTop - node.clientHeight < 75;
  }}><div id="conversation" className="thread" aria-label="Conversation" role="log" aria-live="polite">
    {conversation.map((m, i) => m.type === "user" ? <Fragment key={i}><article className="user-message" aria-label="You">{m.text}</article>
        <SentImages sid={session.id} items={(session.attached_images || []).filter(a => a.message === m.index)}/></Fragment> :
      m.type === "tool" ? <Fragment key={m.id || i}><ToolStep row={m} helpers={session.helpers} findings={session.findings}/>
        <Artifacts sid={session.id} items={artifactsOf(session, m.id)}/></Fragment> :
      <article className="assistant-message" key={i}><div className="speaker"><Mark/>{name}</div><div className="prose"><Markdown components={markdownComponents}>{m.text}</Markdown></div></article>)}
    {!replay && <Thinking progress={progress} thought={thought} live={!!progress?.active}/>}
    {session.fragment && session.status === "queued" && <div className="prose"><Markdown components={markdownComponents}>{session.fragment}</Markdown></div>}
    {!replay && <Working session={session} progress={progress}/>}
    {!replay && <TurnSummary session={session}/>}
    {["failed","uncertain"].includes(session.status) || (session.direct && session.status === "done") ?
      <div className="result-note">{session.message}</div> : null}
    {!replay && <SessionFeedback key={session.id + "/" + session.turn_started_ns} session={session}/>}
    <Artifacts sid={session.id} items={unplaced}/>
    {!replay && session.status === "uncertain" && <div className="approval-card">
      <strong>Check the outcome of {session.pending?.tool} before continuing.</strong>
      <pre>{JSON.stringify(session.pending?.arguments, null, 2)}</pre>
      <button className="secondary" onClick={() => onAction("reconcile")}>I checked the outcome. Continue without retrying</button>
    </div>}
    {!replay && session.status === "awaiting_approval" && <ApprovalCard session={session} onAction={onAction}/>}
  </div></div>;
}

function App() {
  const state = useSyncExternalStore(ws.subscribe, ws.snapshot);
  const [sidebar, setSidebar] = useState(() => !matchMedia("(max-width: 760px)").matches);
  const [panel, setPanel] = useState("");
  // Opened from an approval notification: show the waiting action full screen.
  const [phone, setPhone] = useState(() => new URLSearchParams(location.search).get("approve") === "1");
  const [draft, setDraft] = useState("");
  const [images, setImages] = useState([]);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false), intent = useRef(""), input = useRef(null);
  const replay = state.replay;
  const session = replay?.rows[replay.index]?.state || state.session;
  const history = timeline(session?.history);
  const empty = !replay && !history.length && !session?.learning_result && !session?.fragment && !session?.pending && !session?.artifacts?.length &&
    (!session || (!session.archived && ["ready","listening"].includes(session.status)));
  const canCompose = !replay && !session?.archived && session?.status !== "ended";
  useEffect(() => {
    if (panel === "details" && state.connected) ws.refreshTools().catch(ws.warn);
  }, [panel, state.connected, state.session?.id, state.session?.shared_path?.path]);
  const canCancel = ["queued","approved"].includes(session?.status) || (session?.status === "executing" && session?.pending?.policy === "read");
  function closeMobile() { if (matchMedia("(max-width: 760px)").matches) setSidebar(false); }
  function open(target) {
    closeMobile();
    // Read the live store: after an await the rendered state is stale.
    const now = ws.snapshot();
    if (!now.connected && now.restoring) {
      // The cookie sign-in is still being checked: wait for it rather than asking for a token.
      ws.ready().then(() => open(target)).catch(ws.warn);
      return;
    }
    if (!now.connected) { intent.current = target; setPanel("connect"); }
    else {
      setPanel(target);
      if (target === "search") ws.refreshSessions().catch(ws.warn);
    }
  }
  function choose(id) { setDraft(""); setPanel(""); closeMobile(); ws.choose(id).catch(ws.warn); }
  async function newChat() {
    if (!state.connected) { open("new"); return; }
    if (pending.current) return;
    pending.current = true;
    setPanel(""); closeMobile();
    try { await ws.newChat(); setDraft(""); input.current?.focus(); } catch (e) { ws.warn(e); }
    finally { pending.current = false; }
  }
  useEffect(() => {
    // A sign-in that finishes on its own (saved cookie) closes a token prompt opened meanwhile.
    if (state.connected && panel === "connect") {
      const target = intent.current;
      intent.current = "";
      setPanel(["models","details","voice","search"].includes(target) ? target : "");
    }
  }, [state.connected]);
  useEffect(() => {
    const url = new URL(location.href);
    const expired = url.searchParams.get("signin") === "expired";
    if (expired) {
      url.searchParams.delete("signin");
      window.history.replaceState(null, "", url);
      ws.warn(Error("That sign-in link has expired or was already used. Each link works once, within five minutes. Run novex web, or novex web --qr for a phone, to get a new one."));
    }
    // A signed-out browser that arrived with a spent link goes straight to sign-in, with the reason shown there.
    ws.restore().then(() => { if (expired && !ws.snapshot().connected) setPanel("connect"); }).catch(ws.warn);
  }, []);
  useEffect(() => {
    const resize = e => setSidebar(!e.matches);
    const mq = matchMedia("(max-width: 760px)");
    mq.addEventListener("change", resize);
    const refresh = () => ws.refreshSessions().catch(ws.warn);
    window.addEventListener("focus", refresh);
    return () => {
      mq.removeEventListener("change", resize);
      window.removeEventListener("focus", refresh);
    };
  }, []);
  useEffect(() => {
    const keydown = e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); open("search"); }
      if (e.key === "Escape" && !panel) closeMobile();
    };
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, [panel, state.connected]);
  async function login(token) {
    const target = intent.current;
    await ws.connect(token, target === "new" || target === "send" || !!draft);
    ws.warn("");  // a sign-in notice such as an expired link no longer applies
    if (target === "new") { await ws.newChat(); setDraft(""); }
    setPanel(["models","details","voice","search"].includes(target) ? target : "");
    intent.current = "";
  }
  async function send() {
    if ((!draft.trim() && !images.length) || pending.current) return;
    if (!ws.snapshot().connected && ws.snapshot().restoring) {
      // Enter pressed while the saved sign-in is still loading: send once it is ready.
      pending.current = true; setBusy(true);
      const connected = await ws.ready();
      pending.current = false; setBusy(false);
      if (!connected) { open("send"); return; }
    }
    if (!ws.snapshot().connected) { open("send"); return; }
    const text = draft, sent = images;
    pending.current = true; setBusy(true);
    try {
      const sid = await ws.send(text, sent);
      if (sid && ws.snapshot().session?.id === sid) {
        setDraft(value => value === text ? "" : value);
        setImages(current => { if (current !== sent) return current; sent.forEach(i => URL.revokeObjectURL(i.url)); return []; });
      }
    } catch (e) { ws.warn(e); }
    finally { pending.current = false; setBusy(false); }
  }
  async function toggleVoice() {
    if (!state.connected) { open("voice"); return; }
    try {
      if (state.recording) ws.voice.stop();
      else {
        const target = state.session || await ws.newChat();
        if (target && ws.snapshot().session?.id === target.id) await ws.voice.start(state.modes);
      }
    } catch (e) { ws.warn(e); }
  }
  const act = action => ws.act(session, action).catch(ws.warn);
  function closePhone() {
    const url = new URL(location.href);
    url.searchParams.delete("approve");
    window.history.replaceState(null, "", url);
    setPhone(false);
  }
  const phoneAct = (action, seen) => ws.act(seen, action).catch(e => {
    ws.warn(e.status === 409 || /changed/.test(e.message) ? Error("The change was updated. Review it again.") : e);
  });
  const headings = {connect: "Connect to " + name, models: "Runtime configuration", search: "Search chats",
    details: "Session details", voice: "Voice settings", account: "Workspace connection"};
  const model = state.profile.model;
  const composer = <Composer draft={draft} setDraft={setDraft} input={input} onSend={send} onVoice={toggleVoice}
    onPanel={open} state={state} busy={busy} cancel={canCancel ? () => act("cancel") : null} session={session}
    images={images} setImages={setImages}/>;
  return <div className={"app-shell" + (sidebar ? " sidebar-open" : "")}>
    <Sidebar state={state} open={sidebar} close={() => setSidebar(false)} onNew={newChat} onSearch={() => open("search")}
      onChoose={choose} onAccount={() => open("account")}/>
    <main><header className="topbar">
      {!sidebar && <button className="icon-button" aria-label="Open sidebar" title="Open sidebar" onClick={() => setSidebar(true)}><PanelLeft size={19}/></button>}
      <button className="model-trigger" aria-label="Runtime configuration" title="Choose model" onClick={() => open("models")}>
        <span>{model || name}</span><ChevronDown size={15}/></button>
      <span className="grow"/>
      <button className="activity-trigger" aria-label="Session details" onClick={() => open("details")}><Activity size={16}/><span>Activity</span></button>
    </header>
    <div className={"chat-stage" + (empty ? " empty" : "")}>
      {empty ? <div className="welcome"><div className="hero-mark"><Mark large/></div>
        <h1>How can I help?</h1>
        {canCompose && composer}
        <div className="starters">{starters.map(({label, icon: Icon, color, prompt}) =>
          <button key={label} onClick={() => { setDraft(prompt); input.current?.focus(); }}><Icon className={color} size={16}/>{label}</button>)}</div>
      </div> : <><Transcript session={session} replay={replay} onAction={act} conversation={history}
          progress={state.progress} thought={state.thought}/>
        {canCompose && <div className="composer-dock">{composer}</div>}</>}
      <footer className="statusbar"><span id="state" role="status">{session ?
        (replay ? "Replay · " : "") + (session.archived ? "archived · " : "") + session.status + " · revision " + session.revision :
        state.removed ? "Session removed" : ""}</span>
        {session && !replay && <UsageFooter session={session} profile={state.profile}/>}
        {canCompose && <span className="keyboard-hint"><CornerDownLeft size={12}/> Enter to send <i/> Shift+Tab mode <i/> Esc stop</span>}</footer>
    </div></main>
    {phone && state.connected && session && !replay && <PhoneApproval session={session} onAction={phoneAct} onClose={closePhone}/>}
    {state.notice && panel !== "connect" && <div className="toast" role="alert">{state.notice}<button className="icon-button" aria-label="Dismiss notice" onClick={() => ws.warn("")}><X size={16}/></button></div>}
    {panel && <Dialog key={panel} title={headings[panel]} drawer={panel === "details"} onClose={() => { intent.current = ""; setPanel(""); }}>
      {panel === "connect" && <ConnectForm onConnect={login} notice={state.notice}/>}
      {panel === "search" && <SearchChats sessions={state.sessions} onChoose={choose}/>}
      {panel === "models" && <ModelPanel state={state}/>}
      {panel === "details" && <Details state={state} session={session} onAction={act}/>}
      {panel === "voice" && <VoiceSettings modes={state.modes}/>}
      {panel === "account" && <div className="form-stack"><p>Connected to {location.host}.</p>
        <PhoneNotifications/>
        <button className="secondary" onClick={() => { ws.disconnect(); setDraft(""); setPanel(""); }}>Sign out</button></div>}
    </Dialog>}
  </div>;
}
createRoot(mount).render(<App/>);
