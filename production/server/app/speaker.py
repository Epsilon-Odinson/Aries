"""Speaker recognition (voiceprint) — private, local, no cloud.

Enrolls a compact MFCC-style embedding from a few seconds of WAV
audio and verifies later samples by cosine similarity. This is a
convenience identity signal paired with face/PIN, not a sole
high-security factor: recordings can be replayed, so Aries never
uses voice alone for sensitive actions.
"""
from __future__ import annotations
import io, json, math, os, wave
import numpy as np

FACES_DIR = os.getenv("FACES_DIR", "data/faces")
THRESHOLD = float(os.getenv("ARIES_SPEAKER_THRESHOLD", "0.72"))

def _path(user_key): return os.path.join(FACES_DIR, user_key, "voiceprint.json")
def enrolled(user_key): return os.path.exists(_path(user_key))
def remove(user_key):
    p=_path(user_key)
    if os.path.exists(p): os.remove(p)

def _read_wav(data: bytes):
    with wave.open(io.BytesIO(data), "rb") as w:
        sr=w.getframerate(); ch=w.getnchannels(); width=w.getsampwidth(); frames=w.readframes(w.getnframes())
    if width==2: x=np.frombuffer(frames,dtype="<i2").astype(np.float64)/32768
    elif width==1: x=(np.frombuffer(frames,dtype=np.uint8).astype(np.float64)-128)/128
    elif width==4: x=np.frombuffer(frames,dtype="<i4").astype(np.float64)/2147483648
    else: raise ValueError("Unsupported WAV sample width")
    if ch>1: x=x.reshape(-1,ch).mean(axis=1)
    if sr<=0 or len(x)<sr//2: raise ValueError("Speak for at least 2 seconds")
    return sr,x

def embedding(data: bytes) -> np.ndarray:
    sr,x=_read_wav(data)
    x=x-np.mean(x); peak=np.max(np.abs(x)) or 1; x=x/peak
    # Voice activity: keep energetic frames only.
    frame=int(sr*0.025); hop=int(sr*0.010); feats=[]
    window=np.hanning(frame)
    mel_filters=_mel_filterbank(sr)
    for start in range(0,max(1,len(x)-frame),hop):
        seg=x[start:start+frame]
        if len(seg)<frame: continue
        if np.sqrt(np.mean(seg*seg))<0.025: continue
        spec=np.abs(np.fft.rfft(seg*window,n=2048))**2
        mel=np.log(np.dot(mel_filters,spec[:mel_filters.shape[1]])+1e-10)
        mfcc=_dct(mel)[:13]
        centroid=np.sum(np.arange(len(spec))*spec)/(np.sum(spec)+1e-12)
        feats.append(np.r_[mfcc, centroid/1024])
    if len(feats)<20: raise ValueError("Not enough clear voice — speak closer for 3 seconds")
    arr=np.array(feats)
    mean=arr.mean(axis=0); mean[0]=0; vec=np.r_[mean*2,arr.std(axis=0)*3]
    norm=np.linalg.norm(vec)
    return vec/(norm or 1)

def _mel_filterbank(sr,nfilt=26,nfft=2048):
    low,high=80,min(8000,sr//2)
    def mel(f): return 2595*math.log10(1+f/700)
    def inv(m): return 700*(10**(m/2595)-1)
    pts=inv(np.linspace(mel(low),mel(high),nfilt+2))
    bins=np.floor((nfft+1)*pts/sr).astype(int)
    fb=np.zeros((nfilt,nfft//2+1))
    for i in range(nfilt):
        a,b,c=bins[i],bins[i+1],bins[i+2]
        for j in range(a,b): fb[i,j]=(j-a)/max(1,b-a)
        for j in range(b,c): fb[i,j]=(c-j)/max(1,c-b)
    return fb

def _dct(x):
    n=len(x); return np.array([np.sum(x*np.cos(math.pi*k*(np.arange(n)+.5)/n)) for k in range(n)])

def enroll(user_key,samples):
    vecs=[embedding(s) for s in samples]
    if not vecs: raise ValueError("No voice sample")
    vec=np.mean(vecs,axis=0); vec/=np.linalg.norm(vec) or 1
    os.makedirs(os.path.dirname(_path(user_key)),exist_ok=True)
    with open(_path(user_key),"w") as f: json.dump({"v":1,"samples":len(vecs),"embedding":vec.tolist()},f)
    return {"ok":True,"samples":len(vecs)}

def verify(user_key,data):
    if not enrolled(user_key): return {"ok":False,"error":"No voiceprint enrolled yet."}
    with open(_path(user_key)) as f: saved=np.array(json.load(f)["embedding"])
    score=float(np.dot(saved,embedding(data)))
    return {"ok":True,"match":score>=THRESHOLD,"score":round(score,4),"threshold":THRESHOLD}
