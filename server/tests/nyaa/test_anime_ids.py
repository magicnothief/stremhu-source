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
    UnmappedEntry,
    _first_matching_meta,
    _prequel_id,
    build_anilist_index,
    build_fallback_index,
    build_franchise_siblings,
    build_imdb_seasons,
    build_index,
    build_series_offsets,
    build_unmapped_index,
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
    # Ugyanaz a frissen indult sorozat (Saijo no Osewa) három, egymásra nem
    # hivatkozó bejegyzésre esve: nincs közös kulcs, amin összeköthetők
    {"type": "TV", "anilist_id": 201514, "anisearch_id": 20997},
    {"type": "TV", "kitsu_id": 50761, "mal_id": 62876, "livechart_id": 13377},
    {
        "type": "TV",
        "anidb_id": 19690,
        "imdb_id": ["tt41278600"],
        "themoviedb_id": {"tv": 312849},
        "tvdb_id": 470406,
        "season": {"tvdb": 1, "tmdb": 1},
    },
]

SPLIT_MEDIA = {
    "id": 201514,
    "format": "TV",
    "startDate": {"year": 2026},
    "title": {
        "romaji": "Saijo no Osewa: Takane no Hanadarake na Meimonkou de, Gakuin "
        "Ichi no Ojou-sama (Seikatsu Nouryoku Kaimu) wo Kagenagara Osewa suru "
        "Koto ni Narimashita",
        "english": "Rich Girl Caretaker: I'm Secretly the Caregiver of the Most "
        "Popular Girl in This Rich Kid School",
        "native": "才女のお世話",
    },
    "synonyms": [],
}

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
    instance._unmapped_index = build_unmapped_index(ENTRIES)
    instance._imdb_seasons = build_imdb_seasons(ENTRIES)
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


def _anilist_resolver(entries: list[dict]) -> AnimeIdResolver:
    instance = AnimeIdResolver(settings=NyaaSettings())
    instance._index = build_index(entries)
    instance._anilist_index = build_anilist_index(entries)
    return instance


TENSURA_TV = {
    "type": "TV",
    "anilist_id": 101280,
    "imdb_id": ["tt9054364"],
    "season": {"tvdb": 1, "tmdb": 1},
}
TENSURA_OVA = {
    "type": "OVA",
    "anilist_id": 106509,
    "imdb_id": ["tt9054364"],
    "season": {"tvdb": 0, "tmdb": 0},
    "episode_offset": {"tvdb": 1, "tmdb": 1},
}
TENSURA_S2 = {
    "type": "TV",
    "anilist_id": 108511,
    "imdb_id": ["tt9054364"],
    "season": {"tvdb": 2, "tmdb": 2},
}


@pytest.mark.parametrize(
    "entries",
    [
        [TENSURA_TV, TENSURA_OVA, TENSURA_S2],
        [TENSURA_OVA, TENSURA_TV, TENSURA_S2],
    ],
    ids=["tv-first", "ova-first"],
)
def test_anilist_id_skips_specials_filed_as_season_zero(entries):
    """
    A különkiadások (OVA, ONA) a 0. évadba kerülnek, és sosem a sorozat
    alapbejegyzései. A "Tensei Shitara Slime Datta Ken OVA" címeire keresve
    csak az OVA kiadásai jönnének vissza, a 2-4. évadra pedig semmi.
    """
    resolver = _anilist_resolver(entries)

    assert asyncio.run(resolver.anilist_id_for("tt9054364")) == 101280


def test_anilist_id_falls_back_to_a_special_when_nothing_else_is_mapped():
    """Önálló film vagy OVA saját IMDb azonosítóval: maga a különkiadás a tétel."""
    resolver = _anilist_resolver([TENSURA_OVA])

    assert asyncio.run(resolver.anilist_id_for("tt9054364")) == 106509


def test_anilist_id_keeps_the_absolute_numbering_entry():
    """Az évad nélküli bejegyzés továbbra is az egész sorozatot fedi."""
    entries = [{"type": "TV", "anilist_id": 21, "imdb_id": ["tt1"], "season": None}]
    resolver = _anilist_resolver(entries)

    assert asyncio.run(resolver.anilist_id_for("tt1")) == 21


def test_anilist_id_is_none_for_unknown_imdb_id(resolver):
    assert asyncio.run(resolver.anilist_id_for("tt0000000")) is None


