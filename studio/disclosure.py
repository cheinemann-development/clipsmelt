"""One local disclosure recording per batch. Only fixed phrases reach SAPI."""

import os

from .accounts import Problem


def synthesize(path, language):
    if os.name != "nt":
        raise Problem("Windows-Sprachausgabe nicht verfügbar. Eigene WAV wählen.")
    import pythoncom
    from win32com.client import Dispatch

    english = language == "en"
    target = 9 if english else 7
    pythoncom.CoInitialize()
    try:
        speaker = Dispatch("SAPI.SpVoice")
        voices = speaker.GetVoices()
        for i in range(voices.Count):
            token = voices.Item(i)
            if int(token.GetAttribute("Language").split(";")[0], 16) & 0x3FF == target:
                speaker.Voice = token
                break
        else:
            raise Problem(
                "Passende Windows-Stimme fehlt. Sprachpaket installieren oder eigene WAV wählen."
            )
        stream = Dispatch("SAPI.SpFileStream")
        stream.Open(str(path.resolve()), 3, False)
        try:
            speaker.AudioOutputStream = stream
            speaker.Speak("Paid promotion." if english else "Bezahlte Werbung.", 0)
        finally:
            stream.Close()
    finally:
        pythoncom.CoUninitialize()


def prepare(folder, job):
    if job["campaign"]["id"] == "local" or job["demo"]:
        return {}
    path = folder / "voice.wav"
    if path.exists():
        return {"voice_source": "Eigene WAV"}
    if not job.get("auto_voice"):
        return {"voice_source": "Originalton"}
    try:
        synthesize(path, job["language"])
        if not path.is_file() or path.stat().st_size <= 44:
            raise Problem("Sprachausgabe leer. Eigene WAV wählen.")
        return {"voice_source": "Windows-Stimme"}
    except Exception as exc:  # noqa: BLE001 - COM may raise platform-specific errors.
        path.unlink(missing_ok=True)
        return {
            "voice_error": str(exc)
            if isinstance(exc, Problem)
            else "Windows-Sprachausgabe fehlgeschlagen. Stimme prüfen oder WAV wählen."
        }


def placement(words, start, duration, length):
    """Find a real gap in the first ten seconds. None means speech would be covered."""
    limit = min(duration, 9.95)
    at = 0.0
    for word in words:
        if at + length <= min(word["s"] - start, limit):
            return round(at, 3)
        at = max(at, word["e"] - start + 0.03)
    return None
