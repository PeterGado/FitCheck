# app/services/url_fetcher.py
import asyncio
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 3
MAX_TEXT_CHARS = 20_000
MIN_TEXT_CHARS = 300
ALLOWED_PORTS = {80, 443}
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
HEADERS = {"User-Agent": "FitCheckBot/0.1 (+contact-url-here)"}


class UnsafeURLError(Exception):
    """URL points somewhere we refuse to fetch."""


class FetchError(Exception):
    """Fetch failed for a non-security reason."""


class InsufficientContentError(FetchError):
    """Page returned too little text (likely JS-rendered or blocked)."""


def _is_public(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.split("%")[0])  # strip IPv6 zone id
    except ValueError:
        return False  # unparseable address: refuse
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # is_global excludes private/loopback/link-local/shared/reserved, but
    # Python's is_global returns True for multicast (e.g. 224.0.0.1), so
    # multicast must be rejected explicitly.
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def _resolve_public_ip(host: str, port: int) -> str:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise FetchError("Could not resolve the host.") from e
    ips = sorted({info[4][0] for info in infos})
    if not ips or not all(_is_public(ip) for ip in ips):
        raise UnsafeURLError("URL resolves to a non-public address.")
    return ips[0]


def _validate(url: str):
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError as e:
        # urlparse raises for invalid IPv6 literals; .port raises for
        # out-of-range or non-numeric ports (e.g. ":99999", ":abc").
        raise UnsafeURLError("Invalid URL.") from e
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError("Only http and https URLs are allowed.")
    if not parsed.hostname or parsed.username or parsed.password:
        raise UnsafeURLError("Invalid URL.")
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    if port not in ALLOWED_PORTS:
        raise UnsafeURLError("Port not allowed.")
    return parsed, port


async def _get_html_bytes(url: str) -> bytes:
    current = url
    async with httpx.AsyncClient(
        timeout=TIMEOUT, follow_redirects=False, headers=HEADERS
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            parsed, port = _validate(current)
            ip = await _resolve_public_ip(parsed.hostname, port)
            ip_host = f"[{ip}]" if ":" in ip else ip
            pinned = parsed._replace(netloc=f"{ip_host}:{port}").geturl()

            try:
                async with client.stream(
                    "GET",
                    pinned,
                    headers={"Host": parsed.netloc},
                    extensions={"sni_hostname": parsed.hostname},
                ) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get("location")
                        if not location:
                            raise FetchError("Redirect without a location.")
                        current = urljoin(current, location)
                        continue
                    if resp.status_code != 200:
                        raise FetchError(
                            f"Site returned status {resp.status_code}.")
                    ctype = resp.headers.get("content-type", "")
                    if "html" not in ctype and "text/plain" not in ctype:
                        raise FetchError("Page is not HTML or plain text.")

                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise FetchError("Page is too large.")
                    return bytes(body)
            except httpx.HTTPError as e:
                raise FetchError("Could not fetch the page.") from e

    raise FetchError("Too many redirects.")


def html_to_text(html: bytes) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:MAX_TEXT_CHARS]


async def fetch_job_page_text(url: str) -> str:
    text = html_to_text(await _get_html_bytes(url))
    if len(text) < MIN_TEXT_CHARS:
        raise InsufficientContentError(
            "Couldn't read enough text from that page. Paste the job description instead."
        )
    return text