def test_anilist_id_is_none_without_anilist_entry(resolver):
    """A One Piece bejegyzésnek nincs AniList azonosítója."""
    assert asyncio.run(resolver.anilist_id_for("tt0388629")) is None


# ──────────────────────────────────────────────
# Cím szerinti feloldás (szétesett bejegyzések)
# ──────────────────────────────────────────────


def _with_title_lookup(
    resolver,
    media: dict | None = SPLIT_MEDIA,
    imdb_id: str | None = "tt41278600",
):
    """A két hálózati hívás kiváltása; a köztes logika élesben fut."""
    calls = {"anilist": 0, "cinemeta": 0}

    async def fake_media(reference):
        calls["anilist"] += 1
        return media

    async def fake_search(titles, year, media_type):
        calls["cinemeta"] += 1
        return imdb_id

    resolver._fetch_anilist_media = fake_media
    resolver._search_cinemeta = fake_search
    return calls


def test_unmapped_index_holds_entries_without_an_anilist_id():
    """
    A cím szerinti feloldáshoz a MAL azonosító is elég, ezért az AniList
    azonosító nélküli bejegyzések is bekerülnek ide.
    """
    unmapped = build_unmapped_index(ENTRIES)

    assert unmapped[("kitsu", "50761")] == UnmappedEntry(mal_id=62876)
    assert unmapped[("mal", "62876")] == UnmappedEntry(mal_id=62876)
    assert unmapped[("anilist", "201514")] == UnmappedEntry(anilist_id=201514)

    # A leképezhető bejegyzések nem kerülnek ide
    assert ("kitsu", "50048") not in unmapped
    # Sem azok, amiknek se AniList, se MAL azonosítójuk nincs
    assert ("kitsu", "99999") not in unmapped


def test_imdb_seasons_keeps_the_base_entry():
    seasons = build_imdb_seasons(ENTRIES)

    assert seasons["tt41278600"] == (1, 0)
    assert seasons["tt41278636"] == (1, 0)
    # Folytatólagos sorszámozás: nincs évadjelölés
    assert seasons["tt0388629"] == (None, 0)
    # Az évad és az eltolás ugyanabból a forrásból jön: a TVDB szerint ez a
    # 2. évad 1. része, tehát nincs eltolás (a TMDB 28-as eltolása az 1. évadhoz
    # tartozik, keverve nem létező epizódot adna)
    assert seasons["tt22248376"] == (2, 0)


def test_imdb_seasons_prefers_the_earliest_season():
    seasons = build_imdb_seasons(
        [
            {"imdb_id": ["tt1"], "season": {"tvdb": 3}},
            {"imdb_id": ["tt1"], "season": {"tvdb": 1}},
            {"imdb_id": ["tt1"], "season": {"tvdb": 2}},
        ]
    )

    assert seasons["tt1"] == (1, 0)


def test_imdb_seasons_skips_specials_filed_as_season_zero():
    """A 0. évadba sorolt OVA nem folytatólagos sorszámozás, nem alapbejegyzés."""
    seasons = build_imdb_seasons([TENSURA_OVA, TENSURA_TV, TENSURA_S2])

    assert seasons["tt9054364"] == (1, 0)


def test_imdb_seasons_keeps_a_special_when_nothing_else_is_mapped():
    seasons = build_imdb_seasons([TENSURA_OVA])

    assert seasons["tt9054364"][0] is None


def test_imdb_seasons_prefers_absolute_numbering():
    """A folytatólagos sorszámozású alak minden évadjelölt bejegyzést megelőz."""
    seasons = build_imdb_seasons(
        [
            {"imdb_id": ["tt1"], "season": {"tvdb": 1}},
            {"imdb_id": ["tt1"], "season": None},
        ]
    )

    assert seasons["tt1"] == (None, 0)


@pytest.mark.parametrize(
    ("source", "external_id"),
    [("kitsu", "50761"), ("mal", "62876"), ("anilist", "201514")],
)
def test_resolves_through_the_title_when_the_dataset_is_split(
    resolver, source, external_id
):
    """
    Az adathalmaz ugyanazt a sorozatot három bejegyzésre bontja: külön az
    AniList, külön a Kitsu/MAL és külön az IMDb azonosítót. Nincs közös kulcs,
    és előzmény sincs (első évad), ezért a címen keresztül kötjük össze őket.
    """
    _with_title_lookup(resolver)

    resolved = asyncio.run(resolver.resolve(source, external_id, 2))

    assert resolved == ImdbInfo(
        imdb_id="tt41278600",
        series_info=SeriesInfo(season=1, episode=2),
    )


