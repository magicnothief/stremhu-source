import asyncio

import httpx
import pytest

from app.modules.indexer_definitions.integrations.nyaa import (
    NyaaIndexerDefinition,
    _AnimeEntry,
    _is_anime_meta,
    _normalize,
    _parse_release_episodes,
    _parse_release_title,
    _parse_subsplease_episode,
    _release_name_from_magnet,
    _SubsPleaseRelease,
)
from app.modules.indexer_definitions.schemas.internal import IndexerDefinitionTorrent

FRIEREN_EPISODE_1 = "[SubsPlease] Sousou no Frieren - 01 (1080p) [A].mkv"
FRIEREN_EPISODE_2 = "[SubsPlease] Sousou no Frieren - 02 (1080p) [B].mkv"
FRIEREN_BATCH = "[SubsPlease] Sousou no Frieren S2 (01-10) (1080p) [Batch]"
OTHER_ANIME_EPISODE = "[SubsPlease] Kaiju No. 8 - 01 (1080p) [B].mkv"

FRIEREN_TITLES = {"sousou no frieren"}
FRIEREN_BASE_TITLES = ["sousou no frieren"]


def create_release(name: str, torrent_id: str, seeders: int):
    return (
        name,
        IndexerDefinitionTorrent(
            torrent_id=torrent_id,
            download_url=f"https://nyaa.si/download/{torrent_id}.torrent",
            seeders=seeders,
        ),
    )


def create_definition(releases: list, queried: list[str] | None = None):
    definition = NyaaIndexerDefinition()

    async def fake_search(query: str, release_group: str):
        _ = release_group
        if queried is not None:
            queried.append(query)
        return releases

    definition._search = fake_search

    return definition


def search_release_group(definition: NyaaIndexerDefinition, queries: list[str]):
    return asyncio.run(
        definition._search_release_group(
            "SubsPlease",
            queries,
            FRIEREN_TITLES,
            FRIEREN_BASE_TITLES,
        )
    )


def test_releases_without_seeders_are_dropped():
    """
    A 0 seederes torrent nem játszható le.

    A TorrentSourceProvider viszont minden visszaadott torrenthez letölti a
    .torrent fájlt, ezért itt kell kiszűrni - nem a stream szűrőben.
    """
    definition = create_definition(
        [
            create_release(FRIEREN_EPISODE_1, "1", 0),
            create_release(FRIEREN_EPISODE_2, "2", 7),
        ]
    )

    torrents = search_release_group(definition, ["sousou no frieren"])

    assert [torrent.torrent_id for torrent in torrents] == ["2"]


def test_unrelated_releases_are_dropped():
    definition = create_definition(
        [
            create_release(FRIEREN_EPISODE_1, "1", 5),
            create_release(OTHER_ANIME_EPISODE, "2", 5),
        ]
    )

    torrents = search_release_group(definition, ["sousou no frieren"])

    assert [torrent.torrent_id for torrent in torrents] == ["1"]


def test_query_loop_stops_at_first_matching_variant():
    """A címváltozatok ugyanarra az animére mutatnak, ezért az első találat elég."""
    queried: list[str] = []
    definition = create_definition(
        [create_release(FRIEREN_EPISODE_1, "1", 5)],
        queried,
    )

    search_release_group(definition, ["sousou no frieren", "frieren"])

    assert queried == ["sousou no frieren"]


def test_query_loop_continues_while_there_is_no_match():
    queried: list[str] = []
    definition = create_definition([], queried)

    search_release_group(definition, ["sousou no frieren", "frieren"])

    assert queried == ["sousou no frieren", "frieren"]


def test_release_episodes_are_parsed_for_filtering():
    assert _parse_release_episodes(FRIEREN_EPISODE_1) == [1]
    assert _parse_release_episodes(
        "[Erai-raws] Show - 04 [1080p CR WEB-DL AVC AAC][MultiSub][ABCD1234]"
    ) == [4]
    # Javított kiadás és special a megelőző epizódhoz tartozik
    assert _parse_release_episodes("[SubsPlease] Show - 09v2 (1080p) [A].mkv") == [9]

    # Batch kiadások tartománya
    assert _parse_release_episodes(FRIEREN_BATCH) == list(range(1, 11))
    assert _parse_release_episodes(
        "[Erai-raws] Bleach - 001 ~ 366 [1080p][MultiSub] [BATCH]"
    ) == list(range(1, 367))

    # Ha nem állapítható meg, None - a hívó ilyenkor megtartja a torrentet
    assert _parse_release_episodes("[SubsPlease] Some Movie (1080p) [A].mkv") is None


