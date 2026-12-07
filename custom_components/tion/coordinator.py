"""Coordinator for the TION integration."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    Device,
    Location,
    Structure,
    TionApi,
    TionAuthError,
    TionError,
    _msg,
)
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, MAGICAIR_MODELS, MAGICAIR_POLL_DPS, POLL_DPS

_LOGGER = logging.getLogger(__name__)

_DP_STATE_REPORT = "iot.device.messaging.DPStateReport"
_DP_VALUE = "iot.device.messaging.DPValue"


class TionCoordinator(DataUpdateCoordinator[Structure]):
    """Poll locations and keep device datapoints up to date via NATS."""

    def __init__(self, hass: HomeAssistant, api: TionApi, scan_interval: int = DEFAULT_SCAN_INTERVAL) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api = api
        self.scan_interval = scan_interval
        self._nats_locations: dict[str, str] = {}
        self._nats_ready: set[str] = set()
        self._unsub_debounce = None
        # (vid, dp_id) -> (expected value, deadline). Incoming reports that still
        # carry the old value are ignored until the device confirms the change.
        self._pending: dict[tuple[str, int], tuple[Any, float]] = {}

    async def _async_update_data(self) -> Structure:
        try:
            structure = await self.api.get_structure()
        except TionAuthError as err:
            raise UpdateFailed(f"authorization failed: {err}") from err
        except TionError as err:
            raise UpdateFailed(str(err)) from err

        previous = self.data.devices if self.data else {}
        for vid, device in structure.devices.items():
            if vid in previous:
                device.dp = dict(previous[vid].dp)

        # Publish the new structure before asking the hardware for state, so
        # incoming reports update the objects that entities will read.
        self.data = structure
        try:
            await self._ensure_nats(structure)
            await self._query_state(structure)
        except Exception as err:  # noqa: BLE001 - live updates are best effort
            _LOGGER.debug("TION: live update failed: %s", err)
        return structure

    async def _ensure_nats(self, structure: Structure) -> None:
        for sid, location in structure.locations.items():
            if self._nats_locations.get(sid) != location.ws_token:
                self._nats_ready.discard(sid)
            if sid in self._nats_ready:
                continue
            try:
                connection = await self.api.nats(location)
                connection.add_callback(self._make_handler(sid))
                await connection.subscribe(f"hw.tx.{sid}.>")
            except Exception as err:  # noqa: BLE001 - polling still works
                _LOGGER.warning("TION: cannot connect to live updates for %s: %s", location.name, err)
                continue
            self._nats_ready.add(sid)
            self._nats_locations[sid] = location.ws_token

    def _make_handler(self, sid: str):
        report_class = _msg(_DP_STATE_REPORT)

        def handler(subject: str, payload: bytes) -> None:
            if not subject.startswith(f"hw.tx.{sid}.dps."):
                return
            vid = subject.rsplit(".", 1)[-1]
            try:
                report = report_class()
                report.ParseFromString(payload)
            except Exception:  # noqa: BLE001 - ignore malformed frames
                return
            device = self._find_device(vid)
            if device is None:
                return
            for dp in report.dps:
                value = _dp_value(dp)
                pending = self._pending.get((vid, dp.dp_id))
                if pending is not None:
                    expected, deadline = pending
                    if time.monotonic() < deadline:
                        if value != expected:
                            continue
                    self._pending.pop((vid, dp.dp_id), None)
                device.dp[dp.dp_id] = value
            self._schedule_update()

        return handler

    async def async_wait_dp(self, vid: str, dp_id: int, value: Any, timeout: float = 5) -> bool:
        """Wait until the device reports the expected value."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            device = self._find_device(vid)
            if device is not None and device.dp.get(dp_id) == value:
                return True
            await asyncio.sleep(0.2)
        return False

    async def async_wait_all(self, vid: str, values: dict[int, Any], timeout: float = 5) -> bool:
        """Wait until every datapoint matches the expected value."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            device = self._find_device(vid)
            if device is not None and all(device.dp.get(k) == v for k, v in values.items()):
                return True
            await asyncio.sleep(0.2)
        return False

    def set_pending(self, vid: str, dp_id: int, value: Any, ttl: float = 20) -> None:
        """Remember the value we just sent, to ignore stale reports for a while."""
        self._pending[(vid, dp_id)] = (value, time.monotonic() + ttl)

    def clear_pending(self, vid: str, dp_id: int) -> None:
        self._pending.pop((vid, dp_id), None)

    def _schedule_update(self) -> None:
        """Coalesce bursts of hardware reports into one state write."""
        if self._unsub_debounce is not None:
            return

        @callback
        def _publish(_now) -> None:
            self._unsub_debounce = None
            if self.data is not None:
                self.async_set_updated_data(self.data)

        self._unsub_debounce = async_call_later(self.hass, 1, _publish)

    def _find_device(self, vid: str) -> Device | None:
        if not self.data:
            return None
        for location in self.data.locations.values():
            if vid in location.devices:
                return location.devices[vid]
        return None

    async def _query_state(self, structure: Structure) -> None:
        for sid, location in structure.locations.items():
            try:
                connection = await self.api.nats(location)
            except Exception:  # noqa: BLE001
                continue
            for device in location.devices.values():
                query = _msg("iot.device.messaging.DPStateQuery")()
                query.dp_ids_to_query.extend(
                    MAGICAIR_POLL_DPS if device.model in MAGICAIR_MODELS else POLL_DPS
                )
                payload = query.SerializeToString()
                try:
                    await connection.publish(f"hw.rx.{sid}.dps.{device.vid}", payload)
                except Exception:  # noqa: BLE001
                    continue
        # Give the hardware a moment to answer before entities are written.
        await asyncio.sleep(1)

    def device(self, vid: str) -> Device | None:
        return self._find_device(vid)

    def location_of(self, vid: str) -> Location | None:
        if not self.data:
            return None
        for location in self.data.locations.values():
            if vid in location.devices:
                return location
        return None


def _dp_value(dp) -> Any:
    kind = dp.WhichOneof("value")
    if kind == "bool_value":
        return dp.bool_value
    if kind == "int_value":
        return dp.int_value
    if kind == "enum_value":
        return dp.enum_value
    if kind == "flags_value":
        return dp.flags_value
    if kind == "float_value":
        return dp.float_value
    if kind == "raw_value":
        return dp.raw_value
    if kind == "string_value":
        return dp.string_value
    return None
