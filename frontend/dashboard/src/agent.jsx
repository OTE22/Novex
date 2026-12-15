// Agent-style transcript pieces: tool steps, thinking, approvals, the mode picker and the usage footer.
import {useEffect, useRef, useState} from "react";
import {Brain, Check, ChevronRight, Gauge, Mic, ShieldAlert, Sparkles, TerminalSquare, X} from "lucide-react";
import * as ws from "./workspace.js";
import {confirmed, listen, say, spokenChoice, voiceSupported} from "../../audio/approval-voice.js";

const VERBS = {
  repo__ls: "List", repo__read: "Read", repo__write: "Write", repo__edit: "Update", repo__shell: "Host shell", repo__verify: "Verify in Docker",
  worker__ls: "List", worker__read: "Read", worker__write: "Write", worker__edit: "Update", worker__bash: "Bash",
  worker__run_python: "Python", delegate_research: "Task", web__web_search_exa: "Web search", web__web_fetch_exa: "Fetch"
};
export const MODE_LABELS = {manual: "Ask before edits", "accept-edits": "Accept edits", plan: "Plan mode", auto: "Auto"};
export const ROUTE_LABELS = {off: "Configured model", quality: "Auto · quality", balanced: "Auto · balanced",
  economy: "Auto · economy", local: "Local models only"};

export function tokens(n) {
  n = n || 0;
  if (n < 1000) return String(Math.round(n));
  if (n < 1e6) return (n / 1000).toFixed(1).replace(/\.0$/, "") + "k";
  return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
}
export function money(v) {
  if (v === null || v === undefined) return "?";
  if (v === 0) return "$0";
  return v < 1 ? "$" + v.toFixed(4) : "$" + v.toFixed(2);
}
export function seconds(ms) {
  const s = (ms || 0) / 1000;
  return s < 10 ? s.toFixed(1) + "s" : s < 60 ? Math.round(s) + "s" : Math.floor(s / 60) + "m " + Math.round(s % 60) + "s";
}
function parse(text) {
  try { return JSON.parse(text); } catch { return null; }
}
function detail(name, args) {
  if (!args || typeof args !== "object") return "";
  for (const key of ["command", "path", "query", "url", "source", "expression"]) {
    if (typeof args[key] === "string") return args[key];
  }
  if (Array.isArray(args.objectives)) return args.objectives.length + " objectives";
  if (name.endsWith("__ls")) return ".";
  return "";
}
function summary(result, name) {
  if (!result) return "";
  if (name === "delegate_research" && Array.isArray(result))
    return result.filter(r => r && r.answer !== undefined).length + " of " + result.length + " helpers answered";
  if (result.error) return "Error: " + result.error;
  if (Array.isArray(result)) return result.length + " results";
  if (typeof result.exit_code === "number") return "exit " + result.exit_code + (result.timed_out ? " · timed out" : "");
  if (Array.isArray(result.entries)) return result.entries.length + " entries";
  if (typeof result.text === "string") return result.text.split("\n").length + " lines";
  if (result.edited) return "Updated · " + (result.replacements || 1) + " replacement" + (result.replacements === 1 ? "" : "s");
  if (result.written) return "Wrote " + (result.bytes || 0) + " bytes";
  return "Done";
}

// Turn the stored history into rows: messages, and tool calls joined with their results.
export function timeline(history) {
  const rows = [], calls = new Map();
  for (const [index, m] of (history || []).entries()) {
    if (m.role === "user" && typeof m.content === "string" && m.content) rows.push({type: "user", text: m.content, index});
    else if (m.role === "assistant") {
      if (typeof m.content === "string" && m.content) rows.push({type: "assistant", text: m.content});
      for (const call of m.tool_calls || []) {
        const row = {type: "tool", id: call.id, name: call.function?.name || "tool", args: parse(call.function?.arguments || "{}")};
        calls.set(call.id, row);
        rows.push(row);
      }
    } else if (m.role === "tool" && calls.has(m.tool_call_id)) {
      const row = calls.get(m.tool_call_id);
      row.raw = m.content;
      row.result = parse(m.content);
    }
  }
  return rows;
}

