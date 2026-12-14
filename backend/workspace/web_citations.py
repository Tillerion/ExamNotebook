"""Validated external snapshots, separate from course evidence."""
import re
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator

MAX_SNIPPET = 500


def domain(value: str) -> str:
    host = value.strip().rstrip(".").encode("idna").decode().lower()
    if len(host) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")
    ):
        raise ValueError("无效域名")
    return host


class WebCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    citation_id: str = Field(pattern=r"^W[1-8]$")
    title: StrictStr = Field(min_length=1, max_length=160)
    url: StrictStr = Field(max_length=2048)
    domain: StrictStr
    snippet: StrictStr = Field(max_length=MAX_SNIPPET)

    @model_validator(mode="after")
    def check_url(self):
        if re.search(r'[\s\x00-\x1f\x7f\\<>"\u202a-\u202e\u2066-\u2069]', self.url):
            raise ValueError("无效网页地址")
        parsed = urlsplit(self.url)
        if (parsed.scheme not in ("http", "https") or parsed.username is not None
                or parsed.port == 0 or not parsed.hostname
                or domain(parsed.hostname) != self.domain or httpx.URL(self.url).host != parsed.hostname):
            raise ValueError("无效网页地址")
        return self
