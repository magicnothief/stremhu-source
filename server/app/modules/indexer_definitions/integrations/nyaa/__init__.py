"""
Nyaa provider - regisztrációs belépési pont.

A core `discover_indexer_definitions()` végigmegy az `integrations` csomag
moduljain, és minden olyan osztályt regisztrál, amely a
`BaseIndexerDefinition` leszármazottja **és** az adott modulban van
definiálva (`obj.__module__ == module.__name__`).

Egy alcsomagnál ez a modul maga az `__init__.py`, ezért a konkrét,
regisztrálandó osztály itt jön létre - a tényleges megvalósítás a
`definition.py`-ban van. Így a provider egyetlen, önálló mappában él,
és egyetlen core fájlt sem kell módosítani.
"""

from app.modules.indexer_definitions.integrations.nyaa import episode_matcher
from app.modules.indexer_definitions.integrations.nyaa.definition import (
    NyaaIndexerDefinitionBase,
)
from app.modules.indexer_definitions.integrations.nyaa.publishers import (
    register_publisher_attributes,
)
from app.modules.indexer_definitions.integrations.nyaa.settings import get_settings

_settings = get_settings()

# A beállított kiadók felvétele a core attribútum-nyilvántartásába, hogy a
# kiadói badge megjelenjen a stream attribútumai között, és a meglévő
# preferencia-kezelővel szűrhető legyen.
if _settings.publisher_badges:
    register_publisher_attributes(_settings.publishers)

# Bejegyzés a core epizód-illesztő horgára, hogy a folytatólagos sorszámozású
# kiadások a helyes évad/epizód alatt oldódjanak fel. Ha a core-ban nincs meg a
# horog, ez csendben kimarad.
if _settings.episode_matcher:
    episode_matcher.register()


class NyaaIndexerDefinition(NyaaIndexerDefinitionBase):
    """A core felderítés által regisztrált Nyaa provider."""


__all__ = ["NyaaIndexerDefinition"]