export function ToolStep({row, helpers, findings}) {
  const [open, setOpen] = useState(false);
  const failed = row.result?.error || (typeof row.result?.exit_code === "number" && row.result.exit_code !== 0);
  const done = row.raw !== undefined;
  const output = typeof row.result?.output === "string" ? row.result.output : typeof row.result?.text === "string" ?
    row.result.text : row.raw;
  return <div className={"tool-step" + (failed ? " failed" : done ? " done" : " running")}>
    <button className="tool-head" aria-expanded={open} onClick={() => setOpen(!open)}>
      <i className="step-dot"/><b>{VERBS[row.name] || row.name}</b>
      <span className="tool-detail">{detail(row.name, row.args)}</span>
      <ChevronRight size={14} className={open ? "chev open" : "chev"}/></button>
    {done && <div className="tool-result"><span className="branch">⎿</span>{summary(row.result, row.name)}</div>}
    {row.name === "delegate_research" && <Helpers row={row} helpers={helpers} findings={findings}/>}
    {open && <pre className="tool-output">{(row.name.endsWith("__edit") && row.args ?
      diffText(row.args) : "") + (output ? String(output).slice(0, 6000) : JSON.stringify(row.args, null, 2))}</pre>}
  </div>;
}
// One line per delegated assistant: live from the session's helper rows, or from the finished result.
const HELPER_MARK = {working: "…", done: "✓", failed: "✕", cancelled: "–"};
function Helpers({row, helpers, findings}) {
  const live = Object.values(helpers || {}).filter(h => h.call === row.id).sort((a, b) => a.index - b.index);
  const rows = live.length ? live : Array.isArray(row.result) ? row.result.map((r, i) => ({index: i + 1,
    status: r.error ? "failed" : "done", objective: r.objective, role: r.role, reads: r.reads, error: r.error,
    proposed: Array.isArray(r.changes) ? r.changes.length : 0, shared: Array.isArray(r.shared) ? r.shared.length : 0})) : [];
  if (!rows.length) return null;
  const shared = (findings || []).filter(f => f.call === row.id);
  return <><ul className="helpers" aria-label="Helpers">{rows.map(h => <li key={h.index} className={"helper " + h.status}>
    <span className="helper-mark" aria-label={h.status}>{HELPER_MARK[h.status] || "·"}</span>
    {h.role && <b>{h.role}</b>}<span className="helper-topic">{h.objective}</span>
    <small>{[h.status === "working" && h.doing ? (h.doing === "thinking" ? "thinking…" : "now: " + h.doing.tool + (h.doing.target ? " " + h.doing.target : "")) : "",
      typeof h.reads === "number" ? h.reads + (h.limit ? "/" + h.limit : "") + " reads" : "", h.tokens ? tokens(h.tokens) + " tokens" : "", h.proposed ? h.proposed + " change" + (h.proposed === 1 ? "" : "s") + " proposed" : "",
      h.shared ? "shared " + h.shared + " finding" + (h.shared === 1 ? "" : "s") : "",
      typeof h.seconds === "number" ? h.seconds.toFixed(1) + "s" : "", h.stopped ? "stopped at " + h.stopped + " limit" : "",
      h.error || ""].filter(Boolean).join(" · ")}</small></li>)}</ul>
    {shared.length > 0 && <ul className="findings" aria-label="Shared findings">{shared.map((f, i) =>
      <li key={i}><b>{f.role || "helper " + f.helper}</b> {f.text}</li>)}</ul>}</>;
}
function diffText(args) {
  const old = String(args.old_text || "").split("\n").map(l => "- " + l);
  const next = String(args.new_text || "").split("\n").map(l => "+ " + l);
  return [...old, ...next].join("\n") + "\n\n";
}

export function Thinking({progress, thought, live}) {
  const [open, setOpen] = useState(false);
  const source = live ? progress : thought;
  if (!source || !source.thinking_chars) return null;
  const active = live && progress.active && progress.phase === "thinking";
  const text = source.thinking || "";
  return <div className={"thinking" + (active ? " active" : "")}>
    <button onClick={() => setOpen(!open)} aria-expanded={open}>
      <Brain size={15}/>{active ? "Thinking…" : "Thought for " + seconds(source.thinking_ms)}
      <small>~{tokens(source.thinking_chars / 4)} tokens</small><ChevronRight size={13} className={open ? "chev open" : "chev"}/></button>
    {(open || active) && text && <div className={"thinking-text" + (open ? "" : " peek")}>{open ? text : text.slice(-320)}</div>}
  </div>;
}

