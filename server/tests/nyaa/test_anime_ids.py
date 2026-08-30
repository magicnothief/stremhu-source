"""
Anime katalógus azonosítók (Kitsu / MAL / AniList / AniDB) feloldásának tesztjei.

A Stremio és a Nuvio anime katalógusai nem IMDb azonosítót küldenek, hanem
sajátot (`kitsu:50048:8`), és a tartalom típusa `anime`. Enélkül a StremHU
addon meg sem jelenik az anime találatoknál.
"""

import asyncio

import pytest

from app.common.external_ids import (
    EXTERNAL_ID_SOURCES,
    has_external_id_resolver,
    register_external_id_resolver,
    resolve_external_id,
    unregister_external_id_resolver,
)
from app.common.schemas.internal import ImdbInfo, SeriesInfo
from app.modules.indexer_definitions.integrations.nyaa.anime_ids import (
    AnimeIdResolver,
    build_anilist_index,
    build_fallback_index,
    build_index,
)
from app.modules.indexer_definitions.integrations.nyaa.numbering import SeasonMap
from app.modules.indexer_definitions.integrations.nyaa.settings import NyaaSettings
from app.modules.stremio.enums import ContentType, MediaType, StreamIdType
from app.modules.stremio.schemas import ExternalStreamId, ImdbStreamId
from app.modules.stremio.utils import parse_stream_id

# A Fribb/anime-lists adathalmaz valós bejegyzései
ENTRIES = [
    {
        "type": "TV",
        "kitsu_id": 50048,
        "mal_id": 62080,
        "anilist_id": 196219,
        "anidb_id": 18923,
        "simkl_id": 2838530,
        "imdb_id": ["tt41278636"],
        "season": {"tvdb": 1},
        "episode_offset": None,
    },
    {
        # Frieren 2. évad: saját Kitsu bejegyzés, de a 2. évadra képződik le
        "type": "TV",
        "kitsu_id": 49240,
        "mal_id": 59978,
        "anilist_id": 182255,
        "simkl_id": 2595284,
        "imdb_id": ["tt22248376"],
        "season": {"tvdb": 2, "tmdb": 1},
        "episode_offset": {"tmdb": 28},
    },
    {
        # One Piece: nincs évadjelölés, a sorszám folytatólagos
        "type": "TV",
        "kitsu_id": 12,
        "mal_id": 21,
        "simkl_id": 38636,
        "imdb_id": ["tt0388629"],
        "season": None,
        "episode_offset": None,
    },
    {
        # IMDb azonosító nélküli bejegyzés: nem kerül az indexbe
        "type": "OVA",
        "kitsu_id": 99999,
        "imdb_id": None,
    },
    {
        # Frissen indult 2. évad (mint a Hell Mode S2): csak MAL/AniList/Kitsu
        # azonosítója van, IMDb leképezése még nincs
        "type": "TV",
        "kitsu_id": 50760,
        "mal_id": 63817,
        "anilist_id": 209983,
        "imdb_id": None,
    },
    {
        # A fenti évad előzménye, ez már leképezhető
        "type": "TV",
        "kitsu_id": 50444,
        "mal_id": 60460,
        "anilist_id": 185262,
        "imdb_id": ["tt38646634"],
        "season": {"tvdb": 1, "tmdb": 1},
    },
]

ONE_PIECE_SEASONS = SeasonMap(
    counts=(*((season, 52) for season in range(1, 22)), (22, 62), (23, 60))
)


HELL_MODE_SEASONS = SeasonMap(counts=((1, 12), (2, 13)))


@pytest.fixture
def resolver() -> AnimeIdResolver:
    async def season_map_provider(imdb_id: str) -> SeasonMap:
        if imdb_id == "tt0388629":
            return ONE_PIECE_SEASONS
        if imdb_id == "tt38646634":
            return HELL_MODE_SEASONS
        return SeasonMap()

    instance = AnimeIdResolver(
        season_map_provider=season_map_provider,
        settings=NyaaSettings(),
    )
    instance._index = build_index(ENTRIES)
    instance._fallback_index = build_fallback_index(ENTRIES)
    instance._anilist_index = build_anilist_index(ENTRIES)
    return instance


# ──────────────────────────────────────────────
# Index építés
# ──────────────────────────────────────────────


