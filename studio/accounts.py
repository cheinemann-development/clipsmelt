"""Only the interactive Windows user can decrypt stored OAuth credentials."""

import asyncio
import json
import re
import webbrowser
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

MCP = "https://mcp.contentrewards.com/mcp"
YT = "https://www.googleapis.com/auth/youtube."
CALLBACK = "http://127.0.0.1:8766/callback"


class Problem(Exception):
    """Safe message for the local UI."""


class Vault:
    def __init__(self, root):
        self.root = root

    def read(self, key):
        path = self.root / (key + ".dpapi")
        if not path.exists():
            return None
        import win32crypt

        return json.loads(
            win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1]
        )

    def write(self, key, data):
        import win32crypt

        path = self.root / (key + ".dpapi")
        temp = path.with_suffix(".tmp")
        temp.write_bytes(
            win32crypt.CryptProtectData(
                json.dumps(data).encode(), "ClipSmelt", None, None, None, 1
            )
        )
        temp.replace(path)

    async def get_tokens(self):
        data = self.read("creator")
        return OAuthToken.model_validate(data) if data else None

    async def set_tokens(self, tokens):
        self.write("creator", tokens.model_dump(mode="json"))

    async def get_client_info(self):
        data = self.read("registration")
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def set_client_info(self, client):
        self.write("registration", client.model_dump(mode="json"))


class Callback(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path != "/callback":
            return self.send_error(404)
        args = parse_qs(url.query)
        self.server.result = (args.get("code", [""])[0], args.get("state", [None])[0])
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Zurueck zu ClipSmelt. Bitte dort den Anmeldestatus pruefen.")


@asynccontextmanager
async def creator(vault):
    # The SDK discovers the authorization server, registers a public client,
    # generates PKCE and validates the returned state before exchanging the code.
    server = None

    async def redirect(url):
        nonlocal server
        if urlsplit(url).scheme != "https":
            raise Problem("Unsichere Anmeldeseite abgelehnt.")
        server = HTTPServer(("127.0.0.1", 8766), Callback)
        server.timeout = 180
        webbrowser.open(url)

    async def callback():
        await asyncio.to_thread(server.handle_request)
        if not getattr(server, "result", None) or not server.result[0]:
            raise Problem("Anmeldung abgebrochen oder abgelaufen.")
        return server.result

    auth = OAuthClientProvider(
        server_url=MCP,
        storage=vault,
        redirect_handler=redirect,
        callback_handler=callback,
        client_metadata=OAuthClientMetadata(
            client_name="ClipSmelt Studio",
            redirect_uris=[CALLBACK],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
        ),
    )
    try:
        async with (
            httpx.AsyncClient(auth=auth, timeout=210, follow_redirects=False) as http,
            streamable_http_client(MCP, http_client=http) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session
    finally:
        if server:
            server.server_close()


async def call(session, name, intent, **args):
    reply = await session.call_tool(name, {"intent": intent, **args})
    if reply.isError:
        raise Problem(
            f"Content Rewards hat {name} abgelehnt. Zugriff und Kampagnenregeln prüfen."
        )
    data = reply.structuredContent
    if data is None and reply.content:
        data = json.loads(reply.content[0].text)
    if not isinstance(data, dict):
        raise Problem("Content Rewards hat keine auswertbare Antwort geliefert.")
    return data


async def pages(session, name, intent):
    args = {}
    seen = set()
    while True:
        page = await call(session, name, intent, **args)
        for item in page["data"]:
            yield item
        if page["has_more"] is False:
            return
        cursor = page["next_cursor"]
        if not cursor or cursor in seen:
            raise Problem("Unvollständige Seiten von Content Rewards.")
        seen.add(cursor)
        args["cursor"] = cursor


async def available(session):
    from mcp.types import PaginatedRequestParams

    cursor = None
    seen = set()
    names = set()
    while True:
        page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        names.update(t.name for t in page.tools)
        cursor = page.nextCursor
        if not cursor:
            return names
        if cursor in seen:
            raise Problem(
                "Content Rewards konnte die Berechtigungen nicht vollständig laden."
            )
        seen.add(cursor)


async def campaigns(session):
    result = []
    async for item in pages(
        session, "list_my_campaigns", "Show my YouTube campaigns in my local editor."
    ):
        yt = next(
            (p for p in (item["platforms"] or []) if p["platform"] == "youtube"), None
        )
        if yt and item["status"] == "active":
            result.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "brief": item.get("description") or "",
                    "rate": yt.get("rate"),
                    "kind": item["type"],
                    "minimum": yt.get("min_views"),
                }
            )

    # Only compare scalar CPM amounts in the same currency.
    def key(c):
        r = c["rate"] or {}
        return (c["kind"] != "cpm", r.get("currency", "~"), -r.get("value", 0))

    return sorted(result, key=key)