def test_releases_for_other_episodes_are_not_returned():
    """
    Minden visszaadott torrenthez letöltődik egy .torrent fájl, mielőtt a
    lejátszási lista megjelenne - a más epizódokhoz tartozók csak lassítanak.
    """
    definition = create_definition(
        [
            create_release(FRIEREN_EPISODE_1, "1", 5),
            create_release(FRIEREN_EPISODE_2, "2", 5),
            create_release(FRIEREN_BATCH, "3", 5),
        ]
    )

    torrents = asyncio.run(
        definition._search_release_group(
            "SubsPlease",
            ["sousou no frieren"],
            FRIEREN_TITLES,
            FRIEREN_BASE_TITLES,
            episode=2,
        )
    )

    # A 2. rész kiadása és az azt tartalmazó batch marad
    assert sorted(torrent.torrent_id for torrent in torrents) == ["2", "3"]


def test_subsplease_episode_field_is_parsed():
    assert _parse_subsplease_episode("04") == ([4], False)
    assert _parse_subsplease_episode("1171") == ([1171], False)
    assert _parse_subsplease_episode("01-13") == (list(range(1, 14)), False)
    assert _parse_subsplease_episode("Movie") == ([], True)
    # Ismeretlen alak: nem tudunk epizódot, de nem is film
    assert _parse_subsplease_episode("OVA") == ([], False)


def test_release_name_is_read_from_the_magnet():
    magnet = (
        "magnet:?xt=urn:btih:ABC&dn=%5BSubsPlease%5D%20Grand%20Blue%20S3%20-%20"
        "04%20%281080p%29%20%5BABCD1234%5D.mkv&tr=http%3A%2F%2Ftracker"
    )

    assert (
        _release_name_from_magnet(magnet)
        == "[SubsPlease] Grand Blue S3 - 04 (1080p) [ABCD1234].mkv"
    )
    assert _release_name_from_magnet("magnet:?xt=urn:btih:ABC") == ""


def test_subsplease_metadata_decides_instead_of_the_name():
    """
    A SubsPlease saját adata felülírja a névelemzést.

    A "- 00" epizódszámú kiadás a névből epizódnak látszik, az API viszont
    filmként jelöli - epizód-kérésre így nem kerül a listába.
    """
    film_release = "[SubsPlease] Youjo Senki Movie - 00 (1080p) [A].mkv"
    definition = create_definition([create_release(film_release, "1", 5)])

    torrents = asyncio.run(
        definition._search_release_group(
            "SubsPlease",
            ["youjo senki"],
            {"youjo senki movie"},
            ["youjo senki"],
            episode=4,
            subsplease_index={
                film_release: _SubsPleaseRelease(
                    show="Youjo Senki Movie", episodes=[], is_movie=True
                )
            },
        )
    )

    assert torrents == []


def test_series_episodes_are_not_offered_for_a_movie():
    """
    Film kérésnél a resolver a legnagyobb fájlt adja vissza.

    A "Youjo Senki Movie" alapcíme illeszkedik a sorozat kiadásaira is, így a
    felhasználó a film helyett egy sorozat-részt kapna.
    """
    definition = create_definition(
        [
            create_release("[Erai-raws] Youjo Senki II - 04 [1080p][MultiSub]", "1", 5),
            create_release(
                "[Erai-raws] Youjo Senki Movie - 00 [1080p][MultiSub].mkv", "2", 5
            ),
            create_release(
                "[Erai-raws] Youjo Senki - Sabaku no Pasta [1080p][MultiSub]", "3", 5
            ),
        ]
    )

    torrents = asyncio.run(
        definition._search_release_group(
            "Erai-raws",
            ["youjo senki"],
            {"youjo senki movie"},
            ["youjo senki"],
            is_movie=True,
        )
    )

    # A számozott sorozat-rész kiesik, a film és a special marad
    assert sorted(torrent.torrent_id for torrent in torrents) == ["2", "3"]


def test_unknown_episode_releases_are_kept():
    """Amit nem tudunk beazonosítani, azt nem dobjuk el."""
    definition = create_definition(
        [create_release("[SubsPlease] Some Movie (1080p) [A].mkv", "1", 5)]
    )

    torrents = asyncio.run(
        definition._search_release_group(
            "SubsPlease",
            ["some movie"],
            {"some movie"},
            ["some movie"],
            episode=3,
        )
    )

    assert [torrent.torrent_id for torrent in torrents] == ["1"]


