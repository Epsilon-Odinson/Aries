import { useEffect, useRef, useState } from "react";
import { api } from "./api.js";

const sleep = (ms) => new Promise(r => setTimeout(r, ms));

export async function captureFaceFrames(count=6) {
  const stream = await navigator.mediaDevices.getUserMedia({video:{facingMode:"user",width:640,height:480},audio:false});
  try {
    const video=document.createElement("video"); video.srcObject=stream; video.muted=true;
    await video.play(); await sleep(500);
    const canvas=document.createElement("canvas"); canvas.width=640; canvas.height=480;
    const ctx=canvas.getContext("2d"); const frames=[];
    for(let i=0;i<count;i++){
      ctx.drawImage(video,0,0,640,480);
      frames.push(await new Promise(r=>canvas.toBlob(r,"image/jpeg",0.88)));
      await sleep(320);
    }
    return frames;
  } finally { stream.getTracks().forEach(t=>t.stop()); }
}

function wavBlob(samples,sr){
  const buf=new ArrayBuffer(44+samples.length*2), v=new DataView(buf);
  const str=(o,s)=>{for(let i=0;i<s.length;i++)v.setUint8(o+i,s.charCodeAt(i));};
  str(0,"RIFF");v.setUint32(4,36+samples.length*2,true);str(8,"WAVEfmt ");v.setUint32(16,16,true);
  v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,sr,true);v.setUint32(28,sr*2,true);
  v.setUint16(32,2,true);v.setUint16(34,16,true);str(36,"data");v.setUint32(40,samples.length*2,true);
  samples.forEach((x,i)=>v.setInt16(44+i*2,Math.max(-1,Math.min(1,x))*32767,true));
  return new Blob([buf],{type:"audio/wav"});
}

export async function captureVoice(seconds=3.5) {
  const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
  const ctx=new (window.AudioContext||window.webkitAudioContext)();
  try{
    const src=ctx.createMediaStreamSource(stream), proc=ctx.createScriptProcessor(4096,1,1), chunks=[];
    proc.onaudioprocess=e=>chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
    src.connect(proc); proc.connect(ctx.destination); await sleep(seconds*1000);
    proc.disconnect(); src.disconnect();
    const len=chunks.reduce((a,c)=>a+c.length,0), all=new Float32Array(len); let o=0;
    chunks.forEach(c=>{all.set(c,o);o+=c.length;});
    return wavBlob(all,ctx.sampleRate);
  } finally { stream.getTracks().forEach(t=>t.stop()); await ctx.close(); }
}

// Face ID-style enrollment: live camera preview inside an oval
// guide, guided head movements, one capture per step, progress
// ring — like setting up Face ID on a phone. Then a live test.
const FACE_STEPS = [
  "Look straight at the camera",
  "Turn your head slowly to the left",
  "Turn your head slowly to the right",
  "Tilt your head up a little",
  "Tilt your head down a little",
  "Look straight again — hold still",
];
const VOICE_PHRASES = [
  "Aries, this is me, ready to cook",
  "Switch to Horus, open the eye",
  "Aries active, I am the Supreme",
];

