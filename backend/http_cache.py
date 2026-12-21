"""Conditional JSON responses for lists the app polls."""

import hashlib
import json

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder


def etag_json(request: Request, payload, *, encoded: bytes | None = None) -> Response:
    """The payload as JSON with an ETag; `304` and no body when the client already has it.
    Call it from a plain `def` route so the encoding runs in the request's worker thread."""
    body = encoded if encoded is not None else json.dumps(jsonable_encoder(payload), ensure_ascii=False, separators=(",", ":")).encode()
    etag = '"' + hashlib.blake2b(body, digest_size=16).hexdigest() + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if etag in (request.headers.get("if-none-match") or "").split(", "):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)
