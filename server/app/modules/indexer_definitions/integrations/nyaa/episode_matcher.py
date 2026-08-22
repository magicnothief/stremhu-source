"""
Epizód-illesztő a core `StreamFileResolver` számára.

A core a `register_episode_matcher()` horgon keresztül kérdezi meg, hogy egy
torrent-, mappa- vagy fájlnév lefedi-e a kért évadot/epizódot. Ez teszi
lehetővé, hogy a folytatólagos sorszámozású anime kiadások
("One Piece - 1174" = 23. évad 20. rész) a megfelelő epizód alatt jelenjenek meg.

Az illesztő csak azokra az IMDb azonosítókra válaszol, amelyekhez a provider
már feloldotta a sorozat évadszerkezetét - minden más esetben `None`-t ad
vissza, és a core beépített logikája dönt. Így a többi indexer működése
változatlan marad.
"""

from __future__ import annotations

import logging

from app.common.schemas.internal import SeriesInfo
from app.modules.indexer_definitions.integrations.nyaa.numbering import (
    SeasonMap,
    resolve_episode_mapping,
)
from app.modules.indexer_definitions.integrations.nyaa.parser import (
    NumberingKind,
    parse_release_title,
)

logger = logging.getLogger("NyaaEpisodeMatcher")

# Csak akkor mondunk határozott igent/nemet, ha a névből tényleg kiolvasható
# valamilyen sorszámozás.
_DECISIVE_KINDS = frozenset(
    {
        NumberingKind.STANDARD,
        NumberingKind.ABSOLUTE,
        NumberingKind.BATCH,
        NumberingKind.SEASON_PACK,
        NumberingKind.COMPLETE,
    }
)

_season_maps: dict[str, SeasonMap] = {}
_registered = False


def remember_season_map(imdb_id: str, season_map: SeasonMap | None) -> None:
    """Évadszerkezet eltárolása, hogy az illesztő szinkron módon elérje."""
    if imdb_id and season_map is not None and not season_map.is_empty:
        _season_maps[imdb_id] = season_map


def known_season_map(imdb_id: str) -> SeasonMap | None:
    return _season_maps.get(imdb_id)


def forget_season_maps() -> None:
    _season_maps.clear()


def match_episode(imdb_id: str, name: str, series: SeriesInfo) -> bool | None:
    """
    Lefedi-e a `name` a kért évadot/epizódot?

    True  - igen
    False - biztosan más epizód
    None  - nem tudjuk eldönteni, döntsön a core
    """
    season_map = _season_maps.get(imdb_id)
    if season_map is None:
        return None

    parsed = parse_release_title(name)
    if parsed.kind not in _DECISIVE_KINDS:
        return None

    mapping = resolve_episode_mapping(parsed, season_map)
    if not mapping.confident:
        return None

    return mapping.covers(series.season, series.episode)


def register() -> bool:
    """
    Bejegyzés a core horogra.

    Ha a core még nem tartalmazza a horgot (nincs alkalmazva a patch), csendben
    kimaradunk, és a provider a szigorú szűréssel dolgozik tovább.
    """
    global _registered

    if _registered:
        return True

    try:
        from app.modules.torrent_streams.utils.stream_file_resolver import (
            register_episode_matcher,
        )
    except ImportError:
        logger.info(
            "A core nem támogatja a külső epizód-illesztőt "
            "(0002-absolute-episode-matching.patch nincs alkalmazva)."
        )
        return False

    register_episode_matcher(match_episode)
    _registered = True
    logger.info("✅ Nyaa epizód-illesztő regisztrálva a core feloldóhoz.")
    return True


def unregister() -> None:
    global _registered

    if not _registered:
        return

    try:
        from app.modules.torrent_streams.utils.stream_file_resolver import (
            unregister_episode_matcher,
        )
    except ImportError:
        return

    unregister_episode_matcher(match_episode)
    _registered = False


def is_active() -> bool:
    """Aktív-e a horog (a core fel tudja oldani a folytatólagos sorszámozást)."""
    return _registered
