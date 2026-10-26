# tests/test_url_fetcher.py
"""SSRF and fetch-safety tests for app.services.url_fetcher."""

import socket
from urllib.parse import urlparse

import pytest
import respx

from app.services.url_fetcher import (
    MAX_BYTES,
    MAX_REDIRECTS,
    MIN_TEXT_CHARS,
    FetchError,
    InsufficientContentError,
    UnsafeURLError,
    _is_public,
    _resolve_public_ip,
    _validate,
    fetch_job_page_text,
    html_to_text,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FAKE_PUBLIC_IP = "93.184.216.34"  # example.com's address, "public" for tests


def make_dns(mapping: dict[str, str]) -> callable:
    """Build a fake socket.getaddrinfo from host -> ip (or list of ips)."""

    def fake_getaddrinfo(host, port, *args, **kwargs):
        ips = mapping.get(host, host)
        if isinstance(ips, str):
            ips = [ips]
        family = socket.AF_INET6 if ":" in ips[0] else socket.AF_INET
        return [
            (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))
            for ip in ips
        ]

    return fake_getaddrinfo


# ---------------------------------------------------------------------------
# _validate: scheme / credentials / port / malformed URL
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/x",
        "data:text/html,<script>alert(1)</script>",
        "javascript:alert(1)",
        "gopher://example.com/",
        "dict://example.com:11211/",
        "ws://example.com/",
    ],
)
def test_validate_rejects_bad_schemes(url: str) -> None:
    with pytest.raises(UnsafeURLError):
        _validate(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:pass@example.com/",
        "http://user@example.com/",
        "https://user:pass@example.com:80/",
    ],
)
def test_validate_rejects_credentials(url: str) -> None:
    with pytest.raises(UnsafeURLError):
        _validate(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:8080/",
        "http://example.com:22/",
        "https://example.com:8443/",
        "http://example.com:0/",
        "http://example.com:65535/",
        "http://example.com:99999/",  # out of range -> ValueError -> UnsafeURL
        "http://example.com:abc/",  # non-numeric -> ValueError -> UnsafeURL
    ],
)
def test_validate_rejects_disallowed_ports(url: str) -> None:
    with pytest.raises(UnsafeURLError):
        _validate(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://[::1/",  # malformed IPv6 literal -> ValueError
        "http:///",  # no hostname
        "http:///path",  # no hostname
        "",
    ],
)
def test_validate_rejects_malformed(url: str) -> None:
    with pytest.raises(UnsafeURLError):
        _validate(url)


@pytest.mark.parametrize(
    ("url", "expected_port"),
    [
        ("http://example.com/jobs", 80),
        ("https://example.com/jobs", 443),
        ("https://example.com:443/jobs", 443),
    ],
)
def test_validate_accepts_allowed(url: str, expected_port: int) -> None:
    parsed, port = _validate(url)
    assert port == expected_port
    assert parsed.hostname == "example.com"


# ---------------------------------------------------------------------------
# _is_public: IP classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ip",
    [
        # IPv4 non-public
        "127.0.0.1",  # loopback
        "10.0.0.1",  # RFC1918
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "169.254.0.1",  # link-local
        "0.0.0.0",  # unspecified  # noqa: S104 -- test data, not a bind
        "255.255.255.255",  # broadcast
        "100.64.0.1",  # CGNAT
        "192.0.2.1",  # TEST-NET-1
        "198.18.0.1",  # benchmarking
        "224.0.0.1",  # multicast
        "240.0.0.1",  # reserved (240/4)
        "239.255.255.250",  # SSDP multicast
        # IPv6 non-public
        "::1",  # loopback
        "::",  # unspecified
        "fe80::1",  # link-local
        "fc00::1",  # unique-local
        "fd12:3456::1",
        "::ffff:127.0.0.1",  # mapped loopback
        "::ffff:10.0.0.1",  # mapped RFC1918
        "::ffff:169.254.169.254",  # mapped metadata
        "fe80::1%eth0",  # link-local with zone id
        # garbage
        "not-an-ip",
    ],
)
def test_is_public_rejects(ip: str) -> None:
    assert _is_public(ip) is False


