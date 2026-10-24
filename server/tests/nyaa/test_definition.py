"""A NyaaIndexerDefinition leképezési és szűrési logikájának tesztjei."""

import asyncio
from datetime import datetime, timezone

import pytest

from app.common.schemas.internal import SeriesInfo
from app.common.series_context import series_context
from app.modules.indexer_definitions.exceptions import IndexerDefinitionException
from app.modules.indexer_definitions.integrations.nyaa import (
    NyaaIndexerDefinition,
    episode_matcher,
)
from app.modules.indexer_definitions.integrations.nyaa.metadata import (
    AirDates,
    AnimeMetadata,
)
from app.modules.indexer_definitions.integrations.nyaa.numbering import SeasonMap
from app.modules.indexer_definitions.integrations.nyaa.publishers import (
    publisher_attribute_id,
)
from app.modules.indexer_definitions.integrations.nyaa.rss import (
    NyaaTorrent,
    NyaaUnavailableException,
)
from app.modules.indexer_definitions.integrations.nyaa.settings import override_settings

IMDB_ID = "tt22248376"

FRIEREN_METADATA = AnimeMetadata(
    imdb_id=IMDB_ID,
    titles=("Sousou no Frieren", "Frieren: Beyond Journey's End"),
    season_map=SeasonMap(counts=((1, 28), (2, 10))),
    kind="series",
)


SLIME_METADATA = AnimeMetadata(
    imdb_id=IMDB_ID,
    titles=(
        "Tensei Shitara Slime Datta Ken",
        "That Time I Got Reincarnated as a Slime",
        "TenSura",
    ),
    season_map=SeasonMap(counts=((1, 24), (2, 24))),
    kind="series",
)


FAIRY_TAIL_METADATA = AnimeMetadata(
    imdb_id=IMDB_ID,
    titles=("Fairy Tail",),
    season_map=SeasonMap(counts=((1, 48), (2, 48))),
    kind="series",
    foreign_titles=("fairy tail 100 years quest",),
)


def _torrent(
    title: str,
    torrent_id: str = "1",
    seeders: int = 100,
    published_at: datetime | None = None,
) -> NyaaTorrent:
    return NyaaTorrent(
        torrent_id=torrent_id,
        title=title,
        download_url=f"https://nyaa.si/download/{torrent_id}.torrent",
        view_url=f"https://nyaa.si/view/{torrent_id}",
        info_hash=None,
        seeders=seeders,
        leechers=0,
        downloads=0,
        size_bytes=1024,
        category_id="1_2",
        category="Anime - English-translated",
        trusted=False,
        remake=False,
        published_at=published_at,
    )


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def _run(
    results: list[NyaaTorrent],
    metadata: AnimeMetadata = FRIEREN_METADATA,
    **settings,
):
    """Provider futtatása kizárólag stubolt hálózati rétegekkel."""
    override_settings(**settings)
    provider = NyaaIndexerDefinition()

    async def fake_search(query, category="1_2", page=None, mirror_index=None):
        return list(results)

    async def fake_resolve(imdb_id):
        return metadata

    provider._rss.search = fake_search  # type: ignore[method-assign]
    provider._metadata.resolve = fake_resolve

    try:
        return asyncio.run(provider.find_torrents_by_imdb_id(IMDB_ID))
    finally:
        asyncio.run(provider.close())


def test_results_are_mapped_to_indexer_torrents():
    torrents = _run(
        [
            _torrent(
                "[ToonsHub] Sousou no Frieren S02E05 1080p CR WEB-DL AAC2.0 H.264",
                torrent_id="111",
                seeders=500,
            )
        ]
    )

    assert len(torrents) == 1
    torrent = torrents[0]
    assert torrent.torrent_id == "111"
    assert torrent.imdb_id == IMDB_ID
    assert torrent.seeders == 500
    assert torrent.download_url == "https://nyaa.si/download/111.torrent"
    assert "1080p" in torrent.attribute_ids
    assert "web-dl" in torrent.attribute_ids


def test_publisher_filter_keeps_only_configured_groups():
    torrents = _run(
        [
            _torrent("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1"),
            _torrent("[EMBER] Sousou no Frieren S02E05 1080p WEB-DL", "2"),
            _torrent("[Yameii] Sousou no Frieren S02E05 1080p WEB-DL", "3"),
        ],
        publishers=("ToonsHub", "Yameii"),
        publisher_mode="only",
    )

    assert sorted(torrent.torrent_id for torrent in torrents) == ["1", "3"]


