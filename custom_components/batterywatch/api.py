"""Client for the BatteryWatch connector protocol v1 (docs/integrations/CONNECTORS.md)."""

from __future__ import annotations

from typing import Any

from aiohttp import ClientError, ClientResponse, ClientSession, ClientTimeout

from .const import CONNECTOR_VERSION, PLATFORM, SCHEMA_VERSION

_TIMEOUT = ClientTimeout(total=30)


class BatteryWatchError(Exception):
    """Request failed; `retry` says whether the same request may be sent again."""

    retry = True


class AuthError(BatteryWatchError):
    """401/403: the connector was revoked or the token is invalid — stop and pair again."""

    retry = False


class PairingCodeInvalid(BatteryWatchError):
    """Unknown, used or expired pairing code."""

    retry = False


class RateLimited(BatteryWatchError):
    """429: wait `retry_after` seconds."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"rate limited, retry after {retry_after:.0f} s")
        self.retry_after = retry_after


class Rejected(BatteryWatchError):
    """413 or another 4xx: sending the same request again would fail again."""

    retry = False


class BatteryWatchApi:
    """Outbound HTTPS only; the connector identity comes from the token."""

    def __init__(self, session: ClientSession, base_url: str, token: str | None = None) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._token = token

    async def async_pair(self, code: str, name: str) -> dict[str, Any]:
        """Redeem a pairing code → {connector_id, token, config}. The token is shown only once."""
        body = {"code": code, "platform": PLATFORM, "name": name, "connector_version": CONNECTOR_VERSION}
        return await self._request("POST", "/connector/v1/pair", body, auth=False)

    async def async_config(self) -> dict[str, Any]:
        return await self._request("GET", "/connector/v1/config")

    async def async_heartbeat(self, queue_length: int, dropped_events: int) -> dict[str, Any]:
        body = {
            "schema_version": SCHEMA_VERSION,
            "connector_version": CONNECTOR_VERSION,
            "queue_length": queue_length,
            "dropped_events": dropped_events,
        }
        return await self._request("POST", "/connector/v1/heartbeat", body)

    async def async_inventory(self, snapshot_id: str, chunk_index: int, final: bool, devices: list[dict[str, Any]]) -> dict[str, Any]:
        body = {
            "schema_version": SCHEMA_VERSION,
            "snapshot_id": snapshot_id,
            "chunk_index": chunk_index,
            "final": final,
            "devices": devices,
        }
        return await self._request("POST", "/connector/v1/inventory", body)

    async def async_telemetry(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        return await self._request("POST", "/connector/v1/telemetry", {"schema_version": SCHEMA_VERSION, "events": events})

    async def _request(self, method: str, path: str, body: dict[str, Any] | None = None, auth: bool = True) -> Any:
        headers = {"Accept": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            async with self._session.request(method, self._base_url + path, json=body, headers=headers, timeout=_TIMEOUT) as response:
                await _raise_for_status(response)
                if response.status == 204:
                    return {}
                return await response.json(content_type=None) or {}
        except BatteryWatchError:
            raise
        except (ClientError, TimeoutError, ValueError) as err:
            raise BatteryWatchError(f"cannot reach BatteryWatch: {err}") from err


async def _raise_for_status(response: ClientResponse) -> None:
    if response.status < 400:
        return
    try:
        problem = await response.json(content_type=None)
    except (ClientError, ValueError):
        problem = None
    code = problem.get("code") if isinstance(problem, dict) else None
    if response.status in (401, 403):
        raise AuthError(code or "unauthorized")
    if code == "pairing_code_invalid":
        raise PairingCodeInvalid(code)
    if response.status == 429:
        try:
            retry_after = float(response.headers.get("Retry-After", "60"))
        except ValueError:
            retry_after = 60.0
        raise RateLimited(retry_after)
    if response.status == 409 or response.status >= 500:
        # 409 concurrent_delivery and server errors: the same batch may be sent again (event ids dedupe it)
        raise BatteryWatchError(f"server answered {response.status} {code or ''}".strip())
    raise Rejected(f"server answered {response.status} {code or ''}".strip())