def test_index_maps_every_source():
    index = build_index(ENTRIES)

    assert index[("kitsu", "50048")].imdb_id == "tt41278636"
    assert index[("mal", "62080")].imdb_id == "tt41278636"
    assert index[("anilist", "196219")].imdb_id == "tt41278636"
    assert index[("anidb", "18923")].imdb_id == "tt41278636"
    assert index[("simkl", "2838530")].imdb_id == "tt41278636"


def test_index_skips_entries_without_imdb_id():
    index = build_index(ENTRIES)
    assert ("kitsu", "99999") not in index


def test_index_keeps_season_and_offset():
    index = build_index(ENTRIES)

    # TVDB szerint a 2. évad, eltolás nélkül. A 28-as eltolás a TMDB
    # számozáshoz tartozik (1. évad), a kettő nem keverhető.
    frieren = index[("kitsu", "49240")]
    assert frieren.season == 2
    assert frieren.episode_offset == 0

    one_piece = index[("kitsu", "12")]
    assert one_piece.season is None
    assert one_piece.uses_absolute_numbering is True


def test_season_and_offset_come_from_the_same_source():
    """Csak TMDB számozás esetén az ahhoz tartozó eltolás érvényes."""
    index = build_index(
        [
            {
                "kitsu_id": 1,
                "imdb_id": ["tt1"],
                "season": {"tmdb": 1},
                "episode_offset": {"tmdb": 28},
            }
        ]
    )

    mapping = index[("kitsu", "1")]
    assert mapping.season == 1
    assert mapping.episode_offset == 28


def test_index_tolerates_garbage_entries():
    assert build_index([{}, {"imdb_id": []}, {"imdb_id": "nem-tt"}]) == {}


# ──────────────────────────────────────────────
# Feloldás
# ──────────────────────────────────────────────


def test_resolves_single_season_anime(resolver):
    resolved = asyncio.run(resolver.resolve("kitsu", "50048", 8))

    assert resolved == ImdbInfo(
        imdb_id="tt41278636",
        series_info=SeriesInfo(season=1, episode=8),
    )


def test_resolves_second_season_entry_to_its_own_season(resolver):
    """A Kitsu külön bejegyzést ad a 2. évadnak, 1-től induló sorszámmal."""
    resolved = asyncio.run(resolver.resolve("kitsu", "49240", 5))

    assert resolved is not None
    assert resolved.imdb_id == "tt22248376"
    assert resolved.series_info == SeriesInfo(season=2, episode=5)


def test_resolves_absolute_numbering_via_season_map(resolver):
    """One Piece: a Kitsu bejegyzés folytatólagos sorszámot használ."""
    resolved = asyncio.run(resolver.resolve("kitsu", "12", 1174))

    assert resolved is not None
    assert resolved.imdb_id == "tt0388629"
    assert resolved.series_info == SeriesInfo(season=23, episode=20)


def test_resolves_by_mal_anilist_and_simkl(resolver):
    """Az AniSync és társai nem csak Kitsu azonosítót küldenek."""
    for source, external_id in (
        ("mal", "62080"),
        ("anilist", "196219"),
        ("simkl", "2838530"),
    ):
        resolved = asyncio.run(resolver.resolve(source, external_id, 1))
        assert resolved is not None, source
        assert resolved.imdb_id == "tt41278636"


def test_resolve_without_episode_returns_plain_imdb_id(resolver):
    resolved = asyncio.run(resolver.resolve("kitsu", "50048"))

    assert resolved == ImdbInfo(imdb_id="tt41278636")


def test_unknown_id_resolves_to_none(resolver):
    assert asyncio.run(resolver.resolve("kitsu", "1234567", 1)) is None


def test_unknown_source_resolves_to_none(resolver):
    assert asyncio.run(resolver.resolve("tvdb", "12345", 1)) is None


def test_missing_mapping_data_does_not_raise():
    """Ha az adathalmaz nem tölthető le, a feloldás csendben None-t ad."""
    empty = AnimeIdResolver()
    empty._index = {}

    assert asyncio.run(empty.resolve("kitsu", "50048", 8)) is None


