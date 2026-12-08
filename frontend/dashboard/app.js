import {line} from "../components/dom.js";
import {describeMetrics} from "../agent-visualizer/metrics.js";
import {eventData} from "../session-monitor/events.js";
import {openPeer} from "../audio/peer.js";
let microphoneOptions, captureRates, peer;
const el = id => document.getElementById(id);
let token="", session=null, cursor=0, generation=0, timer, recognition, audioContext, media, frame;
let liveAbort,replaying=false;
let speechChain=Promise.resolve(), speechEpoch=0;
let muteUntilTurn=false;
let nativeAvailable=false, nativeActive=false, nativeNext=0;
let streaming=false, voiceSocket, capture, playback, audioAbort, blockedRevision=-1;
function stopPlayback(){
  speechEpoch++;speechChain=Promise.resolve();nativeNext=0;
  window.speechSynthesis?.cancel();audioAbort?.abort();audioAbort=null;
  if(playback){playback.close().catch(()=>{});playback=null;}
}
function onset(){muteUntilTurn=true;blockedRevision=session?.revision??-1;stopPlayback();}
async function playAnswer(event){
  if(muteUntilTurn || event.state.revision<=blockedRevision)return;
  const phrase=event.state.fragment || event.state.message;
  if(!streaming || el("language").value.startsWith("ar")){
    if(window.speechSynthesis){const u=new SpeechSynthesisUtterance(phrase);u.lang=el("language").value;window.speechSynthesis.speak(u);}
    return;
  }
  audioAbort=new AbortController();const signal=audioAbort.signal;
  const context=new AudioContext({sampleRate:24000});playback=context;
  const res=await fetch("/sessions/"+session.id+"/audio/"+event.sequence,{signal,headers:{Authorization:"Bearer "+token}});
  if(!res.ok)throw Error("Speech synthesis failed.");
  const reader=res.body.getReader();let next=context.currentTime,tail=new Uint8Array();
  while(!signal.aborted){
    const {value,done}=await reader.read();if(done)break;
    const bytes=new Uint8Array(tail.length+value.length);bytes.set(tail);bytes.set(value,tail.length);
    const count=Math.floor(bytes.length/2);tail=bytes.slice(count*2);if(!count)continue;
    const pcm=new Int16Array(bytes.buffer,0,count),buf=context.createBuffer(1,count,24000);
    for(let i=0;i<count;i++)buf.getChannelData(0)[i]=pcm[i]/32768;
    while(next-context.currentTime>0.5 && !signal.aborted)await new Promise(r=>setTimeout(r,30));
    if(signal.aborted)return;
    const src=context.createBufferSource();src.buffer=buf;src.connect(context.destination);
    next=Math.max(next,context.currentTime);src.start(next);next+=buf.duration;
  }
  while(!signal.aborted && context.currentTime<next)await new Promise(r=>setTimeout(r,30));
  if(playback===context){playback=null;await context.close();}
}
function warn(e){el("notice").textContent=e.message || String(e);}
async function api(path, body){
  const options={headers:{Authorization:"Bearer "+token}};
  if(body){options.method="POST";options.headers["Content-Type"]="application/json";options.body=JSON.stringify(body);}
  const response=await fetch(path, options);
  const data=await response.json();
  if(!response.ok)throw Error(typeof data.detail==="string"?data.detail:"Request failed ("+response.status+")");
  return data;
}
function render(s){
  session=s;
  el("compose").hidden=replaying || s.archived || s.status==="ended";
  el("endSession").hidden=replaying || s.archived || ["ended","uncertain"].includes(s.status) || (s.status==="executing" && s.pending?.policy==="confirm");
  el("state").textContent=(s.archived?"archived · ":"")+s.status+" · revision "+s.revision;
  const log=el("conversation");log.replaceChildren();
  for(const m of s.history){
    if(m.role==="tool" || typeof m.content!=="string")continue;
    const div=line(log,"div","");div.className="entry";line(div,"strong",m.role==="user"?"You":el("agentName").textContent);div.append(m.content);
  }
  if(s.fragment && s.status==="queued")line(log,"p",s.fragment);
  if(s.status==="failed" || s.status==="uncertain" || (s.direct && s.status==="done"))line(log,"pre",s.message);
  el("cancelTask").hidden=!["queued","approved"].includes(s.status) && !(s.status==="executing" && s.pending?.policy==="read");
  for(const artifact of s.artifacts || []){
    const button=line(log,"button","Download "+artifact.name);
    button.onclick=async()=>{try{
      const response=await fetch("/sessions/"+s.id+"/artifacts/"+artifact.id,{headers:{Authorization:"Bearer "+token}});
      if(!response.ok)throw Error("Artifact unavailable.");
      const url=URL.createObjectURL(await response.blob()),link=document.createElement("a");
      link.href=url;link.download=artifact.name;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }catch(e){warn(e);}};
  }
  el("metrics").textContent = describeMetrics(s);
  log.scrollTop=log.scrollHeight;el("approval").hidden=s.status!=="awaiting_approval";
  el("proposal").textContent=s.pending?JSON.stringify({tool:s.pending.tool,arguments:s.pending.arguments},null,2):"";
}
async function refreshList(){
  const sessions=await api("/sessions");el("sessions").replaceChildren();
  for(const s of sessions){const title=s.name || s.history.find(m=>m.role==="user")?.content || "New session";
    const btn=line(el("sessions"),"button",title);btn.onclick=()=>choose(s.id).catch(warn);}
  return sessions;
}
async function choose(id){
  replaying=false;el("replay").textContent="Replay session";el("replayControls").hidden=true;el("compose").hidden=false;
  const g=++generation;liveAbort?.abort();clearTimeout(timer);stopPlayback();blockedRevision=-1;stopVoice();
  const s=await api("/sessions/"+id);if(g!==generation)return;
  muteUntilTurn=false;render(s);cursor=0;el("activity").replaceChildren();poll(g,id,s.sequence);
}
async function poll(g,id,initial){
  async function removed(){
    if(g!==generation)return;
    ++generation;stopVoice();stopPlayback();session=null;
    for(const item of ["conversation","activity","metrics","proposal"])el(item).replaceChildren();
    for(const item of ["compose","endSession","approval","cancelTask"])el(item).hidden=true;
    el("state").textContent="Session removed";await refreshList();
  }
  try{
    liveAbort=new AbortController();
    const response=await fetch("/sessions/"+id+"/live?after="+cursor,{headers:{Authorization:"Bearer "+token},signal:liveAbort.signal});
    if(response.status===404){await removed();return;}
    if(!response.ok)throw Error("Session stream unavailable");
    const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();let buffer="";
    while(g===generation){
      const {value,done}=await reader.read();if(done)break;buffer+=value;
      let boundary;
      while((boundary=buffer.indexOf("\n\n"))>=0){
        const block=buffer.slice(0,boundary);buffer=buffer.slice(boundary+2);
        const e = eventData(block);
        if(!e || g!==generation)continue;
      if(e.kind==="session_removed"){await removed();return;}
      cursor=e.sequence;
      if(e.kind==="turn_submitted" && e.sequence>initial){
        blockedRevision=Math.max(blockedRevision,e.state.revision-1);
        muteUntilTurn=false;
        stopPlayback();
      }
      line(el("activity"),"li",e.sequence+" · "+e.kind);
      if(e.sequence>=session.sequence){
        if(e.kind==="session_ended"){stopVoice();stopPlayback();}
        render(e.state);
        if(e.kind==="session_updated" && e.sequence>initial)await refreshList();
      }
      if(e.sequence>initial && (e.kind==="speech_segment" || (e.kind==="answered" && !e.state.streamed)) && el("speak").checked && !nativeActive){
        const epoch=speechEpoch;
        speechChain=speechChain.then(()=>{if(epoch===speechEpoch && g===generation)return playAnswer(e);})
          .catch(err=>{if(err.name!=="AbortError")warn(err);});
      }
      }
    }
  }catch(e){if(e.name!=="AbortError")warn(e);}
  if(g===generation)timer=setTimeout(()=>poll(g,id,initial),400);
}
async function submit(text){
  if(!session)throw Error("Choose a session first.");
  onset();
  const s=await api("/sessions/"+session.id+"/turns",{text,revision:session.revision,command_id:crypto.randomUUID()});
  if(session?.id===s.id && session.sequence<=s.sequence)render(s);
  el("input").value="";await refreshList();
}
async function decide(action){
  const s=await api("/sessions/"+session.id+"/decisions",{action,revision:session.revision,command_id:crypto.randomUUID()});
  if(s.id===session?.id && s.sequence>=session.sequence)render(s);
}
async function setupModelPicker(profile){
  const providers=await api("/models"), picker=el("modelPicker"), provider=el("modelProvider");
  const input=el("model"), options=el("modelOptions"), notice=el("modelNotice");
  if(!providers.length && !profile.fallbacks?.length)return;
  picker.hidden=false;
  for(const item of providers){
    const option=line(provider,"option",item.id + (item.ready ? "" : " (key required)"));
    option.value=item.id;
  }
  function configured(){
    options.replaceChildren();
    for(const id of [profile.model,...(profile.fallbacks || [])].filter(Boolean))line(options,"option",id).value=id;
    input.value=profile.model || "";
  }
  configured();
  provider.onchange=async()=>{
    const id=provider.value;
    notice.textContent="";
    if(!id){configured();return;}
    options.replaceChildren();input.value=id+"/";notice.textContent="Loading models…";
    try{
      const models=await api("/models/"+encodeURIComponent(id));
      if(provider.value!==id)return;
      const entries=document.createDocumentFragment();
      for(const row of models){
        const option=document.createElement("option");option.value=row.id;
        option.label=row.name || row.id;
        const price=row.usd_per_token;
        if(price?.prompt != null && price?.completion != null){
          option.label+=" · USD/token in "+price.prompt+" / out "+price.completion;
        }
        entries.appendChild(option);
      }
      options.replaceChildren(entries);
      notice.textContent=models.length+(models.length===1?" model":" models");
    }catch(e){if(provider.value===id)notice.textContent=e.message;}
  };
  picker.onsubmit=async event=>{
    event.preventDefault();
    try{
      profile=await api("/configuration/model",{model:input.value.trim()});
      el("profile").textContent=JSON.stringify(profile,null,2);
      notice.textContent="Active model: "+profile.model;
    }catch(e){notice.textContent=e.message;}
  };
}
el("login").onsubmit=async e=>{e.preventDefault();try{
  token=el("token").value;const modes=await api("/speech");microphoneOptions=modes.microphone;captureRates=modes.capture_rates;el("rtcOption").hidden=!modes.webrtc;streaming=modes.streaming;nativeAvailable=modes.native;el("nativeOption").hidden=!nativeAvailable;const list=await refreshList();el("workspace").hidden=false;el("login").hidden=true;el("connection").textContent="Connected";
  const requested=new URLSearchParams(location.search).get("session");
  if(requested){
    if(list.some(s=>s.id===requested))await choose(requested);
    else warn(Error("The linked session is unavailable. Choose an accessible session."));
  }else if(list.length)await choose(list[0].id);
  const profile=await api("/configuration");el("profile").textContent=JSON.stringify(profile,null,2);
  await setupModelPicker(profile);
  const reports=await api("/evaluations");el("reports").replaceChildren();
  for(const r of reports)line(el("reports"),"p",r.name+" ? "+r.passed+"/"+r.cases+" passed");
  if(!reports.length)el("reports").textContent="No evaluation runs recorded.";
  const tools=await api("/tools");el("tools").replaceChildren();for(const t of tools)line(el("tools"),"p",t.name+" · "+t.policy);
}catch(err){warn(err);}};
el("newSession").onclick=async()=>{try{const s=await api("/sessions",{timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,command_id:crypto.randomUUID()});await refreshList();await choose(s.id);}catch(e){warn(e);}};
el("compose").onsubmit=e=>{e.preventDefault();submit(el("input").value).catch(warn);};
el("endSession").onclick=async()=>{
  try{
    const state=await api("/sessions/"+session.id+"/end",{revision:session.revision,command_id:crypto.randomUUID()});
    if(session?.id===state.id){stopVoice();stopPlayback();render(state);}
  }catch(err){warn(err);}
};
el("cancelTask").onclick=()=>decide("cancel").catch(warn);
el("approve").onclick=()=>decide("approve").catch(warn);el("cancel").onclick=()=>decide("cancel").catch(warn);
function stopVoice(){
  if(nativeActive){stopPlayback();nativeActive=false;}
  if(peer){peer.close();peer=null;}
  if(voiceSocket){const ws=voiceSocket;voiceSocket=null;ws.onclose=null;ws.close();}capture?.disconnect();capture=null;
  if(recognition){const r=recognition;recognition=null;r.onend=null;r.abort();}
  cancelAnimationFrame(frame);media?.getTracks().forEach(t=>t.stop());media=null;
  if(audioContext){audioContext.close();audioContext=null;}
  el("wave").hidden=true;el("partial").textContent="";el("mic").textContent="Start voice";
}
el("mic").onclick=async()=>{
  if(recognition || voiceSocket){stopVoice();return;}
  const SR=window.SpeechRecognition || window.webkitSpeechRecognition;
  const nativeMode=nativeAvailable && el("native").checked;
  if(!SR && !streaming && !nativeMode){warn(Error("Speech recognition is unavailable in this browser."));return;}
  if(!session){warn(Error("Choose a session first."));return;}
  const g=generation;
  try{
    const stream=await navigator.mediaDevices.getUserMedia({audio:microphoneOptions});
    if(g!==generation){stream.getTracks().forEach(t=>t.stop());return;}
    media=stream;nativeActive=nativeMode;audioContext=new AudioContext({sampleRate:nativeMode?captureRates.native:captureRates.pipeline});const analyser=audioContext.createAnalyser();
    audioContext.createMediaStreamSource(media).connect(analyser);const buf=new Uint8Array(256);
    const c=el("wave");c.hidden=false;const ctx=c.getContext("2d");
    function draw(){analyser.getByteTimeDomainData(buf);ctx.clearRect(0,0,c.width,c.height);ctx.beginPath();
      for(let i=0;i<buf.length;i++){const x=i*c.width/buf.length,y=buf[i]*c.height/256;i?ctx.lineTo(x,y):ctx.moveTo(x,y);}
      ctx.strokeStyle="#21705c";ctx.stroke();frame=requestAnimationFrame(draw);}draw();
    if(streaming || nativeMode){
      await audioContext.audioWorklet.addModule("/assets/audio/capture.js");
      const hello={mode:nativeMode?"native":"pipeline",language:el("language").value.slice(0,2),rate:audioContext.sampleRate};
      let ws;
      if(el("rtc").checked){
        const connection = openPeer(api,session.id,hello);
        peer = connection.peer;
        ws = connection.channel;
        connection.ready.catch(err=>{if(g===generation){stopVoice();warn(err);}});
      }else{
        ws = new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/sessions/"+session.id+"/speech");
        ws.onopen=()=>ws.send(JSON.stringify({token,...hello}));
      }
      voiceSocket=ws;
      ws.onclose=()=>{stopVoice();warn(Error("Voice connection closed."));};
      ws.onmessage=e=>{
        if(g!==generation)return;const m=JSON.parse(e.data);
        if(m.kind==="ready"){
          capture=new AudioWorkletNode(audioContext,"microphone-capture",{numberOfOutputs:0});analyser.connect(capture);
          capture.port.onmessage=frame=>{if(ws.readyState===1 || ws.readyState==="open"){if(ws.bufferedAmount>65536){stopVoice();warn(Error("Audio connection fell behind. Please repeat."));}else ws.send(frame.data);}};
        }else if(m.kind==="audio" && nativeMode){
          if(muteUntilTurn || m.revision<=blockedRevision)return;
          if(!playback)playback=new AudioContext({sampleRate:24000});
          const data=Uint8Array.from(atob(m.data),ch=>ch.charCodeAt(0)),pcm=new Int16Array(data.buffer);
          if(nativeNext-playback.currentTime>5){stopVoice();warn(Error("Voice playback fell behind."));return;}
          const buf=playback.createBuffer(1,pcm.length,24000),dest=buf.getChannelData(0);
          for(let i=0;i<pcm.length;i++)dest[i]=pcm[i]/32768;
          const src=playback.createBufferSource();src.buffer=buf;src.connect(playback.destination);
          nativeNext=Math.max(playback.currentTime,nativeNext);src.start(nativeNext);nativeNext+=buf.duration;
        }else if(m.kind==="onset")onset();
        else if(m.kind==="partial")el("partial").textContent=m.text;
        else if(m.kind==="final" && m.text.trim()){el("partial").textContent="";submit(m.text).catch(warn);}
      };
      el("mic").textContent="Stop voice";return;
    }
    const r=new SR();recognition=r;r.lang=el("language").value;r.continuous=true;r.interimResults=true;
    r.onspeechstart=onset;
    r.onresult=e=>{if(g!==generation)return;let interim="",final="";
      for(let i=e.resultIndex;i<e.results.length;i++){const t=e.results[i][0].transcript;e.results[i].isFinal?final+=t:interim+=t;}
      el("partial").textContent=interim;if(final.trim())submit(final.trim()).catch(warn);};
    r.onerror=e=>warn(Error("Voice input: "+e.error));r.onend=stopVoice;r.start();el("mic").textContent="Stop voice";
  }catch(e){stopVoice();warn(e);}
};


el("replay").onclick=async()=>{
  if(!session)return;
  if(replaying){await choose(session.id).catch(warn);return;}
  const sid=session.id,last=session.sequence,g=++generation;replaying=true;
  liveAbort?.abort();clearTimeout(timer);stopVoice();stopPlayback();
  el("compose").hidden=true;el("approval").hidden=true;el("cancelTask").hidden=true;
  el("replay").textContent="Return to live";
  try{
    const rows=[];let after=0;
    while(after<last){
      const page=await api("/sessions/"+sid+"/events?after="+after);if(!page.length || generation!==g)break;
      rows.push(...page.filter(e=>e.sequence<=last));after=page[page.length-1].sequence;
    }
    if(generation!==g || !rows.length)return;
    const slider=el("scrub");slider.max=rows.length-1;slider.value=0;
    const show=()=>{
      const event=rows[Number(slider.value)];render(event.state);
      el("approval").hidden=true;el("cancelTask").hidden=true;
      el("replayPosition").textContent=event.sequence+" ? "+event.kind;
    };
    slider.oninput=show;el("replayControls").hidden=false;show();
  }catch(e){warn(e);}
};