def test_title_lookup_records_the_anilist_id(resolver):
    """
    A megtalált AniList azonosítót a metaadat feloldó is használja, így a
    kereshető címeket pontos azonosítóval kéri le, nem cím szerinti kereséssel.
    """
    _with_title_lookup(resolver)

    assert asyncio.run(resolver.anilist_id_for("tt41278600")) is None

    asyncio.run(resolver.resolve("kitsu", "50761", 2))

    assert asyncio.run(resolver.anilist_id_for("tt41278600")) == 201514


def test_title_lookup_is_rejected_for_a_season_marked_title(resolver):
    """
    Évadjelölést viselő címnél a Cinemeta keresője a sorozat alapbejegyzését
    adná vissza, amiből nem derül ki a keresett évad - ezt az előzmény lánc
    kezeli, itt nem tippelünk.
    """
    media = {**SPLIT_MEDIA, "title": {"romaji": "Sousou no Frieren 2nd Season"}}
    _with_title_lookup(resolver, media=media)

    assert asyncio.run(resolver.resolve("kitsu", "50761", 2)) is None


def test_title_lookup_defers_to_the_prequel_chain(resolver):
    """
    A cím nem mindig árulja el az évadot ("Kimetsu no Yaiba: Katanakaji no
    Sato-hen"). Ha a bejegyzésnek van előzménye, nem első évadról van szó, és a
    cím szerinti keresés az alapbejegyzésre - vagyis rossz évadra - vinne.
    """
    media = {
        **SPLIT_MEDIA,
        "id": 209983,
        "relations": {
            "edges": [
                {
                    "relationType": "PREQUEL",
                    "node": {"id": 185262, "type": "ANIME", "format": "TV"},
                }
            ]
        },
    }
    calls = _with_title_lookup(resolver, media=media)
    _with_prequels(resolver, {209983: 185262})

    resolved = asyncio.run(resolver.resolve("kitsu", "50761", 5))

    assert resolved == ImdbInfo(
        imdb_id="tt38646634",
        series_info=SeriesInfo(season=2, episode=5),
    )
    # A cím szerinti keresés meg sem indul
    assert calls["cinemeta"] == 0


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        ({"id": 185262, "type": "ANIME", "format": "TV"}, 185262),
        ({"id": 185262, "type": "ANIME", "format": "ONA"}, 185262),
        # Egy film vagy OVA nem "előző évad"
        ({"id": 185262, "type": "ANIME", "format": "MOVIE"}, None),
        ({"id": 185262, "type": "MANGA", "format": "TV"}, None),
        ({"id": "nem szam", "type": "ANIME", "format": "TV"}, None),
    ],
)
def test_prequel_id_accepts_only_series_formats(node, expected):
    media = {"relations": {"edges": [{"relationType": "PREQUEL", "node": node}]}}

    assert _prequel_id(media) == expected


def test_prequel_id_ignores_other_relations():
    sequel = {
        "relations": {
            "edges": [
                {
                    "relationType": "SEQUEL",
                    "node": {"id": 1, "type": "ANIME", "format": "TV"},
                }
            ]
        }
    }

    assert _prequel_id(sequel) is None
    assert _prequel_id({}) is None
    assert _prequel_id({"relations": None}) is None


def test_title_lookup_is_cached(resolver):
    """Ugyanarra az azonosítóra nem kérdezünk rá kétszer."""
    calls = _with_title_lookup(resolver)

    asyncio.run(resolver.resolve("kitsu", "50761", 2))
    asyncio.run(resolver.resolve("kitsu", "50761", 3))

    assert calls == {"anilist": 1, "cinemeta": 1}


def test_title_lookup_remembers_a_failure(resolver):
    """A sikertelen keresést sem ismételjük meg."""
    calls = _with_title_lookup(resolver, imdb_id=None)

    assert asyncio.run(resolver.resolve("kitsu", "50761", 2)) is None
    assert asyncio.run(resolver.resolve("kitsu", "50761", 2)) is None
    assert calls["cinemeta"] == 1


