import {openPeer} from "./peer.js";

// Own the microphone and playback for the current live conversation.
export function createVoice({current, api, token, submit, update, warn}) {
  let generation = 0, context, stream, channel, peer, recognition, capture;
  let playback, playbackAbort, speechEpoch = 0, queue = Promise.resolve(), nativeNext = 0;
  let native = false, muted = false, blocked = -1;
  const preferences = {language: "en-US", speak: false, rtc: false, native: false};

  function silence() {
    speechEpoch++;
    queue = Promise.resolve();
    nativeNext = 0;
    window.speechSynthesis?.cancel();
    playbackAbort?.abort();
    playbackAbort = null;
    playback?.close().catch(() => {});
    playback = null;
  }
  function interrupt() {
    muted = true;
    blocked = current()?.revision ?? -1;
    silence();
  }
  function stop() {
    generation++;
    if (native) silence();
    native = false;
    if (channel) {
      channel.onclose = channel.onmessage = channel.onopen = null;
      channel.close();
      channel = null;
    }
    peer?.close();
    peer = null;
    if (recognition) {
      recognition.onend = recognition.onresult = recognition.onerror = null;
      recognition.abort();
      recognition = null;
    }
    capture?.disconnect();
    capture = null;
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
    context?.close().catch(() => {});
    context = null;
    update({recording: false, partial: "", analyser: null});
  }
  function reset() {
    stop();
    silence();
    muted = false;
    blocked = -1;
  }
  function schedule(ctx, pcm, next) {
    const buffer = ctx.createBuffer(1, pcm.length, 24000);
    const dest = buffer.getChannelData(0);
    pcm.forEach((sample, i) => { dest[i] = sample / 32768; });
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    const start = Math.max(ctx.currentTime, next);
    source.start(start);
    return start + buffer.duration;
  }
  async function speak(event, modes) {
    if (muted || event.state.revision <= blocked) return;
    if (!modes.streaming || preferences.language.startsWith("ar")) {
      if (window.speechSynthesis) {
        const phrase = new SpeechSynthesisUtterance(event.state.fragment || event.state.message);
        phrase.lang = preferences.language;
        window.speechSynthesis.speak(phrase);
      }
      return;
    }
    playbackAbort = new AbortController();
    const signal = playbackAbort.signal;
    const ctx = new AudioContext({sampleRate: 24000});
    playback = ctx;
    try {
      const res = await fetch("/sessions/" + event.state.id + "/audio/" + event.sequence,
        {signal, headers: token() ? {Authorization: "Bearer " + token()} : {}});
      if (!res.ok) throw Error("Speech synthesis failed.");
      const reader = res.body.getReader();
      let next = ctx.currentTime, tail = new Uint8Array();
      while (!signal.aborted) {
        const {value, done} = await reader.read();
        if (done) break;
        const bytes = new Uint8Array(tail.length + value.length);
        bytes.set(tail);
        bytes.set(value, tail.length);
        const count = Math.floor(bytes.length / 2);
        tail = bytes.slice(count * 2);
        while (next - ctx.currentTime > 0.5 && !signal.aborted) await new Promise(r => setTimeout(r, 30));
        if (count && !signal.aborted) next = schedule(ctx, new Int16Array(bytes.buffer, 0, count), next);
      }
      while (!signal.aborted && ctx.currentTime < next) await new Promise(r => setTimeout(r, 30));
    } finally {
      if (playback === ctx) { playback = null; await ctx.close(); }
    }
  }
  function onEvent(event, modes) {
    if (event.kind === "turn_submitted") {
      blocked = Math.max(blocked, event.state.revision - 1);
      muted = false;
      silence();
    }
    if (event.kind === "session_ended") reset();
    if (preferences.speak && !native && (event.kind === "speech_segment" ||
        (event.kind === "answered" && !event.state.streamed))) {
      const epoch = speechEpoch;
      queue = queue.then(() => { if (epoch === speechEpoch) return speak(event, modes); })
        .catch(err => { if (err.name !== "AbortError") warn(err); });
    }
  }
  async function start(modes) {
    stop();
    const g = generation;
    const sid = current()?.id;
    if (!sid) throw Error("Choose a conversation first.");
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    const useNative = modes.native && preferences.native;
    if (!SR && !modes.streaming && !useNative) throw Error("Voice input is unavailable in this browser.");
    update({recording: true, partial: ""});
    try {
      const media = await navigator.mediaDevices.getUserMedia({audio: modes.microphone});
      if (g !== generation) { media.getTracks().forEach(t => t.stop()); return; }
      stream = media;
      native = useNative;
      context = new AudioContext({sampleRate: useNative ? modes.capture_rates.native : modes.capture_rates.pipeline});
      const analyser = context.createAnalyser();
      context.createMediaStreamSource(media).connect(analyser);
      update({analyser});
      if (!modes.streaming && !useNative) {
        recognition = new SR();
        recognition.lang = preferences.language;
        recognition.continuous = recognition.interimResults = true;
        recognition.onspeechstart = interrupt;
        recognition.onresult = e => {
          if (g !== generation) return;
          let interim = "", final = "";
          for (let i = e.resultIndex; i < e.results.length; i++) {
            if (e.results[i].isFinal) final += e.results[i][0].transcript;
            else interim += e.results[i][0].transcript;
          }
          update({partial: interim});
          if (final.trim()) submit(final.trim()).catch(warn);
        };
        recognition.onerror = e => { if (g === generation) warn(Error("Voice input: " + e.error)); };
        recognition.onend = () => { if (g === generation) stop(); };
        recognition.start();
        return;
      }
      await context.audioWorklet.addModule("/assets/audio/capture.js");
      if (g !== generation) return;
      const hello = {mode: useNative ? "native" : "pipeline", language: preferences.language.slice(0, 2), rate: context.sampleRate};
      if (modes.webrtc && preferences.rtc) {
        const connection = openPeer(api, sid, hello);
        peer = connection.peer;
        channel = connection.channel;
        connection.ready.catch(err => { if (g === generation) { stop(); warn(err); } });
      } else {
        channel = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/sessions/" + sid + "/speech");
        channel.onopen = () => channel.send(JSON.stringify({token: token(), ...hello}));
      }
      const ws = channel;
      ws.onclose = () => { if (g === generation) { stop(); warn(Error("Voice connection closed.")); } };
      ws.onmessage = e => {
        if (g !== generation) return;
        const m = JSON.parse(e.data);
        if (m.kind === "ready") {
          capture = new AudioWorkletNode(context, "microphone-capture", {numberOfOutputs: 0});
          analyser.connect(capture);
          capture.port.onmessage = frame => {
            if (g !== generation || (ws.readyState !== 1 && ws.readyState !== "open")) return;
            if (ws.bufferedAmount > 65536) { stop(); warn(Error("Audio connection fell behind. Please repeat.")); }
            else ws.send(frame.data);
          };
        } else if (m.kind === "audio" && useNative && !muted && m.revision > blocked) {
          playback ??= new AudioContext({sampleRate: 24000});
          if (nativeNext - playback.currentTime > 5) { stop(); warn(Error("Voice playback fell behind.")); return; }
          nativeNext = schedule(playback, new Int16Array(Uint8Array.from(atob(m.data), c => c.charCodeAt(0)).buffer), nativeNext);
        } else if (m.kind === "onset") interrupt();
        else if (m.kind === "partial") update({partial: m.text});
        else if (m.kind === "final" && m.text.trim()) { update({partial: ""}); submit(m.text.trim()).catch(warn); }
      };
    } catch (err) {
      if (g === generation) { stop(); throw err; }
    }
  }
  return {preferences, start, stop, reset, interrupt, onEvent, silence};
}
