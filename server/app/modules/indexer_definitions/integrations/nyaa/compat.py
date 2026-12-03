"""
Kompatibilitás-ellenőrzés a core `StreamFileResolver` / `SeriesParser` felé.

Miért kell ez?

A provider csak `imdb_id`-t kap, az évad/epizód kiválasztást a core végzi a
letöltött torrent nevéből és fájljaiból (`StreamFileResolver`). A core parser
viszont nem ismeri az anime folytatólagos sorszámozását: a
"Sousou no Frieren 2nd Season - 10" nevet 1. évad 10. epizódnak olvassa,
így a 2. évad 10. részét az 1. évad alatt szolgálná ki.

Ezért minden találatnál összevetjük a saját (metaadattal alátámasztott)
feloldásunkat azzal, amit a core ki fog olvasni. Ha eltérnek, a találatot
eldobjuk - inkább ne legyen stream, mint rossz epizód.

A core `SeriesParser`-t közvetlenül importáljuk (csak olvasásra), így ha az
upstream változtat a logikán, az ellenőrzés automatikusan követi.
"""

from __future__ import annotations

import logging

from app.modules.indexer_definitions.integrations.nyaa.numbering import EpisodeMapping

logger = logging.getLogger("NyaaCompat")

try:
    from app.modules.torrent_streams.utils.series_parser import SeriesParser

    _SERIES_PARSER_AVAILABLE = True
except Exception:  # pragma: no cover - csak ha az upstream átszervezi a modult
    SeriesParser = None  # type: ignore[assignment]
    _SERIES_PARSER_AVAILABLE = False
    logger.warning(
        "A core SeriesParser nem importálható, "
        "a Nyaa epizód-kompatibilitási ellenőrzés kikapcsol."
    )


def core_interpretation(torrent_name: str) -> tuple[list[int], list[int]]:
    """Ahogy a core a torrent nevét értelmezni fogja: (évadok, epizódok)."""
    if not _SERIES_PARSER_AVAILABLE or SeriesParser is None:
        return [], []
    try:
        return SeriesParser(torrent_name).parse()
    except Exception:
        logger.debug("A core SeriesParser hibára futott: %s", torrent_name)
        return [], []


def core_single_episode_target(torrent_name: str) -> tuple[int, int] | None:
    """
    Az az (évad, epizód), amelyre a core egy egyfájlos torrentet ki fog szolgálni.

    A core az évadot 1-nek veszi, ha a névből nem derül ki egyértelműen.
    """
    seasons, episodes = core_interpretation(torrent_name)

    if len(episodes) != 1:
        return None

    season = seasons[0] if len(seasons) == 1 else 1
    return season, episodes[0]


def is_resolvable_by_core(
    torrent_name: str,
    mapping: EpisodeMapping,
) -> bool:
    """
    Igaz, ha a core ugyanarra az évadra/epizódra fogja feloldani a torrentet,
    mint amit mi kiszámoltunk.

    Ha az ellenőrzés nem végezhető el (nincs core parser, vagy nincs elég
    adatunk), megengedőek vagyunk - nem dobunk el találatot bizonytalanság
    miatt, csak bizonyított eltérés esetén.
    """
    if not _SERIES_PARSER_AVAILABLE:
        return True

    if mapping.is_pack:
        return _is_pack_safe(torrent_name, mapping)

    expected = mapping.single_episode
    if expected is None:
        # Nincs mire összevetni (film, special, ismeretlen sorszám).
        return True

    actual = core_single_episode_target(torrent_name)
    if actual is None:
        # A core nem talál epizódszámot: a torrent sosem fog feloldódni,
        # ezért felesleges letölteni.
        return False

    return actual == expected


def _is_pack_safe(torrent_name: str, mapping: EpisodeMapping) -> bool:
    """
    Csomagoknál a core a benne lévő fájlneveket járja be, amiket keresés
    közben még nem látunk. Ezért a torrent nevéből annyit ellenőrzünk,
    hogy a core ne fusson félre.
    """
    seasons, episodes = core_interpretation(torrent_name)

    # Ha a core egyetlen epizódot olvas ki a csomag nevéből (pl. a "(01-28)"
    # tartományból "01"-et), akkor a legnagyobb fájlt adná vissza arra az
    # epizódra - ez tipikusan rossz fájl.
    if len(episodes) == 1:
        return False

    if mapping.season is None:
        return True

    if seasons:
        return mapping.season in seasons

    # A core évadjelölés nélkül 1. évadot feltételez.
    return mapping.season == 1
