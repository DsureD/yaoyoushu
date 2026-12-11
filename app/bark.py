import os
from urllib.parse import urlsplit

import httpx


def default_url():
    return os.getenv("BARK_BASE_URL") or "https://api.day.app"


def clean_bark_url(raw):
    url = raw.strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.port == 0
                or parts.username is not None or any(c in url for c in "?#\\")
                or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url)):
            raise ValueError
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise ValueError("请输入有效的 Bark 服务地址，例如 https://api.day.app，可包含端口和路径。")
    return url.rstrip("/")


def origin(url):
    """Use the HTTP client's interpretation of scheme, IDN host, and effective port."""
    address = httpx.URL(clean_bark_url(url))
    if not address.host:
        raise ValueError("Bark 服务地址缺少主机名。")
    host = address.raw_host.decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    port = address.port or (443 if address.scheme == "https" else 80)
    return f"{address.scheme}://{host}:{port}"
