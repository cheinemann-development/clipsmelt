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


def connect_youtube(vault, progress):
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    progress("Google-Anmeldung")
    path = vault.root / "youtube-client.json"
    if not path.is_file():
        raise Problem("youtube-client.json fehlt im Studio-Ordner. Siehe Anleitung.")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        raise Problem(
            "youtube-client.json ist ungültig. Bitte erneut herunterladen."
        ) from None
    client = cfg.get("installed") if isinstance(cfg, dict) else None
    if not isinstance(client, dict) or "web" in cfg:
        raise Problem("Bitte einen Google-OAuth-Client vom Typ Desktop verwenden.")
    for field in ("client_id", "client_secret", "auth_uri", "token_uri"):
        if not isinstance(client.get(field), str) or not client[field].strip():
            raise Problem(
                f"In youtube-client.json fehlt {field}. Desktop-Client erneut herunterladen."
            )
    flow = InstalledAppFlow.from_client_config(
        cfg, [YT + "upload", YT + "readonly"], autogenerate_code_verifier=True
    )
    cred = flow.run_local_server(
        host="127.0.0.1",
        port=0,
        timeout_seconds=180,
        prompt="consent",
        authorization_prompt_message=None,
        success_message="Bitte in ClipSmelt prüfen, ob der YouTube-Kanal verbunden wurde.",
    )
    if not cred.refresh_token:
        raise Problem("Google hat keine dauerhafte Anmeldung erlaubt.")
    progress("YouTube-Kanal abrufen")
    selected = channel(build("youtube", "v3", credentials=cred, cache_discovery=False))
    vault.write("youtube", json.loads(cred.to_json()))
    return selected


def youtube(vault):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    data = vault.read("youtube")
    if not data:
        raise Problem("Zuerst YouTube verbinden.")
    cred = Credentials.from_authorized_user_info(data)
    if not cred.valid:
        cred.refresh(Request())
        vault.write("youtube", json.loads(cred.to_json()))
    return build("youtube", "v3", credentials=cred, cache_discovery=False)


NO_CHANNEL = (
    "Kein YouTube-Kanal für dieses Konto gefunden. Auf YouTube einen Kanal erstellen "
    "oder das richtige Konto auswählen. Danach unter Verbindungen erneut „Kanal verbinden“ wählen."
)


def channel(service):
    from googleapiclient.errors import HttpError

    try:
        result = service.channels().list(part="snippet", mine=True).execute()
    except HttpError as exc:
        if isinstance(exc.error_details, list) and any(
            isinstance(entry, dict) and entry.get("reason") == "youtubeSignupRequired"
            for entry in exc.error_details
        ):
            raise Problem(NO_CHANNEL) from None
        raise
    invalid = "Unvollständige Kanalinformationen von YouTube. Bitte erneut versuchen."
    if not isinstance(result, dict):
        raise Problem(invalid)
    items = result.get("items")
    page = result.get("pageInfo")
    if items == [] or (
        items is None and isinstance(page, dict) and page.get("totalResults") == 0
    ):
        raise Problem(NO_CHANNEL)
    if not isinstance(items, list):
        raise Problem(invalid)
    if len(items) != 1:
        raise Problem("Bitte genau einen YouTube-Kanal auswählen.")
    item = items[0]
    if not isinstance(item, dict) or not isinstance(item.get("snippet"), dict):
        raise Problem(invalid)
    cid, title = item.get("id"), item["snippet"].get("title")
    if not all(isinstance(value, str) and value.strip() for value in (cid, title)):
        raise Problem(invalid)
    return {"id": cid, "name": title}


def upload(service, path, title, description, visibility, synthetic, *, sponsored):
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
            "paidProductPlacementDetails": {"hasPaidProductPlacement": sponsored},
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
    stats = next(
        (stats for vid, stats in video_stats(service, [video_id]) if vid == video_id),
        None,
    )
    if stats is None:
        raise Problem("YouTube meldet noch keine Videodaten. Später erneut prüfen.")
    return stats


def video_stats(service, ids):
    for offset in range(0, len(ids), 50):
        response = (
            service.videos()
            .list(
                id=",".join(ids[offset : offset + 50]),
                part="status,statistics,snippet,paidProductPlacementDetails",
            )
            .execute()
        )
        for v in response.get("items", []):
            views = v.get("statistics", {}).get("viewCount")
            yield (
                v["id"],
                {
                    "visibility": v["status"]["privacyStatus"],
                    "processing": v["status"]["uploadStatus"],
                    "paid": v.get("paidProductPlacementDetails", {}).get(
                        "hasPaidProductPlacement", False
                    ),
                    "channel": v["snippet"]["channelId"],
                    "actual_title": v["snippet"].get("title"),
                    "views": int(views) if views is not None else None,
                },
            )
