"""
A small tool server that lets Claude read whole web pages.

Claude Code's own page tool has a helper model summarise each page first. This one
hands over the page's text as it is. Claude Code starts it for a research call and
talks to it over stdin and stdout (the Model Context Protocol, stdio transport).

It only ever downloads public pages. It refuses private addresses and blocked sites,
also after a redirect, and keeps to each site's robots.txt.
"""

from __future__ import annotations

import codecs
import io
import ipaddress
import json
import os
import re
import socket
import sys
import urllib.robotparser
from functools import lru_cache
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import requests

# The bot must not see the community prediction or other bots (Metaculus). The owner
# ruled out Polymarket, and Kalshi's terms do not allow its data to be used with AI.
BLOCKED_SITES = ("metaculus.com", "polymarket.com", "kalshi.com")

AGENT = "ResearchPageReader"
HEADERS = {"User-Agent": f"Mozilla/5.0 (compatible; {AGENT}/1.0)"}
TIMEOUT = (10, 20)
MAX_BYTES = 8_000_000
MAX_REDIRECTS = 5
CHUNK = 24_000  # characters per call, which stays under Claude Code's limit for tools
MAX_LINKS = 150

TOOL = {
    "name": "read_page",
    "description": "Downloads a public web page or PDF and returns its full text, "
    f"word for word, up to {CHUNK} characters at a time. For a longer page, call it "
    "again with the `start` it gives you. Set `links` to true to get the page's links "
    "instead, for example to find a data file or the next page.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "start": {"type": "integer", "minimum": 0, "default": 0},
            "links": {"type": "boolean", "default": False},
        },
        "required": ["url"],
    },
}


class PageError(Exception):
    """Says in plain words why a page cannot be read."""


def read_page(url: str, start: int = 0, links: bool = False) -> str:
    address, kind, body = _download(url)
    if "pdf" in kind or body[:5] == b"%PDF-":
        if links:
            raise PageError("a PDF has no link list")
        text = _pdf_text(body)
    elif re.search(r"html|xml|json|text|csv|javascript", kind) or not kind:
        source = body.decode(_charset(kind, body), errors="replace")
        if "html" not in kind and "<html" not in source[:2000].lower():
            text = source
        else:
            page = _Page(address)
            page.feed(source)
            page.close()
            if links:
                return "\n".join(list(dict.fromkeys(page.links))[:MAX_LINKS]) or "None"
            text = page.text()
    else:
        raise PageError(f"this is not a text page ({kind.split(';')[0]})")

    if len(text) < 200:
        text += (
            "\n[Very little text. The page may need JavaScript: try another source.]"
        )
    part = text[start : start + CHUNK]
    if not part:
        raise PageError(f"the page has only {len(text)} characters")
    end = start + len(part)
    more = f" For more, use start={end}." if end < len(text) else ""
    return f"[Characters {start} to {end} of {len(text)}.{more}]\n\n{part}"


################################### DOWNLOADING ###################################


def _download(url: str) -> tuple[str, str, bytes]:
    with requests.Session() as session:
        session.headers.update(HEADERS)
        for _ in range(MAX_REDIRECTS + 1):
            check_address(url)
            if not _robots(urljoin(url, "/robots.txt")).can_fetch(AGENT, url):
                raise PageError("the site's robots.txt does not allow it")
            try:
                with session.get(
                    url, timeout=TIMEOUT, stream=True, allow_redirects=False
                ) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["Location"])
                        continue
                    if response.status_code != 200:
                        raise PageError(
                            f"the site answered HTTP {response.status_code}"
                        )
                    body = b""
                    for block in response.iter_content(65536):
                        body += block
                        if len(body) > MAX_BYTES:
                            raise PageError("the file is too large")
                    return url, response.headers.get("Content-Type", "").lower(), body
            except requests.RequestException as error:
                raise PageError(f"no answer ({type(error).__name__})") from None
    raise PageError("too many redirects")


def check_address(url: str) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise PageError("only http and https addresses work")
    # Looks at the whole address, so that archived copies are refused as well.
    if any(site in unquote(url).lower() for site in BLOCKED_SITES):
        raise PageError("this site is off limits for the bot")
    if parts.port not in (None, 80, 443) or parts.username or parts.password:
        raise PageError("only ordinary public addresses work")
    if not _is_public(host):
        raise PageError("only public addresses work")