def test_only_japanese_animation_counts_as_anime():
    assert _is_anime_meta({"genres": ["Animation", "Action"], "country": "Japan"})

    # Nyugati rajzfilm: animáció, de nem anime
    assert not _is_anime_meta(
        {"genres": ["Animation", "Comedy"], "country": "United States"}
    )

    # Élőszereplős japán sorozat
    assert not _is_anime_meta({"genres": ["Drama"], "country": "Japan"})
    assert not _is_anime_meta({})


BLEACH_TITLES = {"bleach", "bleach sennen kessen hen"}
BLEACH_TYBW_RELEASE = (
    "[Erai-raws] Bleach: Sennen Kessen Hen - Soukoku Tan - 14 [1080p][MultiSub]"
)


def match_release(release_name: str, titles: set[str], strict: bool, season: int = 1):
    definition = NyaaIndexerDefinition()
    release_title = _normalize(_parse_release_title(release_name))

    return definition._matches(
        release_title, titles, sorted(titles), season if strict else None
    )


def test_sequel_is_not_served_for_the_original_series():
    """
    A Bleach és a Bleach: Sennen Kessen-hen egy IMDb azonosító alá tartozik.

    Az évad ismeretében csak a kért sorozat kiadásait fogadjuk el, különben az
    eredeti sorozat 14. epizódja helyett a folytatásét kapná a felhasználó.
    """
    assert not match_release(BLEACH_TYBW_RELEASE, {"bleach"}, strict=True)

    # A folytatás saját évadánál viszont pont ez a kiadás kell
    assert match_release(
        BLEACH_TYBW_RELEASE,
        {"bleach sennen kessen hen soukoku tan"},
        strict=True,
    )


RAKUDAI_TITLE = (
    "rakudai kenja no gakuin musou nidome no tensei s rank cheat majutsushi bouken roku"
)


def test_shortened_release_name_matches_the_full_title():
    """
    A kiadók a hosszú címeket levágják az alcímnél.

    "[SubsPlease] Rakudai Kenja no Gakuin Musou - 06" a fenti teljes címhez
    tartozik - enélkül az ilyen animékhez egyetlen találat sem jönne vissza.
    """
    assert match_release(
        "[SubsPlease] Rakudai Kenja no Gakuin Musou - 06 (1080p) [A].mkv",
        {RAKUDAI_TITLE},
        strict=True,
    )


BOTSURAKU_TITLE = _normalize(
    "Botsuraku Yotei no Kizoku dakedo, Hima Datta kara Mahou wo Kiwamete mita"
)


def test_differently_spaced_title_still_matches():
    """
    A kiadó és az AniList másképp tagolja ugyanazt a címet.

    Az AniList "Kiwamete mita"-t ír, az Erai-raws "Kiwametemita"-t - szóközök
    nélkül viszont azonosak, enélkül a sorozathoz egy találat sem jönne vissza.
    """
    assert match_release(
        "[Erai-raws] Botsuraku Yotei no Kizoku dakedo, Hima Datta kara Mahou wo "
        "Kiwametemita - 12 [1080p CR WEB-DL AVC AAC][MultiSub][E8AF6368]",
        {BOTSURAKU_TITLE},
        strict=True,
    )

    # A tagolás eltérése nem hozhat össze két különböző sorozatot
    assert not match_release(
        "[SubsPlease] Kaiju No. 8 - 01 (1080p) [A].mkv",
        {BOTSURAKU_TITLE},
        strict=True,
    )


def test_franchise_root_does_not_match_a_sequel_title():
    """A rövidítés csak lefelé mehet, és nem lehet egy-két szavas gyökér."""
    # A folytatás kiadása nem illeszkedik az alapsorozat címére
    assert not match_release(BLEACH_TYBW_RELEASE, {"bleach"}, strict=True)

    # És az alapsorozaté sem a folytatás címére: a "Bleach" túl rövid ahhoz,
    # hogy a "Bleach: Sennen Kessen-hen" rövidítésének tekintsük
    assert not match_release(
        "[Erai-raws] Bleach - 001 ~ 366 [1080p][MultiSub] [BATCH]",
        {"bleach sennen kessen hen"},
        strict=True,
    )


