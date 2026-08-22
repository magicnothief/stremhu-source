"""
A kérésszintű sorozat-kontextus tesztjei.

A providerek a kereséskor csak az `imdb_id`-t kapják meg. A kért évadot és
epizódot a `contextvars` alapú sorozat-kontextus szállítja, ami a
`BaseIndexerDefinition` szignatúrájának és a meglévő indexer integrációknak
az érintése nélkül működik.
"""

import asyncio

from app.common.schemas.internal import SeriesInfo
from app.common.series_context import get_series_context, series_context
from app.modules.indexer_definitions.integrations.nyaa.metadata import AnimeMetadata
from app.modules.indexer_definitions.integrations.nyaa.numbering import SeasonMap
from app.modules.indexer_definitions.integrations.nyaa.titles import (
    build_episode_queries,
)

from .test_definition import IMDB_ID, _run, _torrent

FRIEREN_SEASONS = SeasonMap(counts=((1, 28), (2, 10)))


# ──────────────────────────────────────────────
# A kontextus terjedése
# ──────────────────────────────────────────────


def test_context_defaults_to_none():
    assert get_series_context() is None


def test_context_is_restored_after_the_block():
    with series_context(SeriesInfo(season=2, episode=5)):
        assert get_series_context() == SeriesInfo(season=2, episode=5)

    assert get_series_context() is None


def test_context_propagates_into_tasks_and_gather():
    """
    A keresési lánc `asyncio.create_task`-ot és `asyncio.gather`-t használ -
    mindkettő másolja az aktuális kontextust.
    """

    async def leaf() -> SeriesInfo | None:
        return get_series_context()

    async def branch() -> list[SeriesInfo | None]:
        return list(await asyncio.gather(leaf(), leaf()))

    async def main() -> tuple[SeriesInfo | None, list[SeriesInfo | None]]:
        with series_context(SeriesInfo(season=23, episode=20)):
            task = asyncio.create_task(branch())
            return await leaf(), await task

    direct, nested = asyncio.run(main())

    assert direct == SeriesInfo(season=23, episode=20)
    assert nested == [SeriesInfo(season=23, episode=20)] * 2


def test_context_does_not_leak_between_sibling_tasks():
    async def main():
        async def with_context():
            with series_context(SeriesInfo(season=1, episode=1)):
                await asyncio.sleep(0)
                return get_series_context()

        async def without_context():
            await asyncio.sleep(0)
            return get_series_context()

        return await asyncio.gather(with_context(), without_context())

    inside, outside = asyncio.run(main())

    assert inside == SeriesInfo(season=1, episode=1)
    assert outside is None


# ──────────────────────────────────────────────
# Célzott keresőkifejezések
# ──────────────────────────────────────────────


def test_episode_queries_cover_both_numbering_styles():
    queries = build_episode_queries(
        ("Sousou no Frieren",), season=2, episode=5, absolute=33
    )

    assert "sousou no frieren 33" in queries
    assert "sousou no frieren s02e05" in queries
    # A csomagok nevében nincs epizódszám, ezért tág lekérdezés is kell
    assert "sousou no frieren" in queries


def test_episode_queries_pad_short_numbers():
    queries = build_episode_queries(
        ("Sousou no Frieren",), season=1, episode=5, absolute=5
    )

    assert "sousou no frieren 05" in queries


def test_episode_queries_without_absolute_number():
    queries = build_episode_queries(("Some Show",), season=2, episode=7, absolute=None)

    assert "some show s02e07" in queries
    assert "some show" in queries


def test_episode_queries_handle_missing_titles():
    assert build_episode_queries((), season=1, episode=1, absolute=1) == ()


# ──────────────────────────────────────────────
# A provider viselkedése kontextussal
# ──────────────────────────────────────────────

SERIES_METADATA = AnimeMetadata(
    imdb_id=IMDB_ID,
    titles=("Sousou no Frieren",),
    season_map=FRIEREN_SEASONS,
    kind="series",
)

EPISODE_MIX = [
    # A 33. rész = 2. évad 5. rész (a keresett)
    ("[SubsPlease] Sousou no Frieren - 33 (1080p) [AAAA1111].mkv", "kert-absolute"),
    ("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "kert-sxxexx"),
    # Más részek
    ("[SubsPlease] Sousou no Frieren - 34 (1080p) [BBBB2222].mkv", "masik-absolute"),
    ("[ToonsHub] Sousou no Frieren S02E06 1080p WEB-DL", "masik-sxxexx"),
    ("[SubsPlease] Sousou no Frieren - 12 (1080p) [CCCC3333].mkv", "elso-evad"),
    # Csomag, ami tartalmazza a keresett részt
    ("[SubsPlease] Sousou no Frieren S2 (01-10) [Batch]", "csomag"),
]


def _run_with_series(season: int, episode: int) -> list[str]:
    with series_context(SeriesInfo(season=season, episode=episode)):
        torrents = _run(
            [_torrent(title, id_) for title, id_ in EPISODE_MIX],
            metadata=SERIES_METADATA,
        )
    return sorted(torrent.torrent_id for torrent in torrents)


def test_only_the_requested_episode_is_returned():
    """A 2. évad 5. része: a folytatólagos, az SxxExx és a csomag is jó."""
    assert _run_with_series(2, 5) == ["csomag", "kert-absolute", "kert-sxxexx"]


def test_a_different_episode_returns_its_own_releases():
    assert _run_with_series(2, 6) == ["csomag", "masik-absolute", "masik-sxxexx"]


def test_first_season_episode_is_separated():
    assert _run_with_series(1, 12) == ["elso-evad"]


def test_episode_outside_the_pack_excludes_the_pack():
    assert _run_with_series(1, 5) == []


def test_without_context_every_relevant_release_is_returned():
    """Kontextus nélkül a korábbi viselkedés marad: a sorozat egésze."""
    torrents = _run(
        [_torrent(title, id_) for title, id_ in EPISODE_MIX],
        metadata=SERIES_METADATA,
    )

    assert len(torrents) == len(EPISODE_MIX)
