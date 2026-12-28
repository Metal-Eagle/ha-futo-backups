"""Tells when a backup at FUTO is late."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FutoConfigEntry
from .entity import FutoEntity, async_add_for_each_backup

PARALLEL_UPDATES = 0

OVERDUE = BinarySensorEntityDescription(
    key="overdue", translation_key="overdue", device_class=BinarySensorDeviceClass.PROBLEM
)


async def async_setup_entry(
    hass: HomeAssistant, entry: FutoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Only for backups with a schedule at FUTO. Home Assistant keeps its own schedule."""
    coordinator = entry.runtime_data.coordinator
    async_add_for_each_backup(
        coordinator,
        async_add_entities,
        lambda repository_id, repository: (
            [FutoOverdue(coordinator, OVERDUE, repository_id)] if repository.get("schedule") else []
        ),
    )


class FutoOverdue(FutoEntity, BinarySensorEntity):
    """On when no backup succeeded in time, by the schedule FUTO knows."""

    @property
    def is_on(self) -> bool | None:
        """Return whether the backup is late."""
        if (schedule := self.repository.get("schedule")) is None:
            return None
        return schedule["overdueSince"] is not None
