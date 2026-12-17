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

export function BiometricPanel({data,name,pin,onMsg}) {
  const [busy,setBusy]=useState("");
  async function run(kind,fn){setBusy(kind);try{onMsg(await fn());}catch(e){onMsg(e.message);}setBusy("");}
  return <div className="biometric-panel">
    <p className="fine">Camera face: 6 live frames, slight movement. Voiceprint: say “Aries, this is me, ready to cook” for 3 seconds. Private to your account; PIN remains backup.</p>
    <div className="toggle-row">
      <button disabled={!!busy} onClick={()=>run("face",async()=>{const r=await api.enrollFaceFrames(await captureFaceFrames(),name,pin);return `Face enrolled from ${r.samples} live frames.`;})}>{busy==="face"?"Scanning face…":"Enroll face by camera"}</button>
      <button disabled={!!busy} onClick={()=>run("voice",async()=>{await api.enrollVoiceprint([await captureVoice()]);return "Voiceprint enrolled.";})}>{busy==="voice"?"Listening…":"Enroll my voice"}</button>
      <button disabled={!!busy} onClick={()=>run("vtest",async()=>{const r=await api.verifyVoiceprint(await captureVoice());return r.match?`Voice recognised (${r.score}).`:`Voice did not match (${r.score}).`;})}>Test voice recognition</button>
      {data.face?.voiceprint_enrolled && <button disabled={!!busy} onClick={()=>run("vdel",async()=>{await api.removeVoiceprint();return "Voiceprint removed.";})}>Remove voiceprint</button>}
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
