"""Content negotiation for public Vite outputs only. Never buffer proxy traffic."""

import re

from starlette.responses import Response
from starlette.staticfiles import StaticFiles


PUBLIC_CACHE = "public, max-age=31536000, immutable"


def qualities(header: str) -> dict[str, float]:
    values = {}
    for item in header.lower().split(","):
        name, _, params = item.strip().partition(";")
        try:
            q = float(params.strip().removeprefix("q=")) if params else 1
        except ValueError:
            q = 0
        values[name.strip()] = q if 0 <= q <= 1 else 0
    return values


async def public_asset(directory, name, request):
    files = StaticFiles(directory=directory)
    if not re.fullmatch(r"[A-Za-z0-9._-]+-[A-Za-z0-9_-]{8}[.](?:m?js|css)", name) or not (directory / name).is_file():
        return await files.get_response(name, request.scope)
    q = qualities(",".join(request.headers.getlist("accept-encoding")))
    choices = {"identity": q.get("identity", 0 if q.get("*") == 0 else 0.001)}
    suffixes = {"br": ".br", "gzip": ".gz"}
    if "range" not in request.headers:
        for coding, suffix in suffixes.items():
            if (directory / (name + suffix)).is_file():
                choices[coding] = q.get(coding, q.get("*", 0))
    coding = max(choices, key=lambda k: (choices[k], k != "identity"))
    if not choices[coding]:
        return Response(status_code=406, headers={"Vary": "Accept-Encoding"})
    reply = await files.get_response(name + suffixes.get(coding, ""), request.scope)
    if reply.status_code in (200, 206, 304):
        reply.headers["Cache-Control"] = PUBLIC_CACHE
        reply.headers["Vary"] = "Accept-Encoding"
        if coding != "identity":
            reply.headers["Content-Encoding"] = coding
            reply.headers["Content-Type"] = "text/css" if name.endswith(".css") else "text/javascript"
    return reply
