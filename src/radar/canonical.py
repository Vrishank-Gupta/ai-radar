"""Canonical URLs: one URL per piece of content, so the same launch from 8 sources is one item."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

DROP_PARAMS = {
    "ref", "ref_src", "ref_url", "source", "fbclid", "gclid", "dclid", "mc_cid", "mc_eid",
    "igshid", "si", "feature", "cmpid", "share", "s", "r", "trk", "spm", "_hsenc", "_hsmi",
    "mkt_tok", "oly_enc_id", "oly_anon_id", "vero_id", "__s", "rss",
}
_ARXIV = re.compile(r"^/(abs|pdf|html)/(\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(v\d+)?(\.pdf)?/?$")
_HF_PAPER = re.compile(r"^/papers/(\d{4}\.\d{4,5})/?$")


def canonical_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return url
    host = parts.hostname.lower() if parts.hostname else ""
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m.") and host[2:] in ("youtube.com", "wikipedia.org"):
        host = host[2:]
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
             if not k.lower().startswith("utm_") and k.lower() not in DROP_PARAMS]

    # Same paper on HF Papers and arXiv -> one canonical arXiv URL.
    if host == "huggingface.co" and (m := _HF_PAPER.match(path)):
        return f"https://arxiv.org/abs/{m.group(1)}"
    if host in ("arxiv.org", "export.arxiv.org") and (m := _ARXIV.match(path)):
        return f"https://arxiv.org/abs/{m.group(2)}"
    # YouTube short links and shorts -> watch?v=
    if host == "youtu.be" and path.strip("/"):
        return f"https://youtube.com/watch?v={path.strip('/')}"
    if host == "youtube.com" and path.startswith("/shorts/"):
        return f"https://youtube.com/watch?v={path.split('/')[2]}"
    if host == "youtube.com" and path == "/watch":
        query = [(k, v) for k, v in query if k == "v"]

    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query.sort()
    return urlunsplit(("https", host, path, urlencode(query), ""))