export function Working({session, progress}) {
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick(n => n + 1), 250); return () => clearInterval(t); }, []);
  const busy = ["queued", "approved", "executing"].includes(session.status);
  if (!busy) return null;
  const live = progress?.active ? progress : null;
  const label = session.status === "executing" ? "Running " + (VERBS[session.pending?.tool] || session.pending?.tool || "tool") :
    {thinking: "Thinking", responding: "Responding", calling: "Planning the next step", waiting: "Waiting for the model"}[live?.phase] ||
    (session.finalize_reason ? "Writing the answer" : "Thinking");
  const parts = [];
  if (live) parts.push(seconds(live.elapsed_ms));
  if (live?.estimated_output_tokens) parts.push("↓ " + tokens(live.estimated_output_tokens) + " tokens");
  if (live?.attempt) parts.push("fallback " + String(live.model || "").split("/").pop());
  parts.push("esc to interrupt");
  return <div className="working" role="status"><Sparkles size={15} className="spin"/><b>{label}…</b><small>({parts.join(" · ")})</small></div>;
}

export function ApprovalCard({session, onAction}) {
  const call = session.pending || {};
  const args = call.arguments || {};
  const [busy, setBusy] = useState(false);
  const run = async fn => { if (busy) return; setBusy(true); try { await fn(); } catch (e) { ws.warn(e); } finally { setBusy(false); } };
  let body;
  const verify = call.verification;
  if (call.knowledge_review) body = <pre>{JSON.stringify({request: args, review: call.knowledge_review}, null, 2)}</pre>;
  else if (call.tool === "repo__verify") body = <>
    {args.check && <p>Configured check <strong>{args.check}</strong></p>}
    <pre className="command"><TerminalSquare size={14}/> {verify?.command || args.command}</pre>
    {(args.edits || args.files) && <pre>{JSON.stringify({edits: args.edits, files: args.files}, null, 2)}</pre>}
  </>;
  else if (call.tool?.endsWith("__edit")) body = <pre className="diff">{String(args.old_text || "").split("\n").map((l, i) =>
    <span key={"o" + i} className="del">- {l}{"\n"}</span>)}{String(args.new_text || "").split("\n").map((l, i) =>
    <span key={"n" + i} className="add">+ {l}{"\n"}</span>)}</pre>;
  else if (call.tool?.endsWith("__write")) body = <pre className="diff">{String(args.text || "").split("\n").slice(0, 40).map((l, i) =>
    <span key={i} className="add">+ {l}{"\n"}</span>)}</pre>;
  else if (typeof args.command === "string") body = <pre className="command"><TerminalSquare size={14}/> {args.command}</pre>;
  else body = <pre>{JSON.stringify(args, null, 2)}</pre>;
  const where = call.knowledge_review ? call.knowledge_review.destination : call.tool === "repo__verify" ?
    `Runs on a disposable Docker copy with network ${verify?.network ? "on" : "off"}. ` +
    (verify?.network || verify?.setup ? "Docker may pull " : "Requires a preloaded image ") +
    (verify?.image || "the image") + "." + (verify?.setup ? " Image setup may use the network." : "") :
    call.tool?.startsWith("repo__") ? "Runs on your computer, in the shared folder." :
    call.tool?.startsWith("worker__") ? "Runs in the isolated sandbox." :
    /^(browser|devtools)__/.test(call.tool || "") ? "Acts in the local test browser, which has its own empty profile." :
    "Acts through an external connector.";
  const upgrade = call.upgrade;
  return <div className="approval-card" role="group" aria-label="Approval request">
    <h3><ShieldAlert size={17}/>{VERBS[call.tool] || call.tool}<span>{args.path || ""}</span></h3>
    {call.boundary && <p className="subtle">Execution boundary: {call.boundary}</p>}
    {call.proposed_by && <p className="subtle">Proposed by {call.proposed_by}</p>}
    <div id="proposal">{body}</div>
    <p className="subtle">{where}</p>
    {session.remote_turn && <p className="subtle">This request came through your public address, so Novex asks
      before every action, whatever the mode.</p>}
    <div className="choices">
      <button className="primary" aria-label="Approve action" disabled={busy} onClick={() => run(() => onAction("approve"))}><Check size={15}/>Yes</button>
      {upgrade && <button className="secondary" disabled={busy} onClick={() => run(() => ws.approveAndSwitch(session, upgrade))}>
        Yes, and {upgrade === "accept-edits" ? "accept edits from now on" : "switch to auto mode"}</button>}
      <button className="secondary" disabled={busy} onClick={() => run(() => onAction("skip"))}>Skip this one</button>
      <button className="secondary" disabled={busy} onClick={() => run(() => onAction("cancel"))}><X size={15}/>No, tell Novex what to do</button>
    </div>
  </div>;
}