export function BiometricPanel({data,name,pin,onMsg}) {
  const [mode,setMode]=useState(""); // "", "face", "voice"
  const [step,setStep]=useState(0);
  const [busy,setBusy]=useState("");
  const videoRef=useRef(null);
  const streamRef=useRef(null);
  const framesRef=useRef([]);
  const samplesRef=useRef([]);

  function stopCamera(){
    streamRef.current?.getTracks().forEach(t=>t.stop());
    streamRef.current=null;
  }
  useEffect(()=>stopCamera,[]);

  async function startFace(){
    setMode("face"); setStep(0); framesRef.current=[];
    try{
      const stream=await navigator.mediaDevices.getUserMedia(
        {video:{facingMode:"user",width:640,height:480},audio:false});
      streamRef.current=stream;
      await sleep(60);
      if(videoRef.current){ videoRef.current.srcObject=stream; await videoRef.current.play(); }
    }catch(e){ setMode(""); onMsg(`Camera blocked: ${e.message}. Allow camera for Aries, then try again.`); }
  }
  async function captureStep(){
    const video=videoRef.current; if(!video) return;
    setBusy("face");
    const canvas=document.createElement("canvas"); canvas.width=640; canvas.height=480;
    canvas.getContext("2d").drawImage(video,0,0,640,480);
    framesRef.current.push(await new Promise(r=>canvas.toBlob(r,"image/jpeg",0.88)));
    const next=step+1;
    if(next<FACE_STEPS.length){ setStep(next); setBusy(""); return; }
    try{
      const r=await api.enrollFaceFrames(framesRef.current,name,pin);
      onMsg(`Face ID set from ${r.samples} live angles. Now test it below.`);
      setMode(""); stopCamera();
    }catch(e){ onMsg(e.message); setStep(0); framesRef.current=[]; }
    setBusy("");
  }
  async function testFace(){
    setBusy("ftest");
    try{
      const r=await api.verifyFaceFrames(await captureFaceFrames(4));
      onMsg(r.match?`Face recognised (${r.score}). Welcome back.`:`Face did not match (${r.score}). PIN still works.`);
    }catch(e){ onMsg(e.message); }
    setBusy("");
  }
  async function startVoice(){
    setMode("voice"); setStep(0); samplesRef.current=[];
  }
  async function capturePhrase(){
    setBusy("voice");
    try{
      samplesRef.current.push(await captureVoice(3.2));
      const next=step+1;
      if(next<VOICE_PHRASES.length){ setStep(next); setBusy(""); return; }
      await api.enrollVoiceprint(samplesRef.current);
      onMsg("Voice ID set from 3 phrases. Now test it below.");
      setMode("");
    }catch(e){ onMsg(e.message); setStep(0); samplesRef.current=[]; }
    setBusy("");
  }
  async function testVoice(){
    setBusy("vtest");
    try{
      const r=await api.verifyVoiceprint(await captureVoice());
      onMsg(r.match?`Voice recognised (${r.score}).`:`Voice did not match (${r.score}).`);
    }catch(e){ onMsg(e.message); }
    setBusy("");
  }

  if(mode==="face") return <div className="biometric-panel faceid">
    <p className="faceid-step">Face ID — step {step+1} of {FACE_STEPS.length}</p>
    <div className="faceid-oval">
      <video ref={videoRef} muted playsInline />
      <div className="faceid-ring" style={{background:
        `conic-gradient(var(--purple-soft) ${(step/FACE_STEPS.length)*360}deg, transparent 0deg)`}} />
    </div>
    <p className="fine">{FACE_STEPS[step]}. Keep your face inside the oval, good light.</p>
    <div className="toggle-row">
      <button disabled={!!busy} onClick={captureStep}>{busy?"Capturing…":"Capture this angle"}</button>
      <button onClick={()=>{setMode("");stopCamera();}}>Cancel</button>
    </div>
  </div>;

  if(mode==="voice") return <div className="biometric-panel faceid">
    <p className="faceid-step">Voice ID — phrase {step+1} of {VOICE_PHRASES.length}</p>
    <p className="faceid-phrase">“{VOICE_PHRASES[step]}”</p>
    <div className="faceid-progress"><span style={{width:`${(step/VOICE_PHRASES.length)*100}%`}} /></div>
    <p className="fine">Tap, then say the phrase in your normal voice.</p>
    <div className="toggle-row">
      <button disabled={!!busy} onClick={capturePhrase}>{busy?"Listening…":"Say it now"}</button>
      <button onClick={()=>setMode("")}>Cancel</button>
    </div>
  </div>;

  return <div className="biometric-panel">
    <p className="fine">
      Face ID {data.face?.enrolled?"is set":"not set"} · Voice ID {data.face?.voiceprint_enrolled?"is set":"not set"}.
      Private to your account on this PC; PIN remains backup.
    </p>
    <div className="toggle-row">
      <button disabled={!!busy} onClick={startFace}>{data.face?.enrolled?"Redo Face ID":"Set up Face ID"}</button>
      {data.face?.enrolled && <button disabled={!!busy} onClick={testFace}>{busy==="ftest"?"Scanning…":"Test Face ID"}</button>}
      <button disabled={!!busy} onClick={startVoice}>{data.face?.voiceprint_enrolled?"Redo Voice ID":"Set up Voice ID"}</button>
      {data.face?.voiceprint_enrolled && <button disabled={!!busy} onClick={testVoice}>{busy==="vtest"?"Listening…":"Test Voice ID"}</button>}
      {data.face?.voiceprint_enrolled && <button disabled={!!busy} onClick={async()=>{await api.removeVoiceprint();onMsg("Voice ID removed.");}}>Remove Voice ID</button>}
    </div>
  </div>;
}

// Double-clap wake: two short broadband transients 180–900ms apart.
// Adaptive noise floor + refractory period reduce speech/music false wakes.
export function useDoubleClap(enabled,onWake) {
  const cb=useRef(onWake); cb.current=onWake;
  useEffect(()=>{
    if(!enabled||!navigator.mediaDevices?.getUserMedia) return;
    let stream,ctx,raf,dead=false,last=0,first=0,floor=0.012,prev=0;
    (async()=>{
      try{
        stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false}});
        ctx=new (window.AudioContext||window.webkitAudioContext)();
        const src=ctx.createMediaStreamSource(stream), an=ctx.createAnalyser(); an.fftSize=2048; src.connect(an);
        const data=new Float32Array(an.fftSize);
        const tick=()=>{
          if(dead)return; an.getFloatTimeDomainData(data);
          let peak=0,rms=0; for(const x of data){peak=Math.max(peak,Math.abs(x));rms+=x*x;} rms=Math.sqrt(rms/data.length);
          floor=floor*0.995+rms*0.005;
          const now=performance.now(), transient=peak>Math.max(0.28,floor*7)&&peak>prev*1.8;
          if(transient&&now-last>170){
            if(first&&now-first>=180&&now-first<=900){first=0;last=now;cb.current();}
            else first=now;
            last=now;
          }
          if(first&&now-first>950)first=0;
          prev=peak; raf=requestAnimationFrame(tick);
        }; tick();
      }catch{/* permission denied: wake phrase still available */}
    })();
    return()=>{dead=true;cancelAnimationFrame(raf);stream?.getTracks().forEach(t=>t.stop());ctx?.close();};
  },[enabled]);
}
