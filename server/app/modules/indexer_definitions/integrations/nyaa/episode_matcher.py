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
import re

from app.common.schemas.internal import SeriesInfo
from app.modules.indexer_definitions.integrations.nyaa.numbering import (
    SeasonMap,
    SeriesOffsets,
    resolve_episode_mapping,
)
from app.modules.indexer_definitions.integrations.nyaa.parser import (
    NumberingKind,
    ParsedRelease,
    parse_release_title,
)
from app.modules.indexer_definitions.integrations.nyaa.titles import (
    names_another_work,
    sole_release_year,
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

# Film és különkiadás nem a sorozat évadának epizódja.
_NOT_EPISODE_KINDS = frozenset({NumberingKind.MOVIE, NumberingKind.SPECIAL})

# A parser az "OVA - 01" alakot epizódnak veszi, mert a sorszám előbb dönt,
# mint a különkiadás-jelölés - ezért a jelölést itt külön is megnézzük.
# Csomagra nem alkalmazzuk: a "Season 1+2+OVA" a kért epizódot is tartalmazza.
# Az ONA kimarad, mert egész sorozatok készülnek ebben a formában.
_SPECIAL_MARKER_RE = re.compile(r"\b(?:OVA|OAD|Specials?)\b", re.IGNORECASE)

_season_maps: dict[str, SeasonMap] = {}
_series_offsets: dict[str, SeriesOffsets] = {}
_series_years: dict[str, dict[int, int]] = {}
_foreign_titles: dict[str, tuple[str, ...]] = {}
_registered = False


def remember_season_map(imdb_id: str, season_map: SeasonMap | None) -> None:
    """Évadszerkezet eltárolása, hogy az illesztő szinkron módon elérje."""
    if imdb_id and season_map is not None and not season_map.is_empty:
        _season_maps[imdb_id] = season_map


def known_season_map(imdb_id: str) -> SeasonMap | None:
    return _season_maps.get(imdb_id)


def remember_series_offsets(imdb_id: str, offsets: SeriesOffsets | None) -> None:
    """A franchise sorozat-határai, hogy az illesztő szinkron módon elérje."""
    if imdb_id and offsets is not None and offsets.is_usable:
        _series_offsets[imdb_id] = offsets


def known_series_offsets(imdb_id: str) -> SeriesOffsets | None:
    return _series_offsets.get(imdb_id)


def remember_series_years(imdb_id: str, years: dict[int, int] | None) -> None:
    """Sorozat-kezdő évek, hogy az évszámmal jelölt kiadások is feloldhatók legyenek."""
    if imdb_id and years:
        _series_years[imdb_id] = dict(years)


def series_ordinal_for_name(imdb_id: str, name: str) -> int | None:
    """A névben szereplő évszámból felismert sorozat sorszáma."""
    years = _series_years.get(imdb_id)
    if not years:
        return None

    year = sole_release_year(name)
    if year is None:
        return None

    return years.get(year)


def remember_foreign_titles(imdb_id: str, titles: tuple[str, ...] | None) -> None:
    """A franchise többi sorozatának címe, a csomagon belüli fájlokhoz."""
    if imdb_id and titles:
        _foreign_titles[imdb_id] = tuple(titles)


def forget_season_maps() -> None:
    _season_maps.clear()
    _foreign_titles.clear()
    _series_offsets.clear()
    _series_years.clear()


def _is_not_an_episode(parsed: ParsedRelease, name: str) -> bool:
    """Film vagy különkiadás, tehát nem a sorozat évadának epizódja."""
    if parsed.kind in _NOT_EPISODE_KINDS:
        return True

    return not parsed.is_pack and bool(_SPECIAL_MARKER_RE.search(name))


def match_episode(imdb_id: str, name: str, series: SeriesInfo) -> bool | None:
    """
    Lefedi-e a `name` a kért évadot/epizódot?

    True  - igen
    False - biztosan más epizód
    None  - nem tudjuk eldönteni, döntsön a core
    """
    # A vegyes csomag megmarad, mert a kért epizód is benne van, a benne lévő
    # idegen sorozat fájljai viszont nem a kért epizódot adják.
    foreign = _foreign_titles.get(imdb_id)
    if foreign and names_another_work(name, foreign):
        return False

    season_map = _season_maps.get(imdb_id)
    if season_map is None:
        return None

    parsed = parse_release_title(name)

    # Évadot kérnek: a film és a különkiadás biztosan nem az. A core beépített
    # logikája a csomagon belüli fájlnál ezt nem látja, ezért itt mondjuk ki.
    if series.season >= 1 and _is_not_an_episode(parsed, name):
        return False

    if parsed.kind not in _DECISIVE_KINDS:
        return None

    mapping = resolve_episode_mapping(
        parsed,
        season_map,
        _series_offsets.get(imdb_id),
        series_ordinal=series_ordinal_for_name(imdb_id, name),
    )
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
