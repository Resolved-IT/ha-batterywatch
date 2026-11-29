"""Only the BatteryWatch cloud or a local server may receive battery data."""

import pytest

from custom_components.batterywatch.const import PRODUCTION_URL
from custom_components.batterywatch.url import InvalidServerUrl, normalize_server_url


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, PRODUCTION_URL),
        ("", PRODUCTION_URL),
        (PRODUCTION_URL + "/", PRODUCTION_URL),
        ("http://localhost:5173", "http://localhost:5173"),
        ("http://192.168.178.50:8088", "http://192.168.178.50:8088"),
        ("http://10.0.0.5", "http://10.0.0.5"),
        ("https://nas.local:8443", "https://nas.local:8443"),
        ("http://[fd00::1]:8088", "http://[fd00::1]:8088"),
        ("  HTTP://Batterywatch.LAN:8088  ", "http://batterywatch.lan:8088"),
    ],
)
def test_allowed(value: str | None, expected: str) -> None:
    assert normalize_server_url(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "https://evil.example.com",
        "http://8.8.8.8",
        "ftp://192.168.1.2",
        "http://192.168.1.2/api",
        "http://user:pw@192.168.1.2",
        "http://192.168.1.2?x=1",
        "192.168.1.2",
        "https://batterywatch.resolved-it.de.evil.com",
    ],
)
def test_refused(value: str) -> None:
    with pytest.raises(InvalidServerUrl):
        normalize_server_url(value)
