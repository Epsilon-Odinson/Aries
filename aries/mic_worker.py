"""Microphone work for the Aries desktop app — runs ONLY in a helper
subprocess, never in the main app process.

Why: on some Windows laptops a bad audio driver makes PortAudio
crash the WHOLE process (a native segfault — no Python exception,
no error message, the app just vanishes) the moment the mic is
listed or opened. That is what killed the app when the user tapped
the mic button (and when he pressed the mini face, which also
listened). The fix is isolation: the main app never imports PyAudio
or opens a microphone. All of that happens in a short-lived child
process — the frozen .exe re-invoking itself with a hidden flag, or
``python -m aries.main`` in dev. If the child crashes, the parent
sees a non-zero exit and reports "the mic isn't available" in plain
words, and the app stays open.

Three modes (one flag each, read by aries.main):
- ``--mic-probe``: list microphones and open the default one
  briefly. Prints one JSON line: {"ok": true, "mics": [...]} or
  {"ok": false, "why": "..."}. Exit 0 when a mic is usable.
- ``--mic-record <wav> [timeout] [phrase_time_limit]``: listen once
  and write the captured audio as a WAV file. Prints {"ok": true,
  "heard": true/false}. Exit 0 when audio was captured (or nothing
  was heard — that is not an error), 1 on failure.
- ``--mic-wake``: loop forever listening for "Hey Aries"; prints
  "READY" once up, then "WAKE" (one line, flushed) each time the
  phrase is heard. The parent reads stdout and terminates the
  process to stop it.

Nothing here touches a widget. All output is plain JSON/lines on
stdout so the parent can read it without guessing.
"""

from __future__ import annotations

import json
import sys

# --- Quiet-mic tuning (2026-12-03 fix) --------------------------------------
# Epsilon's laptop mic input level is LOW, so his voice never crossed
# SpeechRecognition's default energy gate (300) and listen() just
# timed out with "didn't catch that". The recorder therefore starts
# at a much lower threshold (100), calibrates on 1 s of room noise,
# and clamps the calibrated threshold to 80-200 so a noisy room can
# never push the gate above a quiet voice again. If no speech still
# crosses the gate, it records a fixed 5 s anyway and lets Google
# decide whether there are words in it, instead of giving up
# immediately. The timeouts are floors, not just defaults: the
# callers (voice.listen_once / POST /mic/listen) pass 12 s / 20 s,
# and the recorder raises those to 15 s / 30 s, so the fix applies
# without touching any caller.
# SpeechRecognition's default energy_threshold is 300 - far above
# what a quiet laptop mic produces for normal speech. 100 catches a
# quiet voice in a normal room; the clamp below stops room noise
# pushing it back up, and the 80 floor stops a near-silent room
# making it trigger on pure noise. Deliberately NOT lower: 50 or
# below records fan/hum as "speech" on most laptops.
_QUIET_ENERGY_THRESHOLD = 100
_ENERGY_THRESHOLD_MIN = 80
_ENERGY_THRESHOLD_MAX = 200
# Longer than the old 0.5 s: a half-second sample is easily skewed by
# one keystroke or fan gust and mis-sets the threshold.
_AMBIENT_CALIBRATION_SECONDS = 1.0
# listen() floors: the callers pass timeout=12 / phrase_time_limit=20;
# a quiet or slow speaker needs longer to start and to finish.
_MIN_LISTEN_TIMEOUT = 15.0
_MIN_PHRASE_TIME_LIMIT = 30.0
# Fallback when no speech crosses the gate: record this long anyway
# and let transcription decide. 5 s is long enough to catch a
# sentence spoken just after the gate timed out, short enough that
# a genuinely silent tap still ends promptly (15 + 5 = 20 s worst
# case) instead of recording noise forever.
_FALLBACK_RECORD_SECONDS = 5.0


def _tuned_recognizer(sr):
    """A Recognizer tuned for a quiet mic (see constants above)."""
    recognizer = sr.Recognizer()
    recognizer.energy_threshold = _QUIET_ENERGY_THRESHOLD
    # Explicit (it is also the library default): keep adapting the
    # threshold to the room instead of freezing it at 100.
    recognizer.dynamic_energy_threshold = True
    # A quiet/slow speaker pauses longer mid-sentence; 0.8 s cut
    # phrases off. 1.0 s still ends promptly on real silence.
    recognizer.pause_threshold = 1.0
    recognizer.non_speaking_duration = 0.5
    return recognizer


def _calibrate(recognizer, source) -> None:
    """Sample the room, then clamp the threshold to a quiet-voice range.

    adjust_for_ambient_noise() sets energy_threshold from the room
    noise - in a noisy room that can land well above a quiet voice,
    which is exactly the original bug. The clamp keeps it usable:
    never above 200 (a quiet voice still crosses it), never below 80
    (a near-silent room does not make it hair-trigger on hum).
    """
    recognizer.adjust_for_ambient_noise(
        source, duration=_AMBIENT_CALIBRATION_SECONDS)
    recognizer.energy_threshold = max(
        _ENERGY_THRESHOLD_MIN,
        min(recognizer.energy_threshold, _ENERGY_THRESHOLD_MAX))


def _print_json(obj: dict) -> None:
    print(json.dumps(obj), flush=True)