# ──────────────────────────────────────────────
# Stream azonosító és manifest
# ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "source", "external_id", "episode"),
    [
        ("kitsu:50048:8", "kitsu", "50048", 8),
        ("mal:62080:12", "mal", "62080", 12),
        ("anilist:196219:1", "anilist", "196219", 1),
        ("anidb:18923:3", "anidb", "18923", 3),
        ("simkl:2838530:8", "simkl", "2838530", 8),
        ("kitsu:50048", "kitsu", "50048", None),
    ],
)
def test_parses_external_stream_ids(value, source, external_id, episode):
    parsed = parse_stream_id(value)

    assert isinstance(parsed, ExternalStreamId)
    assert parsed.type is StreamIdType.EXTERNAL
    assert parsed.source == source
    assert parsed.external_id == external_id
    assert parsed.episode == episode


def test_parses_external_id_with_season_and_episode():
    parsed = parse_stream_id("kitsu:50048:2:5")

    assert isinstance(parsed, ExternalStreamId)
    assert parsed.season == 2
    assert parsed.episode == 5


def test_imdb_ids_are_still_parsed_as_before():
    parsed = parse_stream_id("tt41278636:1:8")

    assert isinstance(parsed, ImdbStreamId)
    assert parsed.imdb_id == "tt41278636"
    assert parsed.series_info == SeriesInfo(season=1, episode=8)


def test_anime_is_a_supported_content_type():
    assert ContentType.ANIME.value == "anime"
    assert MediaType.ANIME.value == "anime"


def test_external_sources_match_anime_catalog_prefixes():
    """Az Anime Kitsu (`kitsu`) és az AniSync (`kitsu`/`mal`/`anilist`/`simkl`)
    addonok `idPrefixes` értékeit is le kell fednünk, különben a StremHU meg
    sem jelenik forrásként az adott anime oldalán."""
    assert set(EXTERNAL_ID_SOURCES) == {
        "kitsu",
        "mal",
        "anilist",
        "anidb",
        "simkl",
    }
    assert {"kitsu", "mal", "anilist", "simkl"} <= set(EXTERNAL_ID_SOURCES)


def test_registry_dispatches_to_the_registered_resolver():
    async def fake(source, external_id, episode):
        return ImdbInfo(imdb_id="tt111") if source == "kitsu" else None

    register_external_id_resolver(fake)
    try:
        assert has_external_id_resolver() is True

        resolved = asyncio.run(resolve_external_id("kitsu", "1", 1))
        assert resolved is not None
        assert resolved.imdb_id == "tt111"

        assert asyncio.run(resolve_external_id("mal", "1", 1)) is None
    finally:
        unregister_external_id_resolver(fake)


def test_registry_survives_a_failing_resolver():
    async def broken(source, external_id, episode):
        raise RuntimeError("hiba")

    async def working(source, external_id, episode):
        return ImdbInfo(imdb_id="tt222")

    register_external_id_resolver(broken)
    register_external_id_resolver(working)
    try:
        resolved = asyncio.run(resolve_external_id("kitsu", "1", 1))
        assert resolved is not None
        assert resolved.imdb_id == "tt222"
    finally:
        unregister_external_id_resolver(broken)
        unregister_external_id_resolver(working)


# ──────────────────────────────────────────────
# Előzmény (prequel) lánc
# ──────────────────────────────────────────────


def _with_prequels(resolver, chain: dict[int, int | None]):
    """Az AniList hívás helyettesítése egy előre megadott előzmény-lánccal."""

    async def fake_fetch(anilist_id: int) -> int | None:
        return chain.get(anilist_id)

    resolver._fetch_prequel = fake_fetch
    return resolver


def test_fallback_index_holds_entries_without_imdb_id():
    """Az IMDb nélküli bejegyzések minden azonosítójukkal elérhetők maradnak."""
    fallback = build_fallback_index(ENTRIES)

    assert fallback[("kitsu", "50760")] == 209983
    assert fallback[("mal", "63817")] == 209983
    assert fallback[("anilist", "209983")] == 209983

    # A leképezhető bejegyzések nem kerülnek ide
    assert ("kitsu", "50048") not in fallback


@pytest.mark.parametrize(
    ("source", "external_id"),
    [("kitsu", "50760"), ("mal", "63817"), ("anilist", "209983")],
)
def test_resolves_a_new_season_through_its_prequel(resolver, source, external_id):
    """
    A frissen indult évadnak (Hell Mode S2) még nincs IMDb leképezése, de az
    előzménye az `tt38646634` 1. évada - így ez a 2. évad.
    """
    _with_prequels(resolver, {209983: 185262})

    resolved = asyncio.run(resolver.resolve(source, external_id, 5))

    assert resolved == ImdbInfo(
        imdb_id="tt38646634",
        series_info=SeriesInfo(season=2, episode=5),
    )


