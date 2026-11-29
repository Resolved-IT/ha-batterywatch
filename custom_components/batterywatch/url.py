"""Which BatteryWatch server the connector may talk to.

By default only the BatteryWatch cloud. For development and self-hosting on the same network, Home Assistant's
advanced mode allows a server on a local address (localhost, private or link-local IP, *.local, *.home.arpa).
Public internet addresses are refused, so nobody can redirect battery data with a pasted URL.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from .const import PRODUCTION_URL

_LOCAL_SUFFIXES = (".local", ".home.arpa", ".localhost", ".lan", ".internal")


class InvalidServerUrl(ValueError):
    """The URL is not the BatteryWatch cloud and not a local address."""


def normalize_server_url(value: str | None) -> str:
    """Return a clean base URL (scheme://host[:port]) or raise InvalidServerUrl."""
    if value is None or not value.strip():
        return PRODUCTION_URL
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise InvalidServerUrl("scheme")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise InvalidServerUrl("extra")
    host = parts.hostname.lower()
    base = f"{parts.scheme}://{parts.netloc.lower()}"
    if base == PRODUCTION_URL:
        return base
    if not is_local_host(host):
        raise InvalidServerUrl("not_local")
    return base


def is_local_host(host: str) -> bool:
    """Host on this machine or the local network (no DNS lookup: names are judged by their suffix)."""
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local