async def payouts(session):
    totals = {}
    async for item in pages(
        session,
        "list_my_payouts",
        "Show my account payouts by currency and settlement status.",
    ):
        status = item["status"]
        if status in ("paid", "pending"):
            m = item["amount"]
            totals.setdefault(m["currency"], {"paid": 0, "pending": 0})[status] += m[
                "value"
            ]
    return totals


async def submission(session, job):
    cid = job["campaign"]["id"]
    if job.get("receipt"):
        answer = await call(
            session,
            "get_my_submission",
            "Check the status of my submitted Short.",
            id=job["receipt"],
        )
    else:
        answer = await call(
            session,
            "create_my_submission",
            "Submit the YouTube Short I approved for this campaign.",
            campaign=cid,
            url=job["url"],
            idempotency_key=job["key"],
        )
    receipt = answer.get("id", "")
    if (
        answer.get("object") != "submission"
        or not re.fullmatch("sub_[a-z0-9]+", receipt)
        or answer.get("campaign") != cid
        or not answer.get("status")
        or job.get("receipt", receipt) != receipt
    ):
        raise Problem("Keine passende Einreichungs-ID. Status im Creator-Konto prüfen.")
    return {
        "receipt": receipt,
        "review": "deleted" if answer.get("deleted") else answer["status"],
    }


def youtube(vault, connect=False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    if connect:
        path = vault.root / "youtube-client.json"
        if not path.is_file():
            raise Problem(
                "youtube-client.json fehlt im Studio-Ordner. Siehe Anleitung."
            )
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        if "installed" not in cfg:
            raise Problem("Bitte einen Google-OAuth-Client vom Typ Desktop verwenden.")
        flow = InstalledAppFlow.from_client_config(
            cfg, [YT + "upload", YT + "readonly"], autogenerate_code_verifier=True
        )
        cred = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            timeout_seconds=180,
            prompt="consent",
            authorization_prompt_message=None,
        )
        if not cred.refresh_token:
            raise Problem("Google hat keine dauerhafte Anmeldung erlaubt.")
    else:
        data = vault.read("youtube")
        if not data:
            raise Problem("Zuerst YouTube verbinden.")
        cred = Credentials.from_authorized_user_info(data)
        if not cred.valid:
            cred.refresh(Request())
    vault.write("youtube", json.loads(cred.to_json()))
    return build("youtube", "v3", credentials=cred, cache_discovery=False)


def channel(service):
    items = service.channels().list(part="snippet", mine=True).execute()["items"]
    if len(items) != 1:
        raise Problem("Bitte genau einen YouTube-Kanal auswählen.")
    return {"id": items[0]["id"], "name": items[0]["snippet"]["title"]}


def upload(service, path, title, description, visibility, synthetic):
    from googleapiclient.http import MediaFileUpload

    request = service.videos().insert(
        part="snippet,status,paidProductPlacementDetails",
        notifySubscribers=False,
        body={
            "snippet": {"title": title, "description": description, "categoryId": "22"},
            "status": {
                "privacyStatus": visibility,
                "selfDeclaredMadeForKids": False,
                "containsSyntheticMedia": synthetic,
            },
            "paidProductPlacementDetails": {"hasPaidProductPlacement": True},
        },
        media_body=MediaFileUpload(
            str(path), mimetype="video/mp4", chunksize=8388608, resumable=True
        ),
    )
    video = None
    while video is None:
        _, video = request.next_chunk(num_retries=2)
    return video["id"]


def details(service, video_id):
    items = (
        service.videos()
        .list(id=video_id, part="status,statistics,snippet,paidProductPlacementDetails")
        .execute()["items"]
    )
    if not items:
        raise Problem("YouTube meldet noch keine Videodaten. Später erneut prüfen.")
    v = items[0]
    return {
        "visibility": v["status"]["privacyStatus"],
        "processing": v["status"]["uploadStatus"],
        "paid": v.get("paidProductPlacementDetails", {}).get(
            "hasPaidProductPlacement", False
        ),
        "channel": v["snippet"]["channelId"],
        "views": int(v.get("statistics", {}).get("viewCount", 0)),
    }