def _is_public(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    if "." not in host or host.endswith((".local", ".internal", ".localhost")):
        return False
    if os.getenv("HTTPS_PROXY") or os.getenv("https_proxy"):
        return True  # the proxy looks the name up, and applies its own rules
    try:
        found = {entry[4][0] for entry in socket.getaddrinfo(host, 443)}
    except OSError:
        raise PageError("the site does not exist") from None
    return all(ipaddress.ip_address(str(address)).is_global for address in found)


@lru_cache(maxsize=64)
def _robots(address: str) -> urllib.robotparser.RobotFileParser:
    rules = urllib.robotparser.RobotFileParser()
    try:
        response = requests.get(address, headers=HEADERS, timeout=TIMEOUT)
        lines = response.text.splitlines() if response.status_code == 200 else []
        if response.status_code >= 500:
            lines = ["User-agent: *", "Disallow: /"]
    except requests.RequestException:
        lines = []  # if the site is down, the page itself will say so
    rules.parse(lines)
    return rules


###################################### READING ####################################


def _charset(kind: str, body: bytes) -> str:
    found = re.search(r"charset=[\"']?([\w-]+)", kind) or re.search(
        r"charset=[\"']?([\w-]+)", body[:2048].decode("ascii", errors="ignore")
    )
    try:
        return codecs.lookup(found[1]).name if found else "utf-8"
    except LookupError:
        return "utf-8"


def _pdf_text(body: bytes) -> str:
    from pypdf import PdfReader  # slow to load, and seldom needed

    try:
        pages = [page.extract_text() for page in PdfReader(io.BytesIO(body)).pages]
    except Exception as error:
        raise PageError(f"the PDF cannot be read ({type(error).__name__})") from None
    return "\n\n".join(pages)


class _Page(HTMLParser):
    """Keeps the visible text, one line per block, with table cells apart."""

    SKIPPED = {"script", "style", "noscript", "template", "svg", "iframe"}
    BLOCKS = set(
        "p div section article main header footer nav aside ul ol li table tr br hr "
        "h1 h2 h3 h4 h5 h6 blockquote pre dl dt dd form figure figcaption title".split()
    )

    def __init__(self, address: str) -> None:
        super().__init__(convert_charrefs=True)
        self.address = address
        self.links: list[str] = []
        self._parts: list[str] = []
        self._skipping: list[str] = []
        self._link: tuple[str, int] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIPPED:
            self._skipping.append(tag)
        elif tag in self.BLOCKS:
            self._parts.append("\n")
        elif tag in ("td", "th"):
            self._parts.append(" | ")
        elif tag == "a":
            target = dict(attrs).get("href") or ""
            if target and not target.startswith(("#", "javascript:", "mailto:")):
                self._link = (urljoin(self.address, target), len(self._parts))

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skipping:
            # Also closes anything inside it that was never closed.
            del self._skipping[self._skipping.index(tag) :]
        elif tag in self.BLOCKS:
            self._parts.append("\n")
        elif tag in ("a", "button", "option", "label"):
            self._parts.append(" ")  # menus often put these side by side
            if tag == "a" and self._link:
                target, first = self._link
                label = " ".join("".join(self._parts[first:]).split())
                self.links.append(f"{label[:100] or '(no text)'}: {target}")
                self._link = None

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._parts.append(re.sub(r"\s+", " ", data))

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._parts).split("\n"))
        return "\n".join(line for line in lines if line.strip(" |"))


################################### THE TOOL SERVER ################################


def answer(message: dict[str, Any]) -> dict[str, Any] | None:
    """One reply to one message, or None if it needs none."""
    if "id" not in message:
        return None
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        version = params.get("protocolVersion", "2025-06-18")
        about = {"name": "pages", "version": "1"}
        result = {"capabilities": {"tools": {}}, "serverInfo": about}
        return {**reply, "result": {"protocolVersion": version, **result}}
    if method == "ping":
        return {**reply, "result": {}}
    if method == "tools/list":
        return {**reply, "result": {"tools": [TOOL]}}
    if method == "tools/call" and params.get("name") == TOOL["name"]:
        given = params.get("arguments") or {}
        failed = False
        try:
            start = max(0, int(given.get("start") or 0))
            text = read_page(str(given["url"]), start, bool(given.get("links")))
        except PageError as error:
            text, failed = f"Could not read the page: {error}.", True
        except Exception as error:  # a strange page must not stop the research
            text, failed = f"Could not read the page ({type(error).__name__}).", True
        content = [{"type": "text", "text": text}]
        return {**reply, "result": {"content": content, "isError": failed}}
    return {**reply, "error": {"code": -32601, "message": "unknown method"}}


def main() -> None:
    for line in sys.stdin:
        if line.strip():
            reply = answer(json.loads(line))
            if reply is not None:
                print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