// What a spoken read-back calls the waiting action, such as "Update · server.py".
export function actionLabel(call) {
  const path = String(call?.arguments?.path || "");
  const file = path.split(/[\\/]/).pop();
  return (VERBS[call?.tool] || call?.tool || "this action") + (file ? " to " + file : "");
}

const SPOKEN = {approve: "Approve", skip: "Skip", cancel: "Cancel the request at"};

// Full-screen approval for a phone opened from a notification. Decisions use the same endpoint and
// revision check as every other client; a voice choice is read back and needs a spoken "yes".
export function PhoneApproval({session, onAction, onClose}) {
  // The proposal the person has seen. It changes without them only when another client answered it,
  // so a different proposal then is flagged; after their own decision the next one is simply shown.
  const waiting = session?.status === "awaiting_approval";
  const [known, setKnown] = useState(() => waiting ? session.pending?.id : null);
  const decided = useRef(null);
  const [hint, setHint] = useState("");
  const [listening, setListening] = useState(false);
  const current = waiting ? session.pending?.id : null;
  // After the person's own decision (or when nothing was waiting at first), the next proposal is just shown.
  useEffect(() => { if (current && current !== known && known === decided.current) setKnown(current); }, [current, known]);
  const moved = !!current && known !== null && current !== known && known !== decided.current;
  const decide = async (action, seen) => { decided.current = seen.pending?.id ?? null; await onAction(action, seen); };
  async function speak() {
    if (listening || !waiting || moved) return;
    const seen = session;
    setListening(true);
    try {
      setHint("Listening… say approve, skip or cancel.");
      const action = spokenChoice(await listen(8));
      if (!action) { setHint("I didn't catch approve, skip or cancel. Nothing was sent."); return; }
      const question = SPOKEN[action] + " " + actionLabel(seen.pending) + ", version " + seen.revision + "? Say yes to confirm.";
      setHint(question);
      await say(question);
      setHint("Listening for yes…");
      if (!confirmed(await listen(10))) { setHint("Not confirmed. Nothing was sent."); return; }
      const now = ws.snapshot().session;
      if (now?.id !== seen.id || now.revision !== seen.revision || now.status !== "awaiting_approval") {
        setHint("The change was updated. Review it again."); return;
      }
      await decide(action, seen);
      setHint("");
    } catch (e) { setHint(e.message || String(e)); }
    finally { setListening(false); }
  }
  return <div className="phone-approval" role="dialog" aria-modal="true" aria-label="Phone approval">
    <header><ShieldAlert size={18}/><b>{waiting ? "Novex needs your approval" : "Nothing is waiting"}</b>
      {waiting && <span className="version">version {session.revision}</span>}
      <button className="icon-button" aria-label="Close approval" onClick={onClose}><X size={18}/></button></header>
    {moved && <p className="phone-note" role="alert">The change was updated. Review it again.
      <button className="secondary" onClick={() => setKnown(current)}>OK</button></p>}
    {waiting ? <ApprovalCard key={session.pending?.id} session={session} onAction={action => decide(action, session)}/> :
      <div className="phone-idle"><p>This approval was already answered, or the request moved on.</p>
        <button className="secondary" onClick={onClose}>Open the chat</button></div>}
    {waiting && voiceSupported() && <div className="phone-voice">
      <button className={"secondary" + (listening ? " listening" : "")} disabled={listening} onClick={speak}>
        <Mic size={16}/>{listening ? "Listening…" : "Answer by voice"}</button>
      {hint && <p role="status">{hint}</p>}
    </div>}
  </div>;
}

