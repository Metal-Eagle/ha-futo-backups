"""Sensors for each backup at FUTO."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfInformation, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import FutoConfigEntry
from .const import DOMAIN
from .coordinator import FutoCoordinator
from .entity import FutoEntity, async_add_for_each_backup

PARALLEL_UPDATES = 0

# FUTO says "incomplete" from the start of a backup until its end is reported.
_STATUSES = ["never", "incomplete", "complete", "warn", "failed", "cancelled"]


def _size(repository: dict[str, Any]) -> int | None:
    """The space used at FUTO, measured by FUTO. The size in "metrics" is only what a client reported."""
    meter = repository.get("meter") or {}
    return meter.get("sizeBytes") if meter.get("lastUpdated") else None


def _status(repository: dict[str, Any]) -> str | None:
    status = repository["metrics"].get("lastBackupStatus") or "never"
    return status if status in _STATUSES else None


def _last_backup(repository: dict[str, Any]) -> datetime | None:
    ended = repository["metrics"].get("lastBackup")
    return dt_util.parse_datetime(ended) if ended else None


@dataclass(frozen=True, kw_only=True)
class FutoSensorDescription(SensorEntityDescription):
    """A sensor and where its value comes from."""

    value: Callable[[dict[str, Any]], StateType | datetime]


SENSORS = (
    FutoSensorDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=_STATUSES,
        value=_status,
    ),
    FutoSensorDescription(
        key="last_backup",
        translation_key="last_backup",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=_last_backup,
    ),
    FutoSensorDescription(
        key="size",
        translation_key="size",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=1,
        value=_size,
    ),
    FutoSensorDescription(
        key="duration",
        translation_key="duration",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=1,
        value=lambda repository: repository["metrics"].get("lastBackupDuration"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: FutoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the total, and the sensors of each backup."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities([FutoTotalSensor(coordinator)])
    async_add_for_each_backup(
        coordinator,
        async_add_entities,
        lambda repository_id, _: [FutoSensor(coordinator, sensor, repository_id) for sensor in SENSORS],
    )


class FutoSensor(FutoEntity, SensorEntity):
    """One value of one backup."""

    entity_description: FutoSensorDescription

    @property
    def native_value(self) -> StateType | datetime:
        """Return the value."""
        return self.entity_description.value(self.repository)


class FutoTotalSensor(CoordinatorEntity[FutoCoordinator], SensorEntity):
    """The space that all backups use together."""

    _attr_has_entity_name = True
    _attr_translation_key = "total_size"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfInformation.BYTES
    _attr_suggested_unit_of_measurement = UnitOfInformation.GIGABYTES
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: FutoCoordinator) -> None:
        """Belongs to the account, not to one backup."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_total_size"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="FUTO Backups",
            manufacturer="FUTO",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://backups.futo.cloud",
        )

    @property
    def native_value(self) -> int:
        """Return the sum."""
        return sum(_size(repository) or 0 for repository in self.coordinator.data.values())