MUSHOKU_SEASON_3_TITLES = {"mushoku tensei iii isekai ittara honki dasu"}
MUSHOKU_SEASON_2_TITLES = {"mushoku tensei ii isekai ittara honki dasu"}
MUSHOKU_SUBSPLEASE_S3 = "[SubsPlease] Mushoku Tensei S3 - 05 (1080p) [A].mkv"


def test_release_and_title_may_mark_the_season_differently():
    """
    A kiadó "S3"-at ír, az AniList "III"-at - ugyanaz az évad.

    Enélkül a SubsPlease kiadásai eltűnnek, és csak az Erai-raws marad.
    """
    assert match_release(
        MUSHOKU_SUBSPLEASE_S3, MUSHOKU_SEASON_3_TITLES, strict=True, season=3
    )
    assert match_release(
        "[Erai-raws] Mushoku Tensei III - Isekai Ittara Honki Dasu - 05 [1080p]",
        MUSHOKU_SEASON_3_TITLES,
        strict=True,
        season=3,
    )


def test_unmarked_release_is_the_first_season():
    """
    A jelöletlen kiadás az első évad.

    A "Clevatess II" 2. évadának címéből az évad-jelölőt elhagyva pont az 1.
    évad címe marad, így a jelöletlen "[SubsPlease] Clevatess - 04" - ami az
    1. évad 4. része - a 2. évad 4. részeként jelenne meg.
    """
    assert not match_release(
        "[SubsPlease] Clevatess - 04 (1080p) [59B9B1D0].mkv",
        {"clevatess ii"},
        strict=True,
        season=2,
    )

    # A 2. évad saját kiadása viszont kell
    assert match_release(
        "[SubsPlease] Clevatess S2 - 04 (1080p) [22125AA9].mkv",
        {"clevatess ii"},
        strict=True,
        season=2,
    )

    # És az 1. évadnál a jelöletlen kiadás a helyes találat
    assert match_release(
        "[SubsPlease] Clevatess - 04 (1080p) [59B9B1D0].mkv",
        {"clevatess"},
        strict=True,
        season=1,
    )


def test_a_season_does_not_match_another_season_of_the_same_show():
    """Az évad-jelölő az egyetlen különbség a folytatások között."""
    assert not match_release(
        MUSHOKU_SUBSPLEASE_S3, MUSHOKU_SEASON_2_TITLES, strict=True, season=2
    )
    assert not match_release(
        "[SubsPlease] Mushoku Tensei S2 - 05 (1080p) [A].mkv",
        MUSHOKU_SEASON_3_TITLES,
        strict=True,
        season=3,
    )


def test_season_marker_still_matches_in_strict_mode():
    """
    Az évad-jelölő nem tehet különbséget a cím és a kiadás neve között.

    A kért évaddal viszont egyeznie kell: a "Frieren S2" a 2. évadhoz tartozik,
    az elsőhöz nem.
    """
    assert match_release(
        "[SubsPlease] Sousou no Frieren S2 - 10 (1080p) [A].mkv",
        {"sousou no frieren"},
        strict=True,
        season=2,
    )
    assert not match_release(
        "[SubsPlease] Sousou no Frieren S2 - 10 (1080p) [A].mkv",
        {"sousou no frieren"},
        strict=True,
        season=1,
    )
    assert match_release(
        "[Erai-raws] Mairimashita Iruma-kun 4th Season - 17 [1080p][MultiSub]",
        {"mairimashita iruma kun"},
        strict=True,
        season=4,
    )


def test_without_season_the_looser_matching_is_kept():
    """Évad nélkül (pl. film) marad a régi, megengedőbb illesztés."""
    assert match_release(BLEACH_TYBW_RELEASE, BLEACH_TITLES, strict=False)


def test_season_entries_are_selected_by_tvdb_season():
    entries = [
        _AnimeEntry(
            anilist_id=269, entry_type="TV", tvdb_season=1, tvdb_episode_offset=None
        ),
        _AnimeEntry(
            anilist_id=116674, entry_type="TV", tvdb_season=17, tvdb_episode_offset=None
        ),
    ]

    selected = NyaaIndexerDefinition._select_season_entries(entries, 1)
    assert [entry.anilist_id for entry in selected] == [269]

    selected = NyaaIndexerDefinition._select_season_entries(entries, 17)
    assert [entry.anilist_id for entry in selected] == [116674]

    # Évad nélkül mindent visszaadunk
    assert len(NyaaIndexerDefinition._select_season_entries(entries, None)) == 2


