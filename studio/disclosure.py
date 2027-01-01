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


def placement(
    words, start, duration, length, heard=(), before=0.0, after=0.03, first=0.0
):
    """Find a real gap in the first ten seconds. None means speech would be covered.

    A gap in the text alone proves nothing: `heard` holds the passages in which a
    voice is audible on the cut conversation, whether they have a caption or not.
    The notice keeps `after` seconds behind the last syllable and `before` seconds
    ahead of the next one. `first` is the earliest moment the sound can begin at,
    for a recording that opens with silence.
    """
    limit = min(duration, 9.95)
    busy = sorted(
        [(w["s"] - start, w["e"] - start) for w in words]
        + [(a - start, b - start) for a, b in heard]
    )
    at = first
    for a, b in busy:
        if at + length <= min(a - before, limit):
            return round(at, 3)
        at = max(at, b + after)
    return None