def mic_probe() -> int:
    """List microphones and open the default one briefly.

    Returns 0 when a mic is usable, 1 otherwise (with the reason
    printed as JSON). A native crash here kills only this child.
    """
    try:
        import speech_recognition as sr
    except ImportError as exc:
        _print_json({"ok": False, "why": f"SpeechRecognition is not installed ({exc})."})
        return 1
    try:
        import pyaudio  # noqa: F401  (sr.Microphone needs it)
    except ImportError as exc:
        _print_json({"ok": False, "why": f"PyAudio is not installed ({exc})."})
        return 1
    try:
        names = sr.Microphone.list_microphone_names()
    except Exception as exc:
        _print_json({"ok": False, "why": f"Could not list microphones: {exc}"})
        return 1
    if not names:
        _print_json({"ok": False, "why": "No microphone was found on this PC."})
        return 1
    # Prove the default mic actually opens (a device can be listed
    # yet fail to open — that is the crash this isolation exists for).
    try:
        import speech_recognition as sr

        with sr.Microphone():
            pass
    except Exception as exc:
        _print_json({"ok": False, "why": f"Could not open the microphone: {exc}"})
        return 1
    _print_json({"ok": True, "mics": list(names)})
    return 0


def mic_record(wav_path: str, timeout: float = 15.0,
               phrase_time_limit: float = 30.0) -> int:
    """Listen once and write the audio to a WAV file.

    Returns 0 when audio was captured, or when nothing was heard
    (heard=false - the caller says "didn't catch that"). Returns 1
    on failure, with the reason as JSON.

    Quiet-mic behaviour: the recognizer is tuned for a quiet voice
    (threshold 100, clamped to 80-200 after a 1 s room calibration).
    The timeouts are floors - callers pass 12 s / 20 s and those are
    raised to 15 s / 30 s here. If no speech crosses the gate in
    `timeout` seconds, a fixed 5 s is recorded anyway and returned
    as heard=true, so Google transcription gets a chance at a voice
    too quiet for the gate; only when that 5 s also yields nothing
    usable does the caller report "didn't catch that" (Google
    returns no words for silence). Worst case for a silent tap is
    15 + 5 = 20 s, and the parent's own subprocess cap
    (timeout + phrase_time_limit + 20, from the caller's values:
    12 + 20 + 20 = 52 s) still covers the worst speaking case
    (speech starting at 15 s + a 30 s phrase = 45 s).
    """
    # Floors, not just defaults: voice.listen_once() passes the old
    # 12.0 / 20.0 explicitly, so defaults alone would never apply.
    timeout = max(float(timeout), _MIN_LISTEN_TIMEOUT)
    phrase_time_limit = max(float(phrase_time_limit),
                            _MIN_PHRASE_TIME_LIMIT)
    try:
        import speech_recognition as sr
    except ImportError as exc:
        _print_json({"ok": False, "why": f"SpeechRecognition is not installed ({exc})."})
        return 1
    recognizer = _tuned_recognizer(sr)
    try:
        with sr.Microphone() as source:
            _calibrate(recognizer, source)
            try:
                audio = recognizer.listen(
                    source, timeout=timeout,
                    phrase_time_limit=phrase_time_limit)
            except sr.WaitTimeoutError:
                # No speech crossed the energy gate - for a quiet mic
                # that does NOT mean silence. Record a fixed 5 s
                # regardless of energy and let transcription decide;
                # a silent 5 s transcribes to nothing, so the caller
                # still says "didn't catch that" in that case.
                try:
                    audio = recognizer.record(
                        source, duration=_FALLBACK_RECORD_SECONDS)
                except Exception:
                    _print_json({"ok": True, "heard": False})
                    return 0
    except Exception as exc:
        _print_json({"ok": False, "why": f"Could not open the microphone: {exc}"})
        return 1
    try:
        with open(wav_path, "wb") as fh:
            fh.write(audio.get_wav_data())
    except OSError as exc:
        _print_json({"ok": False, "why": f"Could not save the recording: {exc}"})
        return 1
    _print_json({"ok": True, "heard": True})
    return 0


def mic_wake() -> int:
    """Listen forever for "Hey Aries", printing WAKE per hearing.

    Prints READY once the mic is open, then one "WAKE" line (flushed)
    each time the phrase is heard. Runs until killed by the parent.
    Returns 1 only when the mic cannot be used at all.
    """
    try:
        import speech_recognition as sr
    except ImportError as exc:
        _print_json({"ok": False, "why": f"SpeechRecognition is not installed ({exc})."})
        return 1
    recognizer = _tuned_recognizer(sr)
    try:
        mic = sr.Microphone()
    except Exception as exc:
        _print_json({"ok": False, "why": f"Could not open the microphone: {exc}"})
        return 1
    print("READY", flush=True)
    try:
        with mic as source:
            _calibrate(recognizer, source)
            while True:
                try:
                    audio = recognizer.listen(
                        source, timeout=1.0, phrase_time_limit=4.0)
                except sr.WaitTimeoutError:
                    continue
                except Exception:
                    # A transient capture error: keep listening.
                    continue
                try:
                    text = recognizer.recognize_google(
                        audio, language="en-US")
                except Exception:
                    continue
                if text and "hey aries" in text.lower():
                    print("WAKE", flush=True)
    except Exception as exc:
        _print_json({"ok": False, "why": f"Wake listener stopped: {exc}"})
        return 1
    return 0


def main(argv: list[str]) -> int:
    """Dispatch a --mic-* flag. argv is sys.argv[1:]."""
    if not argv:
        return 2
    flag = argv[0]
    if flag == "--mic-probe":
        return mic_probe()
    if flag == "--mic-record":
        if len(argv) < 2:
            _print_json({"ok": False, "why": "mic-record needs a WAV path."})
            return 2
        wav_path = argv[1]
        timeout = float(argv[2]) if len(argv) > 2 else 15.0
        phrase_limit = float(argv[3]) if len(argv) > 3 else 30.0
        return mic_record(wav_path, timeout, phrase_limit)
    if flag == "--mic-wake":
        return mic_wake()
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