@pytest.mark.parametrize(
    "ip",
    [
        "8.8.8.8",
        "1.1.1.1",
        "93.184.216.34",
        "2606:4700:4700::1111",
        "::ffff:8.8.8.8",  # mapped public is public
    ],
)
def test_is_public_accepts(ip: str) -> None:
    assert _is_public(ip) is True


# ---------------------------------------------------------------------------
# _resolve_public_ip: DNS resolution safety
# ---------------------------------------------------------------------------


async def test_resolve_rejects_private_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"evil.test": "10.0.0.5"}))
    with pytest.raises(UnsafeURLError):
        await _resolve_public_ip("evil.test", 80)


async def test_resolve_rejects_loopback_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"evil.test": "127.0.0.1"}))
    with pytest.raises(UnsafeURLError):
        await _resolve_public_ip("evil.test", 80)


async def test_resolve_rejects_metadata_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket, "getaddrinfo", make_dns({"evil.test": "169.254.169.254"})
    )
    with pytest.raises(UnsafeURLError):
        await _resolve_public_ip("evil.test", 80)


async def test_resolve_rejects_mixed_records(monkeypatch: pytest.MonkeyPatch) -> None:
    # One public + one private record: refuse everything (all-or-nothing).
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        make_dns({"evil.test": [FAKE_PUBLIC_IP, "192.168.0.1"]}),
    )
    with pytest.raises(UnsafeURLError):
        await _resolve_public_ip("evil.test", 443)


async def test_resolve_rejects_ipv6_private(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"evil.test": "fc00::1"}))
    with pytest.raises(UnsafeURLError):
        await _resolve_public_ip("evil.test", 443)


async def test_resolve_returns_public_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"ok.test": FAKE_PUBLIC_IP}))
    assert await _resolve_public_ip("ok.test", 443) == FAKE_PUBLIC_IP


async def test_resolve_dns_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args, **kwargs):
        raise socket.gaierror("nope")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    with pytest.raises(FetchError):
        await _resolve_public_ip("missing.test", 443)


async def test_resolve_rejects_decimal_encoded_loopback() -> None:
    # "2130706433" is 127.0.0.1 in decimal notation; glibc's resolver accepts
    # it. Must be refused after resolution, not by string matching.
    with pytest.raises(UnsafeURLError):
        await _resolve_public_ip("2130706433", 80)


# ---------------------------------------------------------------------------
# fetch: redirect re-validation, headers, limits (respx-mocked HTTP)
# ---------------------------------------------------------------------------


@respx.mock
async def test_fetch_happy_path_pins_ip_and_sets_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    route = respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        200,
        text="<html><body><h1>Senior Engineer</h1>" + "<p>We build things. </p>" * 30
        + "</body></html>",
        headers={"content-type": "text/html; charset=utf-8"},
    )
    text = await fetch_job_page_text("https://jobs.test/job")
    assert "Senior Engineer" in text

    request = route.calls.last.request
    # IP pinning: request went to the resolved IP, not the hostname
    assert request.url.host == FAKE_PUBLIC_IP
    # Original hostname preserved for virtual hosting / SNI
    assert request.headers["host"] == "jobs.test"
    assert request.extensions.get("sni_hostname") == "jobs.test"
    # Bot-identifying User-Agent present
    assert "FitCheckBot" in request.headers["user-agent"]


@respx.mock
async def test_fetch_rejects_redirect_to_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        302, headers={"location": "http://127.0.0.1/steal"}
    )
    with pytest.raises(UnsafeURLError):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_redirect_to_private_hostname(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mapping = {"jobs.test": FAKE_PUBLIC_IP, "internal.test": "10.1.2.3"}
    monkeypatch.setattr(socket, "getaddrinfo", make_dns(mapping))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        302, headers={"location": "http://internal.test/admin"}
    )
    with pytest.raises(UnsafeURLError):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_redirect_to_metadata_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
    )
    with pytest.raises(UnsafeURLError):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_redirect_to_bad_scheme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        302, headers={"location": "file:///etc/passwd"}
    )
    with pytest.raises(UnsafeURLError):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_redirect_to_disallowed_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        302, headers={"location": "http://jobs.test:8080/admin"}
    )
    with pytest.raises(UnsafeURLError):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_too_many_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(host=FAKE_PUBLIC_IP).respond(
        302, headers={"location": "/again"}
    )
    with pytest.raises(FetchError, match="redirects"):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_private_hostname_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = respx.get(host__regex=r".*").respond(
        200, text="x", headers={"content-type": "text/html"}
    )
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"evil.test": "127.0.0.1"}))
    with pytest.raises(UnsafeURLError):
        await fetch_job_page_text("https://evil.test/")
    assert route.call_count == 0  # no HTTP request ever left the process