def test_prefer_mode_keeps_everything_but_orders_by_publisher():
    torrents = _run(
        [
            _torrent("[EMBER] Sousou no Frieren S02E05 1080p WEB-DL", "2", seeders=999),
            _torrent(
                "[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1", seeders=1
            ),
        ],
        publishers=("ToonsHub",),
        publisher_mode="prefer",
    )

    assert [torrent.torrent_id for torrent in torrents] == ["1", "2"]


def test_publisher_badge_is_attached_to_attributes():
    torrents = _run(
        [_torrent("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1")],
        publishers=("ToonsHub",),
    )

    assert publisher_attribute_id("ToonsHub") in torrents[0].attribute_ids


def test_publisher_badge_can_be_disabled():
    torrents = _run(
        [_torrent("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1")],
        publishers=("ToonsHub",),
        publisher_badges=False,
    )

    assert publisher_attribute_id("ToonsHub") not in torrents[0].attribute_ids


def test_low_seeder_results_are_dropped():
    torrents = _run(
        [
            _torrent(
                "[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1", seeders=0
            ),
            _torrent(
                "[ToonsHub] Sousou no Frieren S02E06 1080p WEB-DL", "2", seeders=5
            ),
        ],
        min_seeders=1,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["2"]


def test_unrelated_series_is_filtered_out():
    torrents = _run(
        [
            _torrent("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1"),
            _torrent("[ToonsHub] JUJUTSU KAISEN S03E12 1080p WEB-DL", "2"),
        ]
    )

    assert [torrent.torrent_id for torrent in torrents] == ["1"]


ABSOLUTE_RELEASES = [
    # A 33. rész valójában a 2. évad 5. része
    ("[SubsPlease] Sousou no Frieren - 33 (1080p) [ABC12345].mkv", "1"),
    ("[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC12346].mkv", "2"),
]


def test_absolute_releases_are_kept_when_the_episode_matcher_is_active():
    """
    Aktív epizód-illesztővel a core is helyesen oldja fel a folytatólagos
    sorszámozást, ezért nem kell eldobni ezeket a kiadásokat.
    """
    episode_matcher.register()
    torrents = _run([_torrent(title, id_) for title, id_ in ABSOLUTE_RELEASES])

    assert sorted(torrent.torrent_id for torrent in torrents) == ["1", "2"]


def test_absolute_releases_are_dropped_without_the_episode_matcher():
    """
    Az illesztő nélkül (nincs alkalmazva a core patch) a 33. részt a core az
    1. évad 33. részének olvasná - ezt inkább nem adjuk vissza.
    """
    episode_matcher.unregister()
    try:
        torrents = _run([_torrent(title, id_) for title, id_ in ABSOLUTE_RELEASES])
    finally:
        episode_matcher.register()

    assert [torrent.torrent_id for torrent in torrents] == ["2"]


def test_strict_mapping_can_be_disabled():
    episode_matcher.unregister()
    try:
        torrents = _run(
            [
                _torrent(
                    "[SubsPlease] Sousou no Frieren - 33 (1080p) [ABC12345].mkv", "1"
                )
            ],
            strict_episode_mapping=False,
        )
    finally:
        episode_matcher.register()

    assert [torrent.torrent_id for torrent in torrents] == ["1"]


def test_movies_and_specials_are_dropped_for_series():
    torrents = _run(
        [
            _torrent("[Group] Sousou no Frieren - Movie 01 (BD 1080p)", "1"),
            _torrent("[Group] Sousou no Frieren - Special [720p].mkv", "2"),
            _torrent("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "3"),
        ]
    )

    assert [torrent.torrent_id for torrent in torrents] == ["3"]


def test_duplicate_results_across_queries_are_deduplicated():
    duplicate = _torrent("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1")
    torrents = _run([duplicate, duplicate])

    assert len(torrents) == 1


def test_results_are_capped():
    results = [
        _torrent(
            f"[ToonsHub] Sousou no Frieren S02E{index:02d} 1080p WEB-DL",
            str(index),
            seeders=index,
        )
        for index in range(1, 11)
    ]

    torrents = _run(results, max_results=3)
    assert len(torrents) == 3


def test_missing_title_metadata_returns_no_results():
    """Ha nincs feloldható cím, nem hibázunk - üres listát adunk vissza."""
    torrents = _run(
        [_torrent("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL", "1")],
        metadata=AnimeMetadata(imdb_id=IMDB_ID, titles=(), kind="series"),
    )

    assert torrents == []


def test_missing_season_metadata_still_returns_first_season_releases():
    torrents = _run(
        [_torrent("[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC12345].mkv", "1")],
        metadata=AnimeMetadata(
            imdb_id=IMDB_ID,
            titles=("Sousou no Frieren",),
            season_map=SeasonMap(),
            kind="series",
        ),
    )

    assert [torrent.torrent_id for torrent in torrents] == ["1"]


def test_unavailable_tracker_surfaces_as_indexer_error():
    override_settings()
    provider = NyaaIndexerDefinition()

    async def failing_search(query, category="1_2", page=None, mirror_index=None):
        raise NyaaUnavailableException("egyik tükör sem érhető el")

    async def fake_resolve(imdb_id):
        return FRIEREN_METADATA

    provider._rss.search = failing_search  # type: ignore[method-assign]
    provider._metadata.resolve = fake_resolve

    try:
        with pytest.raises(IndexerDefinitionException):
            asyncio.run(provider.find_torrents_by_imdb_id(IMDB_ID))
    finally:
        asyncio.run(provider.close())


def test_provider_identity_and_capabilities():
    override_settings()
    provider = NyaaIndexerDefinition()
    try:
        assert provider.id == "nyaa"
        assert provider.name == "Nyaa"
        assert provider.details_path == "/view/{torrent_id}"
        assert provider.requires_full_download is False
        assert provider.supports_totp is False
        assert provider.disabled is False
        assert asyncio.run(provider.find_hit_and_run_ids()) == []
    finally:
        asyncio.run(provider.close())


def test_provider_is_discovered_by_core():
    from app.modules.indexer_definitions.integrations import (
        discover_indexer_definitions,
    )

    names = {definition.__name__ for definition in discover_indexer_definitions()}
    assert "NyaaIndexerDefinition" in names


# ──────────────────────────────────────────────
# Bemutató előtti feltöltések kiszűrése
# ──────────────────────────────────────────────

# A "Devil May Cry" a legtisztább eset: a 2007-es és a 2025-ös sorozat címe
# szóról szóra megegyezik, így a cím-hasonlóság nem választja szét őket. A
# 2025-ös sorozatra keresve a 2007-es kiadások hibátlanul illeszkednek - a
# feltöltés ideje az egyetlen jel, ami eldönti a kérdést.
DMC_2025 = AnimeMetadata(
    imdb_id="tt15716776",
    titles=("Devil May Cry",),
    season_map=SeasonMap(counts=((1, 8), (2, 8))),
    kind="series",
    year=2025,
    air_dates=AirDates(
        episodes={(1, 1): _utc("2025-04-03T11:00:00")},
        series_start=_utc("2025-04-03T00:00:00"),
    ),
)


def test_release_uploaded_before_the_premiere_is_dropped():
    torrents = _run(
        [
            _torrent(
                "[Erai-raws] Devil May Cry - 01~12 [1080p]",
                torrent_id="old",
                published_at=_utc("2017-09-13T00:00:00"),
            )
        ],
        metadata=DMC_2025,
    )

    assert torrents == []


def test_release_uploaded_after_the_premiere_is_kept():
    torrents = _run(
        [
            _torrent(
                "Devil May Cry S01E01 1080p WEB-DL",
                torrent_id="new",
                published_at=_utc("2025-04-04T00:00:00"),
            )
        ],
        metadata=DMC_2025,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["new"]


def test_release_without_a_date_is_kept():
    """Ismeretlen feltöltési időnél megengedőek vagyunk."""
    torrents = _run(
        [_torrent("Devil May Cry S01E01 1080p WEB-DL", torrent_id="x")],
        metadata=DMC_2025,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["x"]


def test_release_within_the_margin_is_kept():
    """Néhány nappal a bemutató előtti feltöltés még belefér (szivárgás, időzóna)."""
    torrents = _run(
        [
            _torrent(
                "Devil May Cry S01E01 1080p WEB-DL",
                torrent_id="early",
                published_at=_utc("2025-03-28T00:00:00"),
            )
        ],
        metadata=DMC_2025,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["early"]


def test_metadata_without_air_dates_keeps_everything():
    """Ha a Cinemeta nem ad dátumot, a szűrő nem szól bele."""
    torrents = _run(
        [
            _torrent(
                "[Erai-raws] Devil May Cry - 01~12 [1080p]",
                torrent_id="old",
                published_at=_utc("2017-09-13T00:00:00"),
            )
        ],
        metadata=AnimeMetadata(
            imdb_id="tt15716776",
            titles=("Devil May Cry",),
            season_map=SeasonMap(counts=((1, 8),)),
            kind="series",
        ),
    )

    assert [torrent.torrent_id for torrent in torrents] == ["old"]


def test_episode_air_date_is_preferred_over_the_series_start():
    """
    A kért epizód dátuma szorosabb korlát, mint a sorozat indulása.

    Egy 2. évados epizódra keresve a sorozat indulásakor feltöltött csomag még
    nem tartalmazhatja a részt.
    """
    metadata = AnimeMetadata(
        imdb_id="tt15716776",
        titles=("Devil May Cry",),
        season_map=SeasonMap(counts=((1, 8), (2, 8))),
        kind="series",
        air_dates=AirDates(
            episodes={
                (1, 1): _utc("2025-04-03T00:00:00"),
                (2, 1): _utc("2026-04-03T00:00:00"),
            },
            series_start=_utc("2025-04-03T00:00:00"),
        ),
    )

    with series_context(SeriesInfo(season=2, episode=1)):
        torrents = _run(
            [
                _torrent(
                    "Devil May Cry S02E01 1080p WEB-DL",
                    torrent_id="stale",
                    published_at=_utc("2025-04-10T00:00:00"),
                )
            ],
            metadata=metadata,
        )

    assert torrents == []


def test_spin_off_release_is_dropped():
    """
    A "Tensura Nikki" a Slime Diaries: saját IMDb azonosítóval bíró másik
    sorozat, aminek az epizódjai szintén 01-től számozódnak. Cím szerint
    hibátlanul illeszkedik, ezért a core az első részt a rossz sorozatból
    szolgálná ki.
    """
    torrents = _run(
        [
            _torrent(
                "[SubsPlease] Tensura Nikki - Tensei Shitara Slime Datta Ken - 01",
                torrent_id="spinoff",
            ),
            _torrent(
                "[SubsPlease] Tensei Shitara Slime Datta Ken - 01",
                torrent_id="main",
            ),
        ],
        metadata=SLIME_METADATA,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["main"]


def test_spin_off_in_the_alternative_title_is_dropped():
    """
    A cső utáni címváltozat is számít: itt a szülősorozat vezet, a spin-off
    viszont a második címet nyitja meg ("The Slime Diaries - That Time...").
    """
    torrents = _run(
        [
            _torrent(
                "[Yameii] Tensei Shitara Slime Datta Ken - Tensura Nikki - 01v2 "
                "| The Slime Diaries - That Time I Got Reincarnated as a Slime",
                torrent_id="spinoff",
            ),
            _torrent(
                "[Yameii] Tensei Shitara Slime Datta Ken - 01 "
                "| That Time I Got Reincarnated as a Slime",
                torrent_id="main",
            ),
        ],
        metadata=SLIME_METADATA,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["main"]


def test_release_of_a_sibling_series_is_dropped():
    """
    A "Fairy Tail - 100 Years Quest" saját IMDb azonosítóval bíró másik
    sorozat, a címe viszont a miénkkel kezdődik, ezért a sorrend-alapú szűrő
    nem fogja - ahogy egy ívcímet sem szabad kiszűrnie.
    """
    torrents = _run(
        [
            _torrent("[EMBER] Fairy Tail - 100 Years Quest - 01", torrent_id="sibling"),
            _torrent("[EMBER] Fairy Tail - 01", torrent_id="main"),
        ],
        metadata=FAIRY_TAIL_METADATA,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["main"]


def test_arc_titled_release_is_kept():
    """
    Ívcím nem idegen sorozat: a Kimetsu no Yaiba ívei ugyanazt az IMDb
    azonosítót viselik, ezért nincs is mihez hasonlítani.
    """
    metadata = AnimeMetadata(
        imdb_id=IMDB_ID,
        titles=("Kimetsu no Yaiba",),
        season_map=SeasonMap(counts=((1, 26),)),
        kind="series",
    )

    torrents = _run(
        [
            _torrent(
                "[SubsPlease] Kimetsu no Yaiba - Katanakaji no Sato-hen - 01",
                torrent_id="arc",
            )
        ],
        metadata=metadata,
    )

    assert [torrent.torrent_id for torrent in torrents] == ["arc"]
