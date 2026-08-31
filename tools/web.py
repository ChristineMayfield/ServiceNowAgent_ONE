"""
Web tools — restricted to ServiceNow-published sites ONLY.

The allowlist lives in config.WEB_ALLOWLIST and is enforced here in Python.
It is deliberately NOT a prompt instruction: a model cannot talk its way past
_check_allowed().

No caching. Every fetch is live, consistent with the project's freshness policy.
Fetched page text is stored as working memory for the current run only.
"""

import re
import requests
from urllib.parse import urlparse

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import WEB_ALLOWLIST

HEADERS = {"User-Agent": "sn-agent/1.0 (local research tool)"}
FETCH_TIMEOUT = 30
MAX_PAGE_CHARS = 6000   # stored content cap; the prompt sees a summary, not this


def _check_allowed(url):
    """Returns None if allowed, else an error dict. Subdomains of allowed hosts pass."""
    try:
        parsed = urlparse(url)
    except Exception:
        return {"error": f"Unparseable URL: {url}"}

    if parsed.scheme not in ("http", "https"):
        return {"error": f"Only http/https URLs allowed, got scheme '{parsed.scheme}'"}

    host = (parsed.hostname or "").lower()
    if not host:
        return {"error": f"No hostname in URL: {url}"}

    for allowed in WEB_ALLOWLIST:
        if host == allowed or host.endswith("." + allowed):
            return None

    return {
        "error": f"BLOCKED_DOMAIN: '{host}' is not a ServiceNow-published site.",
        "allowed_domains": WEB_ALLOWLIST,
        "hint": "Only ServiceNow's own documentation and developer sites may be fetched.",
    }


def _strip_html(html):
    """Crude tag strip. Good enough to feed a summarizer; not a parser."""
    html = re.sub(r"(?is)<(script|style|nav|footer|header)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    text = re.sub(r"&[a-z]+;", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def fetch_servicenow_page(url: str) -> dict:
    """
    Fetch one page from an allowlisted ServiceNow domain and return its text.
    Text is truncated; it is intended to be summarized, not quoted at length.
    """
    blocked = _check_allowed(url)
    if blocked:
        return blocked

    try:
        resp = requests.get(url, headers=HEADERS, timeout=FETCH_TIMEOUT)
        resp.raise_for_status()
    except requests.HTTPError as e:
        return {"error": f"HTTP error fetching {url}: {e}"}
    except requests.RequestException as e:
        return {"error": f"Request failed for {url}: {e}"}

    text = _strip_html(resp.text)
    truncated = len(text) > MAX_PAGE_CHARS

    return {
        "url": url,
        "chars": len(text),
        "truncated": truncated,
        "text": text[:MAX_PAGE_CHARS],
        "note": ("Summarize or paraphrase this content. Do not reproduce long "
                 "verbatim passages — it is ServiceNow's copyrighted documentation."),
    }


def search_servicenow_docs(query: str) -> dict:
    """
    Point the agent at the right ServiceNow doc-search URLs for a query.
    Does not scrape a search engine — it builds official on-site search URLs,
    which fetch_servicenow_page can then retrieve.
    """
    q = requests.utils.quote(query)
    return {
        "query": query,
        "note": ("These are ServiceNow's own on-site search URLs. Fetch one with "
                 "fetch_servicenow_page to read results."),
        "urls": [
            f"https://www.servicenow.com/search.html?q={q}",
            f"https://docs.servicenow.com/search?q={q}",
            f"https://developer.servicenow.com/dev.do#!/search/latest/{q}",
        ],
    }


def check_url_allowed(url: str) -> dict:
    """Test whether a URL would be permitted, without fetching it."""
    blocked = _check_allowed(url)
    if blocked:
        return {"url": url, "allowed": False, "reason": blocked["error"]}
    return {"url": url, "allowed": True, "allowed_domains": WEB_ALLOWLIST}


WEB_TOOL_REGISTRY = {
    "fetch_servicenow_page": (
        fetch_servicenow_page,
        "Arg: full URL. Fetches and returns the text of one page from a "
        "ServiceNow-published site (servicenow.com, docs., developer., community., "
        "support.). Any other domain is refused. Use for API reference, product "
        "docs, and release notes. Summarize the result — never quote at length."
    ),
    "search_servicenow_docs": (
        search_servicenow_docs,
        "Arg: search terms. Returns ServiceNow's own on-site search URLs for those "
        "terms. Follow up with fetch_servicenow_page on one of the returned URLs."
    ),
    "check_url_allowed": (
        check_url_allowed,
        "Arg: URL. Reports whether that URL is on the ServiceNow allowlist, without "
        "fetching it. Use if unsure before calling fetch_servicenow_page."
    ),
}


if __name__ == "__main__":
    import json
    print(json.dumps(check_url_allowed("https://docs.servicenow.com/x"), indent=2))
    print(json.dumps(check_url_allowed("https://evil.example.com/x"), indent=2))
    print(json.dumps(search_servicenow_docs("GlideRecord addQuery"), indent=2))