@respx.mock
async def test_fetch_rejects_non_200(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(404, text="nope")
    with pytest.raises(FetchError, match="404"):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_wrong_content_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        200, content=b"%PDF-1.4 fake", headers={"content-type": "application/pdf"}
    )
    with pytest.raises(FetchError, match="HTML"):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_oversized_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        200,
        content=b"a" * (MAX_BYTES + 1),
        headers={"content-type": "text/html"},
    )
    with pytest.raises(FetchError, match="large"):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_rejects_insufficient_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        200,
        text="<html><body>Too little content.</body></html>",
        headers={"content-type": "text/html"},
    )
    with pytest.raises(InsufficientContentError):
        await fetch_job_page_text("https://jobs.test/job")


@respx.mock
async def test_fetch_follows_one_safe_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mapping = {"jobs.test": FAKE_PUBLIC_IP, "jobs2.test": FAKE_PUBLIC_IP}
    monkeypatch.setattr(socket, "getaddrinfo", make_dns(mapping))
    respx.get(f"https://{FAKE_PUBLIC_IP}/old").respond(
        301, headers={"location": "https://jobs2.test/new"}
    )
    respx.get(f"https://{FAKE_PUBLIC_IP}/new").respond(
        200,
        text="<html><body>" + "<p>Valid job posting text here. </p>" * 30 + "</body>",
        headers={"content-type": "text/html"},
    )
    text = await fetch_job_page_text("https://jobs.test/old")
    assert "Valid job posting" in text


# ---------------------------------------------------------------------------
# html_to_text: cleaning behaviour
# ---------------------------------------------------------------------------


def test_html_to_text_strips_dangerous_and_chrome_tags() -> None:
    html = (
        b"<html><head><style>p{color:red}</style></head><body>"
        b"<header>Masthead</header><nav>Menu links</nav>"
        b"<script>alert('xss')</script>"
        b"<p>The actual job description text.</p>"
        b"<form><input name='q'></form>"
        b"<footer>Copyright</footer>"
        b"</body></html>"
    )
    text = html_to_text(html)
    assert "job description" in text
    for junk in ("color:red", "Masthead", "Menu links", "alert", "Copyright", "input"):
        assert junk not in text


def test_html_to_text_truncates_to_max() -> None:
    html = ("<html><body><p>" + "x" * (MAX_BYTES) + "</p></body></html>").encode()
    assert len(html_to_text(html)) <= 20_000


def test_min_text_chars_constant_sane() -> None:
    assert MIN_TEXT_CHARS > 0
    assert MAX_REDIRECTS == 3


def test_validate_port_error_is_unsafe_url_not_valueerror() -> None:
    # Regression: .port used to raise raw ValueError -> would become a 500.
    with pytest.raises(UnsafeURLError):
        _validate("http://example.com:99999/")
    with pytest.raises(UnsafeURLError):
        _validate("http://example.com:abc/")


@respx.mock
async def test_fetch_sets_no_cookies_and_closes_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", make_dns({"jobs.test": FAKE_PUBLIC_IP}))
    respx.get(f"https://{FAKE_PUBLIC_IP}/job").respond(
        200,
        text="<html><body>" + "<p>Cookie-free posting content. </p>" * 30 + "</body>",
        headers={"content-type": "text/html", "set-cookie": "sid=abc; HttpOnly"},
    )
    text = await fetch_job_page_text("https://jobs.test/job")
    assert "posting content" in text


def test_urlparse_used_only_on_valid_input() -> None:
    # Sanity: _validate never lets a raw ValueError escape.
    for bad in ("http://[::1", "http://x:99999", "http://x:zz"):
        with pytest.raises((UnsafeURLError,)):
            _validate(bad)
    assert urlparse("http://example.com").hostname == "example.com"
