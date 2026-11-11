"""Event-driven occupancy inferred from motion inside a closed room."""

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import (
    CONF_BOX_INV_SENSORS,
    CONF_BOX_SENSORS,
    CONF_NAME,
    CONF_SENSOR_CHANGE_DELAY,
    CONF_TIMEOUT,
    CONF_WASP_INV_SENSORS,
    CONF_WASP_SENSORS,
    DEFAULT_SENSOR_CHANGE_DELAY,
    DEFAULT_WASP_TIMEOUT,
    DOMAIN,
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up legacy YAML sensors without changing their unique IDs."""
    if discovery_info is None:
        return
    try:
        entities = [
            WaspBinarySensor(
                BinarySensorEntityDescription(
                    key="occupancy",
                    name=item[CONF_NAME],
                    device_class=BinarySensorDeviceClass.OCCUPANCY,
                ),
                f"{DOMAIN}_{item[CONF_NAME]}",
                item,
            )
            for item in discovery_info["entities"]
        ]
        # Awaited (unlike async_add_entities) so reload can wait for registration.
        await async_get_current_platform().async_add_entities(entities)
        await discovery_info["registrar"](entities)
    finally:
        ready = discovery_info.get("ready")
        if ready is not None and not ready.done():
            ready.set_result(None)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a UI sensor using its existing config-entry identity."""
    async_add_entities(
        [
            WaspBinarySensor(
                BinarySensorEntityDescription(
                    key="occupancy",
                    name=config_entry.data[CONF_NAME],
                    device_class=BinarySensorDeviceClass.OCCUPANCY,
                ),
                config_entry.entry_id,
                config_entry.options,
            )
        ]
    )


def _seconds(value: float | dict[str, float]) -> float:
    """Accept YAML seconds and UI duration selector dictionaries."""
    return (
        timedelta(**value).total_seconds() if isinstance(value, dict) else float(value)
    )


class WaspBinarySensor(BinarySensorEntity, RestoreEntity):
    """Latch occupancy until a door opens; own every pending timer."""

    _attr_should_poll = False

    def __init__(
        self,
        entity_description: BinarySensorEntityDescription,
        unique_id: str,
        config: Mapping[str, Any],
    ) -> None:
        self.entity_description = entity_description
        self._attr_unique_id = unique_id
        self._motion = {
            **dict.fromkeys(config.get(CONF_WASP_SENSORS) or [], "on"),
            **dict.fromkeys(config.get(CONF_WASP_INV_SENSORS) or [], "off"),
        }
        self._doors = {
            **dict.fromkeys(config.get(CONF_BOX_SENSORS) or [], "off"),
            **dict.fromkeys(config.get(CONF_BOX_INV_SENSORS) or [], "on"),
        }
        self._timeout = _seconds(config.get(CONF_TIMEOUT, DEFAULT_WASP_TIMEOUT))
        self._delay = _seconds(
            config.get(CONF_SENSOR_CHANGE_DELAY, DEFAULT_SENSOR_CHANGE_DELAY)
        )
        self._wasp_in_box = False
        self._box_closed = False
        self._wasp_seen = False
        self._close_cancel: Callable[[], None] | None = None
        self._motion_cancel: dict[str, Callable[[], None]] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if state := await self.async_get_last_state():
            self._wasp_in_box = state.attributes.get("wasp_in_box") is True
        self.async_on_remove(self._cancel_timers)
        # The helper's unsubscribe is safe after the started event has fired; a
        # raw async_listen_once unsubscribe logs an error on later removal.
        self.async_on_remove(async_at_started(self.hass, self._startup))

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to in-place entity_id changes (HA 2026.11+).

        Listeners and timers follow the source entities, never this entity's own
        entity_id, so nothing has to be resubscribed.
        """
        super().async_entity_id_changed(old_entity_id)

    @callback
    def _startup(self, _hass: HomeAssistant) -> None:
        self._evaluate()
        sources = list(self._motion.keys() | self._doors.keys())
        if sources:
            self.async_on_remove(
                async_track_state_change_event(self.hass, sources, self._source_changed)
            )
        self._schedule_close()
        self.async_write_ha_state()

    def _matches(self, entity_id: str, expected: str) -> bool:
        state = self.hass.states.get(entity_id)
        return state is not None and state.state == expected

    def _evaluate(self) -> None:
        self._wasp_seen = any(self._matches(k, v) for k, v in self._motion.items())
        # Unknown/missing doors must never count as proof the room is closed.
        self._box_closed = all(self._matches(k, v) for k, v in self._doors.items())
        if not self._box_closed:
            self._wasp_in_box = False

    @callback
    def _cancel_timers(self) -> None:
        if self._close_cancel:
            self._close_cancel()
            self._close_cancel = None
        for cancel in self._motion_cancel.values():
            cancel()
        self._motion_cancel.clear()

    @callback
    def _schedule_close(self) -> None:
        if self._close_cancel:
            self._close_cancel()
            self._close_cancel = None
        if self._box_closed and self._wasp_seen and not self._wasp_in_box:
            self._close_cancel = async_call_later(
                self.hass, self._timeout, self._confirm_close
            )

    @callback
    def _confirm_close(self, now: datetime) -> None:
        self._close_cancel = None
        self._evaluate()
        if self._box_closed and self._wasp_seen:
            self._wasp_in_box = True
        self.async_write_ha_state()

    @callback
    def _source_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old is not None and new is not None and old.state == new.state:
            return
        entity_id = event.data["entity_id"]
        self._evaluate()
        if entity_id in self._doors:
            # A motion event from before this door transition cannot latch later.
            self._cancel_timers()
            self._schedule_close()
        elif entity_id in self._motion:
            if cancel := self._motion_cancel.pop(entity_id, None):
                cancel()
            if not self._wasp_seen and self._close_cancel:
                self._close_cancel()
                self._close_cancel = None
            if self._box_closed and self._matches(entity_id, self._motion[entity_id]):

                @callback
                def confirm_motion(now: datetime) -> None:
                    self._motion_cancel.pop(entity_id, None)
                    self._evaluate()
                    if self._box_closed and self._matches(
                        entity_id, self._motion[entity_id]
                    ):
                        self._wasp_in_box = True
                    self.async_write_ha_state()

                self._motion_cancel[entity_id] = async_call_later(
                    self.hass, self._delay, confirm_motion
                )
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        return {
            "wasp_in_box": self._wasp_in_box,
            "box_closed": self._box_closed,
            "wasp_seen": self._wasp_seen,
        }

    @property
    def is_on(self) -> bool:
        return self._wasp_in_box
