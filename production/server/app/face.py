"""Face-recognition login — lightweight, honest about its limits.

Uses OpenCV's LBPH recogniser (the fixed spec's fallback when dlib
will not build) plus Haar face detection. No dlib, no face_recognition
dependency, so it installs cleanly in the Render Docker image.

Accuracy note: LBPH on a single enrolled photo is a convenience
lock, not biometric-grade security. It is always paired with a
fallback unlock PIN (SHA-256 hash only — the PIN itself is never
stored). If OpenCV is unavailable the endpoints report that plainly
instead of pretending to check a face.
"""

from __future__ import annotations

import hashlib
import os

import numpy as np
from PIL import Image

FACES_DIR = os.getenv("FACES_DIR", "data/faces")
CASCADE = "haarcascade_frontalface_default.xml"


def _cv2():
    try:
        import cv2

        return cv2
    except ImportError as exc:
        raise RuntimeError(
            "Face recognition is unavailable: OpenCV is not installed "
            "on this server."
        ) from exc


def _face_crop(image_bytes: bytes) -> np.ndarray | None:
    """Detect the largest face and return a 200x200 greyscale crop."""
    cv2 = _cv2()
    img = Image.open(__import__("io").BytesIO(image_bytes)).convert("L")
    arr = np.array(img)
    cascade_path = os.path.join(cv2.data.haarcascades, CASCADE)
    detector = cv2.CascadeClassifier(cascade_path)
    faces = detector.detectMultiScale(arr, scaleFactor=1.1, minNeighbors=5)
    if len(faces) == 0:
        return None
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
    crop = cv2.resize(arr[y : y + h, x : x + w], (200, 200))
    return crop


def _model_path(user_key: str) -> str:
    return os.path.join(FACES_DIR, user_key, "lbph.yml")


def enroll(user_key: str, image_bytes: bytes) -> dict:
    """Enroll a face. Returns {ok, error?}. Rejects photos with no face."""
    cv2 = _cv2()
    crop = _face_crop(image_bytes)
    if crop is None:
        return {"ok": False, "error": "No clear face found in that photo."}
    os.makedirs(os.path.join(FACES_DIR, user_key), exist_ok=True)
    recogniser = cv2.face.LBPHFaceRecognizer_create()
    recogniser.train([crop], np.array([0]))
    recogniser.write(_model_path(user_key))
    return {"ok": True}


def verify(user_key: str, image_bytes: bytes) -> dict:
    """Check a photo against the enrollment. Returns {match, confidence}."""
    cv2 = _cv2()
    path = _model_path(user_key)
    if not os.path.exists(path):
        return {"ok": False, "error": "No face enrolled yet."}
    crop = _face_crop(image_bytes)
    if crop is None:
        return {"ok": False, "error": "No clear face found in that photo."}
    recogniser = cv2.face.LBPHFaceRecognizer_create()
    recogniser.read(path)
    _, confidence = recogniser.predict(crop)
    # LBPH: lower confidence = closer match. 70 is a pragmatic
    # threshold for a single-photo enrollment; tune per user.
    return {"ok": True, "match": bool(confidence < 70), "confidence": float(confidence)}


def remove(user_key: str) -> None:
    path = _model_path(user_key)
    if os.path.exists(path):
        os.remove(path)


def pin_hash(pin: str) -> str:
    return hashlib.sha256(pin.encode("utf-8")).hexdigest()

# --- Proper camera enrollment / live verification -------------------
# Multi-sample LBPH (angles/lighting) + quality gates + liveness:
# frames must move naturally (not a held photo/screen) and the face
# must stay detected. Still paired with PIN; not sole high security.

def _quality(crop):
    return float(crop.std()), float(crop.mean())

def enroll_multi(user_key, samples):
    cv2=_cv2(); crops=[]; rejected=0
    for data in samples:
        crop=_face_crop(data)
        if crop is None: rejected+=1; continue
        std,mean=_quality(crop)
        if std<18 or mean<35 or mean>225: rejected+=1; continue
        crops.append(cv2.equalizeHist(crop))
    if len(crops)<3:
        return {"ok":False,"error":f"Need at least 3 clear face frames; got {len(crops)}. Face the camera, good light, move slightly."}
    os.makedirs(os.path.join(FACES_DIR,user_key),exist_ok=True)
    rec=cv2.face.LBPHFaceRecognizer_create(radius=1,neighbors=8,grid_x=8,grid_y=8)
    rec.train(crops,np.zeros(len(crops),dtype=np.int32)); rec.write(_model_path(user_key))
    return {"ok":True,"samples":len(crops),"rejected":rejected}

def verify_live(user_key, frames):
    cv2=_cv2(); path=_model_path(user_key)
    if not os.path.exists(path): return {"ok":False,"error":"No face enrolled yet."}
    crops=[]
    for data in frames:
        crop=_face_crop(data)
        if crop is not None: crops.append(cv2.equalizeHist(crop))
    if len(crops)<3: return {"ok":False,"error":"Keep your face centred in the camera."}
    diffs=[float(np.mean(cv2.absdiff(crops[i],crops[i-1]))) for i in range(1,len(crops))]
    motion=float(np.median(diffs)) if diffs else 0
    # Static photo/screen: near-zero change. Wild shake: too much.
    live=0.7 <= motion <= 28
    rec=cv2.face.LBPHFaceRecognizer_create(); rec.read(path)
    confidences=[float(rec.predict(c)[1]) for c in crops]
    confidence=float(np.median(confidences)); match=bool(live and confidence<62)
    return {"ok":True,"match":match,"live":live,"motion":round(motion,2),
            "confidence":round(confidence,2),"frames":len(crops),
            "error":None if live else "Move naturally / blink — a still photo will not unlock Aries."}
