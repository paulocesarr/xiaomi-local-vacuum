"""Sensors. A sensor exists only if the robot answered its property during setup."""

from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VacuumConfigEntry
from .entity import VacuumKeyEntity

DIAGNOSTIC = EntityCategory.DIAGNOSTIC

# 2026-12-06: the unit of a value follows the model (some count seconds, some days).
TIME_UNITS = {"s": UnitOfTime.SECONDS, "min": UnitOfTime.MINUTES, "h": UnitOfTime.HOURS, "d": UnitOfTime.DAYS}
CHARGING_OPTIONS = ("charging", "not_charging", "going_to_charge", "not_chargeable", "charged")


def _minutes(key: str, **kwargs) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key, device_class=SensorDeviceClass.DURATION, native_unit_of_measurement=UnitOfTime.MINUTES, **kwargs
    )


def _life(part: str) -> tuple[SensorEntityDescription, ...]:
    """Remaining life of a consumable, as a percentage and in hours."""
    return (
        SensorEntityDescription(key=f"{part}_life", native_unit_of_measurement=PERCENTAGE, entity_category=DIAGNOSTIC),
        SensorEntityDescription(
            key=f"{part}_hours",
            device_class=SensorDeviceClass.DURATION,
            native_unit_of_measurement=UnitOfTime.HOURS,
            entity_category=DIAGNOSTIC,
        ),
    )


# The specification gives no unit for the areas, so none is claimed until compared with the app.
SENSORS = (
    SensorEntityDescription(
        key="battery_level",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=DIAGNOSTIC,
    ),
    SensorEntityDescription(key="charging_state", device_class=SensorDeviceClass.ENUM, options=list(CHARGING_OPTIONS)),
    _minutes("dry_left_time"),
    _minutes("cleaning_time"),
    SensorEntityDescription(key="cleaned_area"),
    # Raw codes with no published meaning, kept off unless someone wants to look at them.
    SensorEntityDescription(key="task_status", entity_category=DIAGNOSTIC, entity_registry_enabled_default=False),
    SensorEntityDescription(key="wash_station", entity_category=DIAGNOSTIC, entity_registry_enabled_default=False),
    *_life("main_brush"),
    *_life("side_brush"),
    *_life("filter"),
    *_life("mop"),
    SensorEntityDescription(key="first_cleaning", device_class=SensorDeviceClass.TIMESTAMP, entity_category=DIAGNOSTIC),
    _minutes("total_cleaning_time", state_class=SensorStateClass.TOTAL_INCREASING, entity_category=DIAGNOSTIC),
    SensorEntityDescription(
        key="total_cleanings", state_class=SensorStateClass.TOTAL_INCREASING, entity_category=DIAGNOSTIC
    ),
    SensorEntityDescription(key="total_cleaned_area", entity_category=DIAGNOSTIC),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        VacuumSensor(coordinator, description)
        for description in SENSORS
        if coordinator.data.get(description.key) is not None
    )


class VacuumSensor(VacuumKeyEntity, SensorEntity):
    def __init__(self, coordinator, description: SensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        profile = coordinator.profile
        unit = profile.units.get(description.key)
        if unit in TIME_UNITS:
            self._attr_device_class = SensorDeviceClass.DURATION
            self._attr_native_unit_of_measurement = TIME_UNITS[unit]
        elif description.device_class == SensorDeviceClass.DURATION:
            # The model gives no time unit for this value, so none is claimed.
            self._attr_native_unit_of_measurement = None
            self._attr_device_class = None
        if description.key == "charging_state":
            # Only the states this model reports.
            self._attr_options = sorted(set(profile.charging.values()), key=CHARGING_OPTIONS.index)
        if description.key == "battery_level":
            # Keeps the id and the automatic name the first version gave this sensor.
            self._attr_unique_id = f"{coordinator.did}_battery"
            self._attr_translation_key = None

    @property
    def native_value(self):
        value = self._value
        if self._key == "charging_state":
            return self.coordinator.profile.charging.get(value)
        if self._key == "first_cleaning":
            return datetime.fromtimestamp(value, timezone.utc) if value else None
        return value
