"""
Külső (nem IMDb) tartalomazonosítók feloldása.

A Stremio / Nuvio anime katalógusai (pl. Anime Kitsu) nem IMDb azonosítót
használnak, hanem sajátot: `kitsu:50048:8`, `mal:62080:8`, `anilist:...`,
`anidb:...`, `simkl:...`. A StremHU keresési lánca viszont IMDb azonosítóra épül.

Ez a modul egy regisztrációs pontot ad: egy provider bejegyezhet feloldót,
ami a külső azonosítót IMDb azonosítóra és évad/epizód párra fordítja. Ha
nincs feloldó (vagy nem ismeri az azonosítót), a kérés egyszerűen üres
találattal tér vissza - a többi indexer működése változatlan.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from app.common.schemas.internal import ImdbInfo

logger = logging.getLogger(__name__)

# A támogatott külső azonosító-források (a Stremio addonok `idPrefixes` értékei)
EXTERNAL_ID_SOURCES: tuple[str, ...] = (
    "kitsu",
    "mal",
    "anilist",
    "anidb",
    "simkl",
)

# (forrás, azonosító, epizód) -> ImdbInfo | None
ExternalIdResolver = Callable[[str, str, "int | None"], Awaitable["ImdbInfo | None"]]

_resolvers: list[ExternalIdResolver] = []


def register_external_id_resolver(resolver: ExternalIdResolver) -> None:
    if resolver not in _resolvers:
        _resolvers.append(resolver)


def unregister_external_id_resolver(resolver: ExternalIdResolver) -> None:
    if resolver in _resolvers:
        _resolvers.remove(resolver)


def has_external_id_resolver() -> bool:
    return bool(_resolvers)


async def resolve_external_id(
    source: str,
    external_id: str,
    episode: int | None = None,
) -> ImdbInfo | None:
    """Az első sikeres feloldás eredménye, vagy None."""
    for resolver in _resolvers:
        try:
            resolved = await resolver(source, external_id, episode)
        except Exception:
            logger.exception(
                "Hiba a külső azonosító feloldásában: %s:%s", source, external_id
            )
            continue

        if resolved is not None:
            return resolved

    return None
