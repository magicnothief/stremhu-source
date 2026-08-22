import pytest

from app.modules.indexer_definitions.integrations.nyaa import settings as nyaa_settings
from app.modules.indexer_definitions.integrations.nyaa.publishers import (
    register_publisher_attributes,
)


@pytest.fixture(autouse=True)
def reset_nyaa_settings():
    """Minden teszt tiszta beállításokkal induljon."""
    nyaa_settings._settings = nyaa_settings.NyaaSettings()
    yield
    nyaa_settings._settings = None


@pytest.fixture
def registered_publishers():
    """
    Kiadói attribútumok regisztrálása, majd a core seed listák visszaállítása,
    hogy a többi (snapshot alapú) teszt ne érzékelje a változást.
    """
    registered: list[tuple[str, ...]] = []

    def register(*publishers: str) -> tuple[str, ...]:
        ids = register_publisher_attributes(tuple(publishers))
        registered.append(ids)
        return ids

    yield register

    register_publisher_attributes(())
