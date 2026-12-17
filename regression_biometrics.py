import io, os, sys, tempfile, wave
import numpy as np
sys.path.insert(0, "production/server")
os.environ["FACES_DIR"] = tempfile.mkdtemp()
from app import speaker, voice

def wav(freq, seconds=3, sr=16000):
    t=np.arange(sr*seconds)/sr
    x=(0.5*np.sin(2*np.pi*freq*t)+0.25*np.sin(2*np.pi*freq*2*t)+0.05*np.random.default_rng(1).normal(size=len(t)))
    buf=io.BytesIO()
    with wave.open(buf,"wb") as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(sr)
        w.writeframes((np.clip(x,-1,1)*32767).astype("<i2").tobytes())
    return buf.getvalue()

assert speaker.enroll("epsilon",[wav(140),wav(145)])["ok"]
same=speaker.verify("epsilon",wav(142)); assert same["match"], same
diff=speaker.verify("epsilon",wav(420)); assert not diff["match"], diff
assert voice.provider() in ("kokoro","piper","elevenlabs","browser")
voices=voice.list_voices(); assert any(v["voice_id"].startswith("kokoro:") for v in voices)
print("biometrics regression: speaker same/diff, Kokoro listing, provider OK", same, diff, voice.provider())