def test_prequel_chain_counts_every_step(resolver):
    """
    Két lépés visszafelé két évadot jelent. A lánc közbenső tagja lehet olyan
    bejegyzés is, aminek szintén nincs IMDb leképezése.
    """
    resolver._fallback_index[("mal", "99001")] = 999001
    # 999001 -> 999002 (nincs leképezve) -> anilist 182255 (Frieren 2. évad)
    _with_prequels(resolver, {999001: 999002, 999002: 182255})

    resolved = asyncio.run(resolver.resolve("mal", "99001", 3))

    assert resolved is not None
    assert resolved.imdb_id == "tt22248376"
    assert resolved.series_info == SeriesInfo(season=4, episode=3)


def test_prequel_is_ignored_for_absolute_numbering(resolver):
    """
    Folytatólagos sorszámozású sorozatnál (One Piece) az "évad + n" ugrás
    értelmetlen, ezért inkább nem tippelünk.
    """
    resolver._fallback_index[("mal", "99002")] = 999002
    _with_prequels(resolver, {999002: 21})
    resolver._index[("anilist", "21")] = resolver._index[("kitsu", "12")]

    assert asyncio.run(resolver.resolve("mal", "99002", 3)) is None


def test_prequel_is_rejected_when_the_season_does_not_exist(resolver):
    """Ha a Cinemeta nem ismeri a kiszámolt évadot, nem erőltetjük."""
    resolver._fallback_index[("mal", "99003")] = 999003
    # Négy lépés a Hell Mode 1. évadától -> 5. évad, ami nem létezik
    _with_prequels(
        resolver,
        {999003: 999004, 999004: 999005, 999005: 999006, 999006: 185262},
    )

    assert asyncio.run(resolver.resolve("mal", "99003", 1)) is None


def test_prequel_chain_is_skipped_without_anilist(resolver):
    resolver._settings = NyaaSettings(enable_anilist=False)
    _with_prequels(resolver, {209983: 185262})

    assert asyncio.run(resolver.resolve("kitsu", "50760", 5)) is None


def test_direct_mapping_still_wins_over_the_prequel_chain(resolver):
    """A meglévő leképezés elsőbbséget élvez, hálózati hívás nélkül."""

    async def explode(anilist_id: int):
        raise AssertionError("nem lett volna szabad az előzmény láncra lépni")

    resolver._fetch_prequel = explode

    resolved = asyncio.run(resolver.resolve("mal", "60460", 5))

    assert resolved is not None
    assert resolved.imdb_id == "tt38646634"
    assert resolved.series_info == SeriesInfo(season=1, episode=5)


# ──────────────────────────────────────────────
# AniList azonosító visszakeresése IMDb alapján
# ──────────────────────────────────────────────


def test_anilist_index_maps_imdb_id_and_season():
    index = build_anilist_index(ENTRIES)

    assert index == {
        "tt41278636": {1: 196219},
        "tt22248376": {2: 182255},
        "tt38646634": {1: 185262},
    }


def test_anilist_id_found_for_imdb_id(resolver):
    assert asyncio.run(resolver.anilist_id_for("tt41278636")) == 196219


def test_anilist_id_prefers_the_earliest_season(resolver):
    """
    A Nyaa kiadások a sorozat alapcímét viselik, nem az évadét, ezért a
    legkorábbi évad bejegyzését választjuk - függetlenül a kért évadtól.
    """
    entries = [
        {"anilist_id": 111, "imdb_id": ["tt9"], "season": {"tvdb": 1}},
        {"anilist_id": 222, "imdb_id": ["tt9"], "season": {"tvdb": 2}},
    ]
    instance = AnimeIdResolver(settings=NyaaSettings())
    instance._index = build_index(entries)
    instance._anilist_index = build_anilist_index(entries)

    assert asyncio.run(instance.anilist_id_for("tt9")) == 111


def test_anilist_id_is_none_for_unknown_imdb_id(resolver):
    assert asyncio.run(resolver.anilist_id_for("tt0000000")) is None


def test_anilist_id_is_none_without_anilist_entry(resolver):
    """A One Piece bejegyzésnek nincs AniList azonosítója."""
    assert asyncio.run(resolver.anilist_id_for("tt0388629")) is None
