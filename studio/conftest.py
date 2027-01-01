"""Platform limits of the automated tests, simulated in one marked place.

The tests run without a local speech model. Two things are therefore replaced for
the whole run, and only these two:

* `media.hear`, the recognition of one short passage, reports that no model is
  available, so nothing tries to download one. A second recognition then changes
  nothing and the passage stays a point for a person, exactly as on a machine
  without a model.
* `media.hear_all`, the recognition of a finished clip, returns the captions of the
  render plan. This is a stand-in, not a measurement.

Tests that measure real sound replace both with a detector that reads the decoded
samples (see test_speech.py). Set CLIPSMELT_REAL_SPEECH=1 to run with a local model.
"""

import os

import pytest

from clipagent.media import transcribe

from . import media


def _unavailable(*_args, **_kwargs):
    raise transcribe.TranscriptionUnavailable("Kein Sprachmodell in der Testumgebung.")


def _plan_as_speech(_path, job):
    return [dict(w) for w in job.get("timeline") or []], "simuliert"


@pytest.fixture(scope="session", autouse=True)
def no_speech_model():
    if os.environ.get("CLIPSMELT_REAL_SPEECH"):
        yield
        return
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(media, "hear", _unavailable)
        patch.setattr(media, "hear_all", _plan_as_speech)
        yield