def test_entries_without_season_data_are_used_as_fallback():
    """
    A Fribb listában az eredeti sorozatnál gyakran hiányzik az évad.

    A Bleach alapsorozatának nincs évadszáma, a Sennen Kessen-hen évadai
    viszont 17-esként szerepelnek - az 1. évadra így is az alapsorozat kell.
    """
    original = _AnimeEntry(
        anilist_id=269, entry_type="TV", tvdb_season=None, tvdb_episode_offset=None
    )
    sequel = _AnimeEntry(
        anilist_id=116674, entry_type="TV", tvdb_season=17, tvdb_episode_offset=None
    )

    selected = NyaaIndexerDefinition._select_season_entries([original, sequel], 1)
    assert [entry.anilist_id for entry in selected] == [269]

    selected = NyaaIndexerDefinition._select_season_entries([original, sequel], 17)
    assert [entry.anilist_id for entry in selected] == [116674]


def create_rate_limited_response(retry_after: str | None = None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    request = httpx.Request("GET", "https://nyaa.si/download/1.torrent")
    return httpx.Response(
        httpx.codes.TOO_MANY_REQUESTS,
        headers=headers,
        request=request,
    )


def download_with_responses(monkeypatch, responses: list):
    """A super().download_torrent() helyett a megadott válaszokat adja vissza."""
    definition = NyaaIndexerDefinition()
    calls = {"count": 0}
    delays: list[float] = []

    async def fake_download(self, download_url: str):
        _ = self, download_url
        result = responses[calls["count"]]
        calls["count"] += 1
        if isinstance(result, BaseException):
            raise result
        return result

    async def fake_sleep(delay: float):
        delays.append(delay)

    monkeypatch.setattr(
        "app.modules.indexer_definitions.base_indexer_definition."
        "BaseIndexerDefinition.download_torrent",
        fake_download,
    )
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    return definition, calls, delays


def test_rate_limited_download_is_retried(monkeypatch):
    """
    A 429 nem hiba, hanem várni kell.

    Enélkül a rate limitre futó kiadások némán hiányoznának a listából.
    """
    rate_limited = httpx.HTTPStatusError(
        "429",
        request=httpx.Request("GET", "https://nyaa.si/download/1.torrent"),
        response=create_rate_limited_response(),
    )
    definition, calls, delays = download_with_responses(
        monkeypatch,
        [rate_limited, rate_limited, b"torrent-bytes"],
    )

    result = asyncio.run(definition.download_torrent("/download/1.torrent"))

    assert result == b"torrent-bytes"
    assert calls["count"] == 3
    # Növekvő várakozás a próbálkozások között
    assert delays == [1.5, 3.0]


def test_retry_after_header_is_respected(monkeypatch):
    rate_limited = httpx.HTTPStatusError(
        "429",
        request=httpx.Request("GET", "https://nyaa.si/download/1.torrent"),
        response=create_rate_limited_response(retry_after="4"),
    )
    definition, _, delays = download_with_responses(
        monkeypatch,
        [rate_limited, b"torrent-bytes"],
    )

    asyncio.run(definition.download_torrent("/download/1.torrent"))

    assert delays == [4.0]


def test_non_rate_limit_errors_are_not_retried(monkeypatch):
    not_found = httpx.HTTPStatusError(
        "404",
        request=httpx.Request("GET", "https://nyaa.si/download/1.torrent"),
        response=httpx.Response(
            httpx.codes.NOT_FOUND,
            request=httpx.Request("GET", "https://nyaa.si/download/1.torrent"),
        ),
    )
    definition, calls, _ = download_with_responses(monkeypatch, [not_found])

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(definition.download_torrent("/download/1.torrent"))

    assert calls["count"] == 1


def test_release_title_is_extracted_from_release_name():
    assert _parse_release_title(FRIEREN_EPISODE_1) == "Sousou no Frieren"

    # Erai-raws: a címben is van kötőjel, az epizódszám a legutolsó
    assert (
        _parse_release_title(
            "[Erai-raws] Mushoku Tensei III - Isekai Ittara Honki Dasu - 04 "
            "[1080p CR WEB-DL AVC AAC][MultiSub][63594405].mkv"
        )
        == "Mushoku Tensei III - Isekai Ittara Honki Dasu"
    )

    # Batch kiadás: nincs epizódszám
    assert _parse_release_title(FRIEREN_BATCH) == "Sousou no Frieren S2"
