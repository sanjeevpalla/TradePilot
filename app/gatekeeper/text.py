"""Text helpers for exact and near-duplicate matching (Spec v2 §6)."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_WS = re.compile(r"\s+")
_NON_WORD = re.compile(r"[^\w\s]")
# Query parameters that only track the click, never identify the article.
_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|ref|ref_src|cmpid|from|oc|ito|_ga|mc_cid|mc_eid)$", re.I)
# "X Limited has informed the Exchange about ..." / "... regarding ..." (NSE filing boilerplate)
_FILING_LEAD = re.compile(r"^.*?\bhas informed the exchange\b\s*(?:about|regarding|that)?\s*[:\-]?\s*", re.I)
_SUBJECT = re.compile(r"\|\s*SUBJECT:\s*(.+?)\s*$", re.I | re.S)


def normalize(text: str) -> str:
    """Lowercase, punctuation removed, spaces collapsed (Spec v2 §6 stage 1)."""
    return _WS.sub(" ", _NON_WORD.sub(" ", text.casefold())).strip()


def canonical_url(url: str | None) -> str | None:
    """Scheme and host lowercased, tracking parameters, fragment and trailing slash removed."""
    if not url:
        return None
    parts = urlsplit(url.strip())
    if not parts.netloc:
        return None
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)))
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("https" if parts.scheme in ("http", "https") else parts.scheme,
                       parts.netloc.lower().removeprefix("www."), path, query, ""))  # fmt: skip


def url_hash(url: str | None) -> str | None:
    c = canonical_url(url)
    return hashlib.sha256(c.encode("utf-8")).hexdigest() if c else None


def shingles(text: str, k: int) -> frozenset[str]:
    """Character k-grams of the normalized text. Short texts give one shingle (the whole text)."""
    t = normalize(text)
    if len(t) <= k:
        return frozenset([t]) if t else frozenset()
    return frozenset(t[i : i + k] for i in range(len(t) - k + 1))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def filing_subject(body: str | None) -> str | None:
    """The category NSE's RSS feed appends to each announcement: '... |SUBJECT: General Updates'."""
    if not body:
        return None
    m = _SUBJECT.search(body)
    return m.group(1).strip() if m else None


def strip_filing_lead(headline: str) -> str:
    """'Welspun Corp Limited has informed the Exchange about General Updates - X' -> 'General Updates - X'."""
    rest = _FILING_LEAD.sub("", headline, count=1)
    return rest or headline


def embed_text(headline: str, company: str | None, is_filing: bool) -> str:
    """Text sent to the embedding model. Filings drop the boilerplate lead, which would otherwise make every
    filing of a company look alike, and keep the company name."""
    if is_filing:
        rest = strip_filing_lead(headline)  # also drops the RSS "Company Limited: " title prefix
        return f"{company}: {rest}" if company else rest
    return headline