def test_title_lookup_is_skipped_without_anilist(resolver):
    resolver._settings = NyaaSettings(enable_anilist=False)
    _with_title_lookup(resolver)

    assert asyncio.run(resolver.resolve("kitsu", "50761", 2)) is None


# ──────────────────────────────────────────────
# Cinemeta jelöltek szűrése
# ──────────────────────────────────────────────

TITLES = ("Saijo no Osewa: Takane no Hanadarake na Meimonkou de", "Rich Girl Caretaker")


def test_first_matching_meta_accepts_a_matching_title_and_year():
    metas = [
        {"id": "tt41278600", "name": "Rich Girl Caretaker", "releaseInfo": "2026-"}
    ]

    assert _first_matching_meta(metas, TITLES, 2026) == "tt41278600"


def test_first_matching_meta_skips_a_different_show():
    metas = [
        {"id": "tt111", "name": "I'm in Love with the Villainess", "year": "2026"},
        {"id": "tt41278600", "name": "Rich Girl Caretaker", "year": "2026"},
    ]

    assert _first_matching_meta(metas, TITLES, 2026) == "tt41278600"


def test_first_matching_meta_rejects_a_distant_year():
    metas = [{"id": "tt111", "name": "Rich Girl Caretaker", "year": "2019"}]

    assert _first_matching_meta(metas, TITLES, 2026) is None


def test_first_matching_meta_accepts_a_missing_year():
    """Hiányzó évjárat esetén nem zárunk ki jelöltet."""
    metas = [{"id": "tt41278600", "name": "Rich Girl Caretaker"}]

    assert _first_matching_meta(metas, TITLES, 2026) == "tt41278600"


def test_first_matching_meta_ignores_entries_without_an_imdb_id():
    metas = [
        "nem szótár",
        {"name": "Rich Girl Caretaker"},
        {"id": "kitsu:1", "name": "Rich Girl Caretaker"},
    ]

    assert _first_matching_meta(metas, TITLES, None) is None


# ──────────────────────────────────────────────
# Eltolás évadjelölés nélkül (Fairy Tail)
# ──────────────────────────────────────────────

FAIRY_TAIL_2009 = {
    "type": "TV",
    "anilist_id": 6702,
    "kitsu_id": 4676,
    "imdb_id": ["tt1528406"],
}
FAIRY_TAIL_2014 = {
    "type": "TV",
    "anilist_id": 20626,
    "kitsu_id": 8203,
    "imdb_id": ["tt1528406"],
    "episode_offset": {"tvdb": 175},
}
FAIRY_TAIL_SEASONS = SeasonMap(counts=((1, 48), (2, 48), (3, 54), (4, 25), (5, 51)))


def _fairy_tail_resolver(entries: list[dict]) -> AnimeIdResolver:
    async def season_map_provider(imdb_id: str) -> SeasonMap:
        return FAIRY_TAIL_SEASONS

    instance = AnimeIdResolver(
        season_map_provider=season_map_provider,
        settings=NyaaSettings(),
    )
    instance._index = build_index(entries)
    return instance


def test_offset_without_a_season_is_kept():
    """
    A Fairy Tail 2014-es sorozatánál nincs évad, csak eltolás (175). Enélkül a
    bejegyzés eltolás nélküli folytatólagos sorszámozásnak látszik, és az első
    része a 2009-es sorozat első részére oldódik fel.
    """
    mapping = build_index([FAIRY_TAIL_2014])[("kitsu", "8203")]

    assert mapping.season is None
    assert mapping.episode_offset == 175
    assert mapping.uses_absolute_numbering


def test_a_later_series_resolves_through_its_offset():
    """A néző szerinti 2. évad első része a 175. epizód után következik."""
    resolver = _fairy_tail_resolver([FAIRY_TAIL_2009, FAIRY_TAIL_2014])

    resolved = asyncio.run(resolver.resolve("kitsu", "8203", 1))

    assert resolved == ImdbInfo(
        imdb_id="tt1528406",
        series_info=SeriesInfo(season=5, episode=1),
    )


def test_the_first_series_still_starts_at_the_beginning():
    """Eltolás nélküli bejegyzés: az első rész marad az első rész."""
    resolver = _fairy_tail_resolver([FAIRY_TAIL_2009, FAIRY_TAIL_2014])

    resolved = asyncio.run(resolver.resolve("kitsu", "4676", 1))

    assert resolved == ImdbInfo(
        imdb_id="tt1528406",
        series_info=SeriesInfo(season=1, episode=1),
    )


