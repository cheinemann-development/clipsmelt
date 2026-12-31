"""Offline checks for connecting a YouTube channel."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.errors import HttpError

from .accounts import Problem, channel
from .app import Action, Studio


def fake_service(result):
    service = Mock()
    service.channels.return_value.list.return_value.execute.return_value = result
    return service


@pytest.mark.parametrize("response", [{"pageInfo": {"totalResults": 0}}, {"items": []}])
def test_no_channel(response):
    with pytest.raises(Problem, match="Kanal erstellen"):
        channel(fake_service(response))


def test_signup_required():
    service = fake_service(None)
    service.channels.return_value.list.return_value.execute.side_effect = HttpError(
        SimpleNamespace(status=401, reason="Unauthorized"),
        b'{"error":{"message":"private","errors":[{"reason":"youtubeSignupRequired"}]}}',
    )
    with pytest.raises(Problem, match="Kanal erstellen") as exc:
        channel(service)
    assert "private" not in str(exc.value)


@pytest.mark.parametrize("response", [{}, {"items": [{"id": "UC1", "snippet": {}}]}])
def test_incomplete_response(response):
    with pytest.raises(Problem, match="Unvollständige"):
        channel(fake_service(response))


def test_connect_only_replaces_verified_channel(tmp_path, monkeypatch):
    studio = Studio(tmp_path)
    studio.vault.write = Mock()
    old = {"id": "UC1", "name": "Alt"}
    studio.save(studio.data, channel=old)
    action = Action(action="youtube")
    client = {
        "client_id": "test",
        "auth_uri": "https://example.org/auth",
        "token_uri": "https://example.org/token",
    }
    path = tmp_path / "youtube-client.json"
    path.write_text(json.dumps({"installed": client}))
    login = Mock()
    monkeypatch.setattr(InstalledAppFlow, "run_local_server", login)
    studio.worker(studio.action, (action,))
    assert "client_secret" in studio.error
    login.assert_not_called()

    client["client_secret"] = "test"
    path.write_text(json.dumps({"installed": client}))
    login.return_value.to_json.return_value = '{"token":"test"}'
    result = {"pageInfo": {"totalResults": 0}}
    service = fake_service(result)
    monkeypatch.setattr("googleapiclient.discovery.build", Mock(return_value=service))
    studio.worker(studio.action, (action,))
    assert "Kanal erstellen" in studio.error
    assert studio.data["channel"] == old
    studio.vault.write.assert_not_called()

    result.clear()
    result["items"] = [{"id": "UC2", "snippet": {"title": "Neu"}}]
    studio.action(action)
    assert studio.data["channel"] == {"id": "UC2", "name": "Neu"}
    studio.vault.write.assert_called_once_with("youtube", {"token": "test"})
