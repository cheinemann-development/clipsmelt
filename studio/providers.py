"""Cloud adapters behind one small interface. Fixed targets, no tools, no redirects.

An adapter turns a request into a `Reply` or raises `AIError`. The error says whether
the provider may have processed the request, because that decides about the booking.
Provider messages are never passed on, they can repeat parts of the request.
"""

import base64
import json
import re
from copy import deepcopy
from dataclasses import dataclass, field

import httpx

from .accounts import Problem


class AIError(Problem):
    def __init__(
        self,
        kind,
        message,
        *,
        billed="no",
        retry=False,
        wait=0.0,
        usage=None,
        response=None,
    ):
        super().__init__(message)
        self.kind = kind
        # „no“: certainly not charged · „maybe“: unknown · „yes“: charged according to usage
        self.billed = billed
        self.retry = retry
        self.wait = wait
        self.usage = usage
        self.response = response


@dataclass
class Reply:
    text: str
    usage: dict | None
    response: str | None
    model: str
    extra: dict = field(default_factory=dict)


def strict_schema(model):
    """JSON schema for structured answers. The full check happens locally with Pydantic."""
    schema = deepcopy(model.model_json_schema())

    def clean(node):
        if isinstance(node, list):
            return [clean(n) for n in node]
        if not isinstance(node, dict):
            return node
        # Property names may be called like a keyword, so handle them separately.
        out = {
            k: clean(v)
            for k, v in node.items()
            if k not in ("default", "title", "pattern", "format", "properties", "$defs")
        }
        if "const" in out:
            # A fixed value as a choice of one, which every provider understands.
            out["enum"] = [out.pop("const")]
        for key in ("properties", "$defs"):
            if key in node:
                out[key] = {name: clean(v) for name, v in node[key].items()}
        if "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return clean(schema)


