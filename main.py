#!/usr/bin/env python3
import asyncio
import logging
import sys

import websockets
from websockets.datastructures import Headers
from websockets.http11 import Response

from app import log as app_log

# Configure logging before app.handler is imported: importing it loads the
# models, and those load messages should already be structured.
app_log.setup()

from app import metrics  # noqa: E402
from app.config import PORT  # noqa: E402
from app.handler import handle  # noqa: E402

log = logging.getLogger("service")

HEALTH_BODY = b'{"status":"ok","service":"realtime-transcribe"}\n'


def is_websocket_upgrade(request):
    connection = request.headers.get("Connection", "")
    upgrade = request.headers.get("Upgrade", "")
    return "upgrade" in connection.lower() or upgrade.lower() == "websocket"


def _response(body: bytes, content_type: str) -> Response:
    headers = Headers()
    headers["Content-Type"] = content_type
    headers["Content-Length"] = str(len(body))
    return Response(200, "OK", headers, body)


def process_request(_connection, request):
    """Answer plain HTTP GETs for /health and /metrics; let upgrades through."""
    if is_websocket_upgrade(request):
        return None
    if request.path in {"/", "/health"}:
        return _response(HEALTH_BODY, "application/json")
    if request.path == "/metrics":
        body, content_type = metrics.render()
        return _response(body, content_type)
    return None


async def main():
    log.info("listening", extra={"port": PORT})
    async with websockets.serve(handle, "0.0.0.0", PORT, process_request=process_request):
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("stopped")
        sys.exit(0)