export function ModePicker({session, disabled}) {
  const mode = ws.modeOf(session);
  const change = value => ws.setMode(session, value).catch(ws.warn);
  return <label className={"mode-picker mode-" + mode} title="Permission mode (Shift+Tab cycles)">
    <select aria-label="Permission mode" value={mode} disabled={disabled || !session} onChange={e => change(e.target.value)}>
      {ws.MODES.map(m => <option key={m} value={m}>{MODE_LABELS[m]}</option>)}</select></label>;
}

export function RoutingPicker({session, disabled}) {
  const route = session?.routing || "off";
  const busy = session && !["ready", "done", "failed", "cancelled"].includes(session.status);
  const change = value => ws.setRouting(session, value).catch(ws.warn);
  const title = route === "local" ? "Only models on this computer are used, including fallbacks." :
    route === "off" ? "Model routing (/model auto)" : "Novex picks a model for each request from reviewed measurements.";
  return <label className={"mode-picker routing-picker route-" + route} title={title}>
    <select aria-label="Model routing" value={route} disabled={disabled || !session || busy} onChange={e => change(e.target.value)}>
      {ws.ROUTES.map(r => <option key={r} value={r}>{ROUTE_LABELS[r]}</option>)}</select></label>;
}

export function ContextMeter({session, compact = false}) {
  const used = Math.max(0, Math.min(session?.context?.used || 0, 1));
  const level = used < 0.6 ? "ok" : used < 0.85 ? "warn" : "full";
  const window = session?.context?.window_tokens;
  const title = Math.round(used * 100) + "% of the context used" + (window ? " (" + tokens(window) + " token window)" : "") +
    ". Novex compacts earlier exchanges automatically at 85%.";
  return <span className={"context-meter " + level} title={title}>
    <span className="bar"><i style={{width: Math.max(used * 100, used ? 3 : 0) + "%"}}/><em/></span>
    {!compact && <small>{Math.round(used * 100)}% context</small>}</span>;
}

export function TurnSummary({session}) {
  const turn = session?.turn_usage;
  if (!turn?.calls || !["done", "failed", "cancelled", "uncertain"].includes(session.status)) return null;
  const parts = [turn.calls + " model call" + (turn.calls === 1 ? "" : "s"), tokens(turn.input) + " in", tokens(turn.output) + " out"];
  if (turn.reasoning) parts.push(tokens(turn.reasoning) + " thinking");
  if (turn.cost !== undefined) parts.push(money(turn.cost));
  parts.push(seconds(turn.ms));
  return <div className="turn-summary"><span className="branch">⎿</span>{parts.join(" · ")}</div>;
}

export function UsageFooter({session, profile}) {
  if (!session) return null;
  const usage = session.usage || {}, call = session.last_call || {};
  const model = (call.model || profile.model || "").split("/").pop();
  const info = profile.model_info || {};
  const free = call.free || info.free || /(:free|-free)$/.test(call.model || profile.model || "");
  const total = usage.total_tokens || (usage.input || 0) + (usage.output || 0);
  return <span className="usage-footer">
    <span className={"tier " + (free ? "free" : "paid")}>{model}{free ? " · free" : ""}</span>
    <ContextMeter session={session}/>
    <span><Gauge size={12}/> {tokens(total)} tokens{usage.cost !== undefined ? " · " + money(usage.cost) : ""}</span>
  </span>;
}