def test_a_special_filed_as_season_zero_keeps_no_offset():
    """
    A 0. évadba sorolt különkiadás nem folytatólagos sorszámozás, ezért az
    eltolását itt szándékosan nem alkalmazzuk.
    """
    mapping = build_index([TENSURA_OVA])[("anilist", "106509")]

    assert mapping.episode_offset == 0


def test_imdb_seasons_prefers_the_smallest_offset():
    """
    Több folytatólagos bejegyzésnél a sorozat kezdete a 0 eltolású, nem a
    legkésőbb feldolgozott.
    """
    seasons = build_imdb_seasons([FAIRY_TAIL_2014, FAIRY_TAIL_2009])

    assert seasons["tt1528406"] == (None, 0)


FAIRY_TAIL_FINAL = {
    "type": "TV",
    "anilist_id": 99749,
    "kitsu_id": 13658,
    "imdb_id": ["tt1528406"],
    "episode_offset": {"tvdb": 277},
}
FAIRY_TAIL_OVA = {
    "type": "OVA",
    "anilist_id": 9982,
    "imdb_id": ["tt1528406"],
    "season": {"tvdb": 0, "tmdb": 0},
}


def test_series_offsets_collect_the_continuous_entries():
    """A három sorozat a 0., a 175. és a 277. rész után kezdődik."""
    offsets = build_series_offsets(
        [FAIRY_TAIL_2009, FAIRY_TAIL_2014, FAIRY_TAIL_FINAL, FAIRY_TAIL_OVA]
    )

    assert offsets == {"tt1528406": (0, 175, 277)}


def test_series_offsets_skip_a_single_series_show():
    """Egy sorozatnál nincs mit szétválasztani, ezért el sem tartjuk."""
    assert build_series_offsets([FAIRY_TAIL_2009]) == {}


def test_series_offsets_ignore_season_bound_entries():
    """Az évadhoz kötött bejegyzés nem sorozat-határ."""
    entries = [
        {"anilist_id": 1, "imdb_id": ["tt9"], "season": {"tvdb": 1}},
        {"anilist_id": 2, "imdb_id": ["tt9"], "season": {"tvdb": 2}},
    ]

    assert build_series_offsets(entries) == {}


# ──────────────────────────────────────────────
# Franchise-on belüli másik sorozat (100 Years Quest)
# ──────────────────────────────────────────────


def test_franchise_siblings_find_the_other_series():
    """
    A "Fairy Tail: 100 Years Quest" a sorozat címével kezdődik, de saját IMDb
    azonosítót visel: a Stremio szemszögéből másik sorozat.
    """
    entries = [
        {"anilist_id": 1, "imdb_id": ["tt1528406"], "anime-planet_id": "fairy-tail"},
        {"anilist_id": 2, "imdb_id": ["tt1528406"], "anime-planet_id": "fairy-tail-2"},
        {
            "anilist_id": 3,
            "imdb_id": ["tt15414478"],
            "anime-planet_id": "fairy-tail-100-years-quest",
        },
    ]

    siblings = build_franchise_siblings(entries)

    assert siblings["tt1528406"] == ("fairy tail 100 years quest",)


def test_franchise_siblings_ignore_the_same_series_arcs():
    """
    A Demon Slayer ívei ugyanazt az IMDb azonosítót viselik, tehát ugyanaz a
    sorozat - ezeket nem szabad idegennek venni.
    """
    entries = [
        {
            "anilist_id": 1,
            "imdb_id": ["tt9335498"],
            "anime-planet_id": "demon-slayer-kimetsu-no-yaiba",
        },
        {
            "anilist_id": 2,
            "imdb_id": ["tt9335498"],
            "anime-planet_id": "demon-slayer-kimetsu-no-yaiba-swordsmith-village-arc",
        },
    ]

    assert build_franchise_siblings(entries) == {}


def test_franchise_siblings_need_a_name_boundary():
    """Csak a kötőjellel folytatódó név a franchise tagja, a ragasztott nem."""
    entries = [
        {"anilist_id": 1, "imdb_id": ["tt1"], "anime-planet_id": "bleach"},
        {"anilist_id": 2, "imdb_id": ["tt2"], "anime-planet_id": "bleachers"},
    ]

    assert build_franchise_siblings(entries) == {}
