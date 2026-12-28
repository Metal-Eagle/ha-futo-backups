"""What the sensors have in common."""

from collections.abc import Callable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import FutoCoordinator


class FutoEntity(CoordinatorEntity[FutoCoordinator]):
    """One number or state of one backup at FUTO."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: FutoCoordinator, description: EntityDescription, repository_id: str) -> None:
        """Make one device for each backup."""
        super().__init__(coordinator)
        self.entity_description = description
        self._repository_id = repository_id
        self._attr_unique_id = f"{repository_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, repository_id)},
            # Names at FUTO are short, such as "SERVER".
            name=f"FUTO {self.repository['name']}",
            manufacturer="FUTO",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://backups.futo.cloud",
        )

    @property
    def available(self) -> bool:
        """A backup can be deleted at FUTO."""
        return super().available and self._repository_id in self.coordinator.data

    @property
    def repository(self) -> dict[str, Any]:
        """What FUTO knows about this backup."""
        return self.coordinator.data[self._repository_id]


@callback
def async_add_for_each_backup(
    coordinator: FutoCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    make: Callable[[str, dict[str, Any]], list[Entity]],
) -> None:
    """Add entities now, and later for backups that are new at FUTO."""
    known: set[str] = set()

    @callback
    def add() -> None:
        found = coordinator.data or {}
        known.intersection_update(found)
        new = []
        for repository_id, repository in found.items():
            if repository_id not in known and (entities := make(repository_id, repository)):
                known.add(repository_id)
                new += entities
        if new:
            async_add_entities(new)

    add()
    coordinator.config_entry.async_on_unload(coordinator.async_add_listener(add))