export function UsagePanel({state, session}) {
  useEffect(() => { ws.refreshAccount(); }, [session?.id]);
  if (!session) return <p className="subtle">Choose a conversation to see usage.</p>;
  const usage = session.usage || {}, call = session.last_call, context = session.context || {};
  const budget = state.profile.budget || {};
  const rows = [
    ["Tokens", `${tokens(usage.input)} in · ${tokens(usage.output)} out · ${tokens(usage.reasoning)} thinking · ${tokens(usage.cached)} cached`],
    ["Cost", money(usage.cost) + (usage.unpriced_calls ? ` (${usage.unpriced_calls} unpriced calls)` : "")],
    ["Model calls", String(usage.calls || 0)]];
  if (call) rows.push(["Last call", `${call.model || "model not reported"} · ${tokens(call.input)} in · ${tokens(call.output)} out · ${money(call.cost)} · ${seconds(call.ms)}` +
    (call.reported ? "" : " · no usage reported")]);
  return <div className="usage-panel">
    {rows.map(([k, v]) => <p key={k}><b>{k}</b><span>{v}</span></p>)}
    <p><b>Context</b><span><ContextMeter session={session}/> {context.window_tokens ? "of " + tokens(context.window_tokens) + " tokens" : ""}</span></p>
    <button className="secondary" onClick={() => ws.compact(session).catch(ws.warn)}>Compact now</button>
    {Object.keys(budget).length > 0 && <p><b>Budget</b><span>{Object.entries(budget).map(([k, v]) => k.replace("_", " ") + " " + v).join(", ")}
      {session.budget_raises ? ` · raised ${session.budget_raises}×` : ""}</span></p>}
    {session.budget_paused && <button className="primary" onClick={() => ws.raiseBudget(session).catch(ws.warn)}>Raise budget</button>}
    {(state.account?.accounts || []).map(a => <p key={a.provider}><b>{a.provider}</b><span>{a.error ||
      (a.free_tier ? "Free tier" : "Paid tier") + " · " + money(a.usage_usd) + " used" +
      (a.limit_usd ? " of " + money(a.limit_usd) + " · " + money(a.remaining_usd) + " left" : "")}</span></p>)}
  </div>;
}

// What the session carries forward: the compaction summary, project instruction files and saved preferences.
export function CheckpointsPanel({session}) {
  const [turns, setTurns] = useState(null);
  const [busy, setBusy] = useState(false);
  const key = session ? session.id + ":" + session.revision : "";
  useEffect(() => {
    if (!session) return;
    let live = true;
    ws.api("/sessions/" + encodeURIComponent(session.id) + "/checkpoints").then(t => live && setTurns(t)).catch(() => live && setTurns([]));
    return () => { live = false; };
  }, [key]);
  if (!session || !turns) return null;
  if (!turns.length) return <p className="subtle">No file edits to rewind. Shell commands are not tracked; use git for those.</p>;
  async function rewind(turn) {
    if (busy || !confirm(`Restore the files to how they were before request ${turn}?`)) return;
    setBusy(true);
    try { await ws.rewind(session, turn); } catch (e) { ws.warn(e); } finally { setBusy(false); }
  }
  return <div className="checkpoints">{turns.slice().reverse().map(row => <div className="checkpoint" key={row.turn}>
    <p><b>Request {row.turn}</b><span>{row.prompt}</span></p>
    <ul>{row.files.map(f => <li key={f.path}><span className="mono">{f.path}</span> <small>{f.change}</small></li>)}</ul>
    <button className="secondary" disabled={busy || session.status === "executing"} onClick={() => rewind(row.turn)}>
      Rewind to before request {row.turn}</button>
  </div>)}</div>;
}

export function MemoryPanel({session}) {
  const [memory, setMemory] = useState(null);
  const key = session ? session.id + ":" + (session.compaction?.count || 0) + ":" + (session.shared_path?.path || "") : "";
  useEffect(() => {
    if (!session) return;
    let live = true;
    ws.api("/sessions/" + encodeURIComponent(session.id) + "/memory").then(m => live && setMemory(m)).catch(() => live && setMemory(null));
    return () => { live = false; };
  }, [key]);
  if (!session) return <p className="subtle">Choose a conversation to see its memory.</p>;
  if (!memory) return <p className="subtle">Loading memory…</p>;
  const preferences = Object.keys(memory.preferences || {}).length;
  return <div className="memory-panel">
    <p><b>Compactions</b><span>{memory.compactions ? `${memory.compactions} · through message ${memory.through}` : "None yet"}</span></p>
    <p><b>Project instructions</b><span>{memory.instructions.length ? memory.instructions.join(", ") : "None (add AGENTS.md to the shared folder)"}</span></p>
    <p><b>Saved preferences</b><span>{preferences}</span></p>
    {memory.file && <p><b>Memory file</b><span className="mono">{memory.file}</span></p>}
    {memory.summary ? <pre className="memory-summary">{memory.summary}</pre>
      : <p className="subtle">No summary yet. Novex writes one when it compacts, at 85% context or with Compact now.</p>}
  </div>;
}
