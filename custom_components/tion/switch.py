"""Switch platform for TION breezers."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import Device
from .const import DOMAIN, DP_HEATER_ON_OFF, MANUFACTURER, MODEL_BREEZER_O2
from .coordinator import TionCoordinator


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    """Add the heater switch for every breezer."""
    coordinator: TionCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities(
        TionHeaterSwitch(coordinator, vid)
        for vid, device in coordinator.data.devices.items()
        if device.is_breezer or device.model == MODEL_BREEZER_O2
    )


class TionHeaterSwitch(CoordinatorEntity[TionCoordinator], SwitchEntity):
    """Heater of a breezer. Works independently from fan speed."""

    _attr_has_entity_name = True
    _attr_translation_key = "heater"
    _attr_icon = "mdi:radiator"

    def __init__(self, coordinator: TionCoordinator, vid: str) -> None:
        super().__init__(coordinator)
        self._vid = vid
        self._attr_unique_id = f"{vid}_heater"

    @property
    def _device(self) -> Device:
        return self.coordinator.data.devices[self._vid]

    @property
    def device_info(self) -> DeviceInfo:
        device = self._device
        return DeviceInfo(
            identifiers={(DOMAIN, self._vid)},
            manufacturer=MANUFACTURER,
            name=device.name,
        )

    @property
    def available(self) -> bool:
        return self._device.connected

    @property
    def is_on(self) -> bool:
        return bool(self._device.value(DP_HEATER_ON_OFF, False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def _set(self, value: bool) -> None:
        location = self.coordinator.location_of(self._vid)
        if location is None:
            return
        device = self._device
        device.dp[DP_HEATER_ON_OFF] = value
        self.coordinator.set_pending(self._vid, DP_HEATER_ON_OFF, value)
        self.async_write_ha_state()
        await self.coordinator.api.set_dp(location, device, DP_HEATER_ON_OFF, value)
