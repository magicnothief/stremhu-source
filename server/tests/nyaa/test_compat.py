"""
A core `SeriesParser`-rel való egyezés ellenőrzésének tesztjei.

Ezek a tesztek azt bizonyítják, hogy a provider nem ad vissza olyan
találatot, amit a core más évadhoz/epizódhoz rendelne.
"""

from app.modules.indexer_definitions.integrations.nyaa.compat import (
    core_single_episode_target,
    is_resolvable_by_core,
)
from app.modules.indexer_definitions.integrations.nyaa.numbering import (
    SeasonMap,
    resolve_episode_mapping,
)
from app.modules.indexer_definitions.integrations.nyaa.parser import (
    parse_release_title,
)

FRIEREN = SeasonMap(counts=((1, 28), (2, 10)))


def _check(title: str, season_map: SeasonMap = FRIEREN) -> bool:
    parsed = parse_release_title(title)
    mapping = resolve_episode_mapping(parsed, season_map)
    return is_resolvable_by_core(title, mapping)


def test_standard_numbering_is_accepted():
    """SxxExx alakot a core ugyanúgy olvassa, mint mi."""
    title = "[ToonsHub] Sousou no Frieren S02E05 1080p CR WEB-DL AAC2.0 H.264"
    assert core_single_episode_target(title) == (2, 5)
    assert _check(title) is True


def test_first_season_absolute_numbering_is_accepted():
    """Az 1. évadban a folytatólagos sorszám megegyezik az évadon belülivel."""
    title = "[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC12345].mkv"
    assert core_single_episode_target(title) == (1, 12)
    assert _check(title) is True


def test_second_season_absolute_numbering_is_rejected():
    """
    A 33. rész valójában a 2. évad 5. része, a core viszont az 1. évad
    33. részének olvasná - ezt eldobjuk.
    """
    title = "[SubsPlease] Sousou no Frieren - 33 (1080p) [ABC12345].mkv"

    parsed = parse_release_title(title)
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.single_episode == (2, 5)
    assert core_single_episode_target(title) == (1, 33)
    assert is_resolvable_by_core(title, mapping) is False


def test_release_the_core_cannot_number_is_rejected():
    """Ha a core nem talál epizódszámot, a torrent sosem oldódna fel."""
    title = "[Erai-raws] Sousou no Frieren 2nd Season - 10 [1080p CR WEBRip HEVC AAC]"

    assert core_single_episode_target(title) is None
    assert _check(title) is False


def test_pack_with_misleading_single_episode_is_rejected():
    """A "(01-28)" tartományból a core egyetlen epizódot (01) olvas ki."""
    title = "[SubsPlease] Sousou no Frieren (01-28) (1080p) [Batch]"
    assert _check(title) is False


def test_season_pack_matching_our_season_is_accepted():
    title = "[Ironclad] Sousou no Frieren - S02 [WEB.1080p.AV1]"
    assert _check(title) is True


def test_first_season_pack_without_season_marker_is_accepted():
    parsed = parse_release_title("[Group] Sousou no Frieren [Batch][1080p]")
    mapping = resolve_episode_mapping(parsed, SeasonMap(counts=((1, 28),)))

    assert is_resolvable_by_core("[Group] Sousou no Frieren [Batch][1080p]", mapping)


def test_missing_metadata_keeps_first_season_releases():
    """Metaadat nélkül az 1. évados feltételezés egyezik a core-éval."""
    title = "[SubsPlease] Unknown Show - 07 (1080p).mkv"
    assert _check(title, SeasonMap()) is True


def test_unknown_numbering_is_not_rejected():
    """Bizonytalanság miatt nem dobunk el - csak bizonyított eltérés esetén."""
    title = "[Exiled-Destiny] Steins;Gate [Dual Audio]"
    parsed = parse_release_title(title)
    mapping = resolve_episode_mapping(parsed, SeasonMap())

    assert is_resolvable_by_core(title, mapping) is True
