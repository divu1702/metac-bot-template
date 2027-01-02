import io
import json

import pytest
import requests

import page_reader
from page_reader import CHUNK, PageError, answer, check_address, read_page

HTML = """<html><head><title>Rain</title><style>p {color: red}</style>
<script>var hidden = "<p>not text</p>";</script></head><body>
<nav><a href="/a">Home</a><a href="/b">Data</a></nav>
<p>Rain fell on <b>12</b> days &amp; stopped.</p>
<table><tr><th>Day</th><th>mm</th></tr><tr><td>1 Jan</td><td>4.2</td></tr></table>
</body></html>"""


class FakeSite:
    """Stands in for the internet: address -> (status, type, body, redirect)."""

    def __init__(self, monkeypatch):
        self.pages = {}
        self.asked = []
        monkeypatch.setenv("HTTPS_PROXY", "http://unused")  # so no name is looked up
        monkeypatch.setattr(requests, "get", self.respond)
        monkeypatch.setattr(
            requests.Session, "get", lambda session, url, **options: self.respond(url)
        )
        page_reader._robots.cache_clear()

    def add(self, url, body, kind="text/html", status=200, redirect=None):
        self.pages[url] = (status, kind, body, redirect)

    def respond(self, url, **options):
        self.asked.append(url)
        status, kind, body, redirect = self.pages.get(
            url, (404, "text/plain", "", None)
        )
        response = requests.Response()
        response.status_code = status
        response.url = url
        response.headers["Content-Type"] = kind
        if redirect:
            response.headers["Location"] = redirect
        response.raw = io.BytesIO(body if isinstance(body, bytes) else body.encode())
        return response


@pytest.fixture
def site(monkeypatch):
    return FakeSite(monkeypatch)


def test_page_text_is_complete_and_readable(site):
    site.add("https://a.example/p", HTML)
    text = read_page("https://a.example/p")
    assert "Rain fell on 12 days & stopped." in text
    assert "| 1 Jan | 4.2" in text
    assert "Home Data" in text
    assert "hidden" not in text and "color" not in text


def test_links_are_listed_in_full(site):
    site.add("https://a.example/p", HTML)
    links = read_page("https://a.example/p", links=True).splitlines()
    assert links == ["Home: https://a.example/a", "Data: https://a.example/b"]


def test_a_long_page_can_be_read_to_the_end(site):
    body = "".join(f"{number:06d} " for number in range(8000))
    site.add("https://a.example/long", body, kind="text/plain")
    seen, start = "", 0
    while start < len(body):
        seen += read_page("https://a.example/long", start).split("\n\n", 1)[1]
        start += CHUNK
    assert seen == body


@pytest.mark.parametrize(
    "url",
    [
        "https://metaculus.com/questions/1/",
        "https://www.metaculus.com/questions/1/",
        "https://WWW.Metaculus.COM/questions/1/",
        "https://web.archive.org/web/2026/https://www.metaculus.com/questions/1/",
        "https://a.example/copy?of=https%3A%2F%2Fwww%2Emetaculus%2Ecom%2F",
        "https://polymarket.com/event/x",
        "https://gamma-api.polymarket.com/markets",
        "https://api.elections.kalshi.com/trade-api/v2/markets",
        "http://localhost/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://10.0.0.5/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.internal/",
        "https://a.example:8443/",
        "https://user:pass@a.example/",
        "file:///etc/passwd",
        "ftp://a.example/",
        "nonsense",
    ],
)
def test_addresses_that_are_off_limits(site, url):
    with pytest.raises(PageError):
        check_address(url)
    with pytest.raises(PageError):
        read_page(url)
    assert site.asked == []


def test_a_name_that_points_at_a_private_address_is_refused(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    private = [(None, None, None, "", ("192.168.0.9", 443))]
    monkeypatch.setattr(page_reader.socket, "getaddrinfo", lambda *_: private)
    with pytest.raises(PageError):
        check_address("https://looks-fine.example/")


@pytest.mark.parametrize("target", ["https://www.metaculus.com/x", "http://10.0.0.1/"])
def test_a_redirect_cannot_reach_a_blocked_address(site, target):
    site.add("https://a.example/go", "", status=302, redirect=target)
    with pytest.raises(PageError):
        read_page("https://a.example/go")
    assert target not in site.asked


def test_an_ordinary_redirect_is_followed(site):
    site.add("https://a.example/old", "", status=301, redirect="/new")
    site.add("https://a.example/new", HTML)
    assert "Rain fell" in read_page("https://a.example/old")


def test_robots_rules_are_obeyed(site):
    rules = "User-agent: *\nDisallow: /private"
    site.add("https://a.example/robots.txt", rules, kind="text/plain")
    site.add("https://a.example/private/p", HTML)
    site.add("https://a.example/open", HTML)
    assert "Rain fell" in read_page("https://a.example/open")
    with pytest.raises(PageError, match="robots"):
        read_page("https://a.example/private/p")


@pytest.mark.parametrize("kind, status", [("image/png", 200), ("text/html", 403)])
def test_unreadable_pages_are_reported(site, kind, status):
    site.add("https://a.example/x", "x", kind=kind, status=status)
    with pytest.raises(PageError):
        read_page("https://a.example/x")


def test_broken_pdf_is_reported(site):
    site.add("https://a.example/x.pdf", b"%PDF-1.7 broken", kind="application/pdf")
    with pytest.raises(PageError):
        read_page("https://a.example/x.pdf")


def test_server_answers_like_a_tool_server(site):
    site.add("https://a.example/p", HTML)
    hello = answer(
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "v"}}
    )
    assert hello["result"]["protocolVersion"] == "v"
    assert answer({"method": "notifications/initialized"}) is None
    tools = answer({"id": 2, "method": "tools/list"})["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["read_page"]

    def use(**arguments):
        params = {"name": "read_page", "arguments": arguments}
        return answer({"id": 3, "method": "tools/call", "params": params})["result"]

    assert use(url="https://a.example/p")["isError"] is False
    for bad in ({"url": "https://a.example/none"}, {}, {"url": "x", "start": "y"}):
        assert use(**bad)["isError"] is True
    assert "error" in answer({"id": 4, "method": "something/else"})
    json.dumps(hello)