class OpenAI:
    name = "openai"
    label = "OpenAI"
    base = "https://api.openai.com/v1"
    available = True

    def __init__(self, transport=None):
        # A transport is only injected by tests. The target address stays fixed.
        self.transport = transport

    def client(self, key, read):
        return httpx.Client(
            timeout=httpx.Timeout(read, connect=10),
            headers={"Authorization": "Bearer " + key},
            trust_env=False,
            follow_redirects=False,
            verify=True,
            transport=self.transport,
        )

    def send(self, key, method, path, read=180, **content):
        try:
            with self.client(key, read) as client:
                answer = client.request(method, self.base + path, **content)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise AIError(
                "network",
                "OpenAI nicht erreichbar. Internetverbindung prüfen.",
                retry=True,
            ) from None
        except httpx.TimeoutException:
            raise AIError(
                "timeout",
                "OpenAI hat nicht rechtzeitig geantwortet. Die Kosten dieser Anfrage sind ungeklärt.",
                billed="maybe",
            ) from None
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, ValueError):
            raise AIError(
                "network",
                "Verbindung zu OpenAI während der Anfrage abgebrochen. Kosten ungeklärt.",
                billed="maybe",
            ) from None
        if answer.status_code != 200:
            raise self.refusal(answer)
        try:
            data = answer.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except ValueError:
            raise AIError(
                "invalid",
                "OpenAI hat keine auswertbare Antwort geliefert.",
                billed="maybe",
            ) from None

    def refusal(self, answer):
        status, code = answer.status_code, ""
        try:
            error = answer.json()["error"]
            code = f"{error.get('code') or ''} {error.get('type') or ''}"
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        if status in (401, 403):
            return AIError(
                "auth",
                "OpenAI lehnt den Schlüssel ab. Unter Verbindungen prüfen oder ersetzen.",
            )
        if status == 429 and re.search("quota|credit|billing|spend|usage_limit", code):
            return AIError(
                "quota",
                "Das Guthaben oder Limit beim Anbieter ist ausgeschöpft. Im OpenAI-Konto prüfen.",
            )
        if status == 429:
            try:
                wait = float(answer.headers.get("retry-after", 2))
            except ValueError:
                wait = 2.0
            return AIError(
                "rate",
                "OpenAI begrenzt gerade die Anfragen. Später erneut versuchen.",
                retry=True,
                wait=wait,
            )
        if status == 404:
            return AIError(
                "model",
                "Dieses Modell ist für den Schlüssel nicht verfügbar. Modellwahl prüfen.",
            )
        if 400 <= status < 500:
            return AIError(
                "request",
                f"OpenAI hat die Anfrage abgelehnt (HTTP {status}). Modell und Umfang prüfen.",
            )
        if 300 <= status < 400:
            return AIError(
                "request", "OpenAI hat unerwartet weitergeleitet. Anfrage abgebrochen."
            )
        return AIError(
            "server",
            f"Störung bei OpenAI (HTTP {status}).",
            billed="maybe",
            retry=True,
            wait=2.0,
        )

    def test(self, key, model):
        """Reads the model entry. Costs nothing and sends no content."""
        if not re.fullmatch(r"[\w.:-]{1,80}", model):
            raise Problem("Modellname ungültig.")
        self.send(key, "GET", "/models/" + model, read=20)

    def complete(self, key, model, spec, system, text, images, schema, limit):
        content = [{"type": "input_text", "text": text}]
        for raw in images:
            data = base64.b64encode(raw).decode()
            content.append(
                {
                    "type": "input_image",
                    "image_url": "data:image/jpeg;base64," + data,
                    "detail": "high",
                }
            )
        body = {
            "model": model,
            "store": False,
            "max_output_tokens": limit,
            "input": [
                {"role": "system", "content": [{"type": "input_text", "text": system}]},
                {"role": "user", "content": content},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": re.sub(r"\W", "_", schema.__name__)[:60],
                    "strict": True,
                    "schema": strict_schema(schema),
                }
            },
        }
        if spec.effort:
            body["reasoning"] = {"effort": spec.effort}
        data = self.send(key, "POST", "/responses", json=body)
        usage, response = self.usage(data), self.identifier(data)
        known = {
            "usage": usage,
            "response": response,
            "billed": "yes" if usage else "maybe",
        }
        if data.get("status") == "incomplete":
            reason = (data.get("incomplete_details") or {}).get("reason")
            text = (
                "Der Inhaltsfilter des Anbieters hat die Antwort abgebrochen."
                if reason == "content_filter"
                else "Die Antwort war länger als erlaubt und blieb unvollständig."
            )
            raise AIError("incomplete", text, **known)
        if data.get("status") != "completed":
            raise AIError(
                "server", "OpenAI hat die Anfrage nicht abgeschlossen.", **known
            )
        parts = [
            c
            for item in data.get("output") or []
            if isinstance(item, dict) and item.get("type") == "message"
            for c in item.get("content") or []
            if isinstance(c, dict)
        ]
        if any(c.get("type") == "refusal" for c in parts):
            raise AIError(
                "refused",
                "Das Modell hat diese Aufgabe abgelehnt. Von Hand weiterarbeiten.",
                **known,
            )
        out = "".join(
            c["text"]
            for c in parts
            if c.get("type") == "output_text" and isinstance(c.get("text"), str)
        )
        if not out.strip():
            raise AIError("invalid", "Das Modell hat leer geantwortet.", **known)
        return Reply(out, usage, response, model)

    def identifier(self, data):
        value = data.get("id")
        return (
            value
            if isinstance(value, str) and re.fullmatch(r"[\w-]{6,120}", value)
            else None
        )

    def usage(self, data):
        raw = data.get("usage")
        try:
            tokens, output = raw["input_tokens"], raw["output_tokens"]
            cached = (raw.get("input_tokens_details") or {}).get("cached_tokens") or 0
            values = {"input": tokens, "cached": cached, "output": output}
            if all(type(v) is int and v >= 0 for v in values.values()):
                return values
        except (KeyError, TypeError, AttributeError):
            pass
        return None

    def transcribe(self, key, model, audio, seconds, languages, keywords):
        fields = {"model": model, "response_format": "json"}
        if languages:
            fields["languages[]"] = languages
        if keywords:
            fields["keywords[]"] = [
                re.sub(r"[<>\r\n]", " ", k)[:60] for k in keywords[:40]
            ]
        data = self.send(
            key,
            "POST",
            "/audio/transcriptions",
            read=600,
            data=fields,
            files={"file": ("ton.m4a", audio, "audio/mp4")},
        )
        raw = data.get("usage") or {}
        value = raw.get("seconds") if isinstance(raw, dict) else None
        # A token based answer cannot be priced per minute, so it stays unclear.
        usage = (
            {"seconds": value} if type(value) in (int, float) and value >= 0 else None
        )
        if not isinstance(data.get("text"), str):
            raise AIError(
                "invalid",
                "Keine Transkription erhalten.",
                billed="yes" if usage else "maybe",
                usage=usage,
            )
        return Reply(data["text"], usage, self.identifier(data), model)


class Anthropic:
    """Same interface, selectable by ability. The productive connection is a later extension."""

    name = "anthropic"
    label = "Anthropic"
    available = False

    def test(self, key, model):
        raise Problem(
            "Der Anthropic-Anschluss ist vorbereitet, aber noch nicht freigeschaltet."
        )

    def complete(self, *_args):
        self.test(None, None)

    def transcribe(self, *_args):
        self.test(None, None)


PROVIDERS = {"openai": OpenAI, "anthropic": Anthropic}


def parse(text, schema):
    """Model output is untrusted input: bounded size, exact schema, nothing else."""
    if len(text) > 200_000:
        raise ValueError("zu lang")
    return schema.model_validate(json.loads(text))
