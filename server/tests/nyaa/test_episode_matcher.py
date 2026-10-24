"""
A folytatólagos (absolute) sorszámozás feloldásának tesztjei.

Ezek a tesztek a teljes láncot járják be: a core `StreamFileResolver` a
regisztrált epizód-illesztőn keresztül kérdezi meg a Nyaa providert, hogy egy
torrent- vagy fájlnév lefedi-e a kért évadot/epizódot.
"""

import pytest

from app.common.schemas.internal import SeriesInfo
from app.common.torrent_info import TorrentFileInfo, TorrentInfo
from app.modules.indexer_definitions.integrations.nyaa import episode_matcher
from app.modules.indexer_definitions.integrations.nyaa.numbering import (
    SeasonMap,
    SeriesOffsets,
)
from app.modules.torrent_streams.utils.stream_file_resolver import StreamFileResolver

ONE_PIECE = "tt0388629"
FRIEREN = "tt22248376"

# One Piece: az első 22 évad összesen 1154 rész (21 x 52 + 62), a 23. évad
# tehát az 1155. résztől indul - így az 1174. rész a 23. évad 20. része.
ONE_PIECE_SEASONS = SeasonMap(
    counts=(*((season, 52) for season in range(1, 22)), (22, 62), (23, 60))
)
FRIEREN_SEASONS = SeasonMap(counts=((1, 28), (2, 10)))

FAIRY_TAIL = "tt1528406"
# Nyolc Cinemeta évad, három tényleges sorozat (175 + 102 + 51 rész).
FAIRY_TAIL_SEASONS = SeasonMap(
    counts=((1, 48), (2, 48), (3, 54), (4, 25), (5, 51), (6, 39), (7, 12), (8, 51))
)
FAIRY_TAIL_SERIES = SeriesOffsets(offsets=(0, 175, 277))


@pytest.fixture(autouse=True)
def matcher_registered():
    """Az illesztő regisztrálása és a gyorsítótár ürítése tesztenként."""
    episode_matcher.forget_season_maps()
    episode_matcher.register()

    episode_matcher.remember_season_map(ONE_PIECE, ONE_PIECE_SEASONS)
    episode_matcher.remember_season_map(FRIEREN, FRIEREN_SEASONS)
    episode_matcher.remember_season_map(FAIRY_TAIL, FAIRY_TAIL_SEASONS)
    episode_matcher.remember_series_offsets(FAIRY_TAIL, FAIRY_TAIL_SERIES)
    episode_matcher.remember_series_years(FAIRY_TAIL, {2009: 1, 2014: 2, 2018: 3})

    yield

    episode_matcher.forget_season_maps()


def _torrent_info(name: str, files: list[str] | None = None) -> TorrentInfo:
    entries = files or [name]
    is_pack = len(entries) > 1

    return TorrentInfo(
        info_hash="a" * 40,
        name=name,
        size=100 * len(entries),
        piece_size=16384,
        files=[
            TorrentFileInfo(
                name=entry,
                path=f"{name}/{entry}" if is_pack else entry,
                index=index,
                size=100,
                offset=index * 100,
                start_piece_index=0,
                end_piece_index=1,
                is_video=True,
            )
            for index, entry in enumerate(entries)
        ],
    )


def _resolve(
    torrent_info: TorrentInfo,
    season: int,
    episode: int,
    imdb_id: str = FRIEREN,
) -> str | None:
    resolved = StreamFileResolver(
        torrent_info,
        SeriesInfo(season=season, episode=episode),
        imdb_id=imdb_id,
    ).resolve()
    return resolved.name if resolved else None


def test_season_map_positions_the_absolute_episode():
    assert ONE_PIECE_SEASONS.to_season_episode(1174) == (23, 20)


def test_absolute_numbered_episode_resolves_to_the_right_season():
    """A korábban feloldhatatlan eset: "One Piece - 1174" = 23. évad 20. rész."""
    name = "[SubsPlease] One Piece - 1174 (1080p) [B4711849].mkv"
    torrent_info = _torrent_info(name)

    assert _resolve(torrent_info, 23, 20, ONE_PIECE) == name


@pytest.mark.parametrize(
    ("season", "episode", "indoklas"),
    [
        (23, 21, "szomszédos rész"),
        (23, 19, "előző rész"),
        (11, 74, "a core korábbi téves olvasata"),
        (1, 1174, "a core másik téves olvasata"),
    ],
)
def test_absolute_numbered_episode_rejects_other_episodes(season, episode, indoklas):
    torrent_info = _torrent_info("[SubsPlease] One Piece - 1174 (1080p) [B4711849].mkv")

    assert _resolve(torrent_info, season, episode, ONE_PIECE) is None, indoklas


def test_ep_prefixed_absolute_numbering_resolves():
    name = "[ToonsHub] One Piece EP1174 1080p BILI WEB-DL AAC2.0 H.264.mkv"
    torrent_info = _torrent_info(name)

    assert _resolve(torrent_info, 23, 20, ONE_PIECE) == name
    assert _resolve(torrent_info, 23, 21, ONE_PIECE) is None


def test_second_season_absolute_episode_resolves():
    """Frieren 33. része = 2. évad 5. rész."""
    name = "[SubsPlease] Sousou no Frieren - 33 (1080p) [ABC12345].mkv"
    torrent_info = _torrent_info(name)

    assert _resolve(torrent_info, 2, 5) == name
    assert _resolve(torrent_info, 1, 33) is None


def test_first_season_absolute_episode_still_resolves():
    name = "[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC12345].mkv"
    torrent_info = _torrent_info(name)

    assert _resolve(torrent_info, 1, 12) == name
    assert _resolve(torrent_info, 2, 12) is None


def test_season_marked_pack_resolves_inner_files():
    """Évadcsomag, évadon belüli sorszámmal - korábban egyáltalán nem oldódott fel."""
    torrent_info = _torrent_info(
        "[SubsPlease] Sousou no Frieren S2 (01-10) [Batch]",
        [
            f"[SubsPlease] Sousou no Frieren S2 - {index:02d} (1080p).mkv"
            for index in range(1, 11)
        ],
    )

    assert (
        _resolve(torrent_info, 2, 9)
        == "[SubsPlease] Sousou no Frieren S2 - 09 (1080p).mkv"
    )
    assert (
        _resolve(torrent_info, 2, 1)
        == "[SubsPlease] Sousou no Frieren S2 - 01 (1080p).mkv"
    )
    assert _resolve(torrent_info, 1, 9) is None


def test_absolute_numbered_pack_resolves_inner_files():
    """A 29-38 tartomány a 2. évad 1-10. része."""
    torrent_info = _torrent_info(
        "[Erai-raws] Sousou no Frieren (29-38) [Batch]",
        [
            f"[Erai-raws] Sousou no Frieren - {index} (1080p).mkv"
            for index in range(29, 39)
        ],
    )

    assert (
        _resolve(torrent_info, 2, 1) == "[Erai-raws] Sousou no Frieren - 29 (1080p).mkv"
    )
    assert (
        _resolve(torrent_info, 2, 10)
        == "[Erai-raws] Sousou no Frieren - 38 (1080p).mkv"
    )
    assert _resolve(torrent_info, 1, 5) is None


def test_first_season_pack_resolves_inner_files():
    torrent_info = _torrent_info(
        "[SubsPlease] Sousou no Frieren (01-28) (1080p) [Batch]",
        [
            f"[SubsPlease] Sousou no Frieren - {index:02d} (1080p).mkv"
            for index in range(1, 29)
        ],
    )

    assert (
        _resolve(torrent_info, 1, 17)
        == "[SubsPlease] Sousou no Frieren - 17 (1080p).mkv"
    )
    assert _resolve(torrent_info, 2, 1) is None


def test_standard_numbering_is_unaffected():
    name = "[ToonsHub] Sousou no Frieren S02E05 1080p CR WEB-DL AAC2.0 H.264.mkv"
    torrent_info = _torrent_info(name)

    assert _resolve(torrent_info, 2, 5) == name
    assert _resolve(torrent_info, 2, 6) is None


# ──────────────────────────────────────────────
# Elhatárolás: az illesztő ne szóljon bele más tartalmakba
# ──────────────────────────────────────────────


def test_matcher_defers_for_unknown_imdb_id():
    """Amelyik sorozathoz nincs évadszerkezetünk, ott a core dönt."""
    assert (
        episode_matcher.match_episode(
            "tt9999999",
            "[SubsPlease] One Piece - 1174 (1080p).mkv",
            SeriesInfo(season=23, episode=20),
        )
        is None
    )


def test_matcher_defers_for_unparseable_name():
    assert (
        episode_matcher.match_episode(
            FRIEREN,
            "Valami.Ismeretlen.Kiadas.1080p.WEB-DL.x264",
            SeriesInfo(season=1, episode=1),
        )
        is None
    )


def test_matcher_answers_for_known_series():
    assert (
        episode_matcher.match_episode(
            FRIEREN,
            "[SubsPlease] Sousou no Frieren - 33 (1080p).mkv",
            SeriesInfo(season=2, episode=5),
        )
        is True
    )
    assert (
        episode_matcher.match_episode(
            FRIEREN,
            "[SubsPlease] Sousou no Frieren - 33 (1080p).mkv",
            SeriesInfo(season=1, episode=33),
        )
        is False
    )


def test_resolver_ignores_matcher_without_imdb_id():
    """imdb_id nélkül (pl. torrent azonosító alapú kérés) marad a core logika."""
    torrent_info = _torrent_info("[SubsPlease] One Piece - 1174 (1080p) [B4711849].mkv")

    resolved = StreamFileResolver(
        torrent_info,
        SeriesInfo(season=23, episode=20),
    ).resolve()

    assert resolved is None


def test_unregistered_matcher_restores_core_behaviour():
    torrent_info = _torrent_info("[SubsPlease] One Piece - 1174 (1080p) [B4711849].mkv")

    episode_matcher.unregister()
    try:
        assert _resolve(torrent_info, 23, 20, ONE_PIECE) is None
        # A core saját (téves) olvasata: 11. évad 74. rész
        assert _resolve(torrent_info, 11, 74, ONE_PIECE) is not None
    finally:
        episode_matcher.register()


def test_movies_are_unaffected():
    """Film esetén nincs SeriesInfo, a legnagyobb fájl jön vissza."""
    torrent_info = _torrent_info("[Group] Some Anime Movie (1080p BD).mkv")

    resolved = StreamFileResolver(torrent_info, None, imdb_id=FRIEREN).resolve()

    assert resolved is not None


def test_series_labelled_file_resolves_inside_a_series_pack():
    """
    A HorribleSubs a 2014-es sorozatot "S2"-ként adja ki, 01-tol számozva. A
    Cinemeta szerinti 5. évad 1. része ezért a csomag "S2 - 01" fájlja.
    """
    torrent_info = _torrent_info(
        "[HorribleSubs] Fairy Tail S2 (01-102) [1080p] (Batch)",
        [
            f"[HorribleSubs] Fairy Tail S2 - {episode:02d} [1080p].mkv"
            for episode in range(1, 11)
        ],
    )

    resolved = _resolve(torrent_info, 5, 1, FAIRY_TAIL)

    assert resolved == "[HorribleSubs] Fairy Tail S2 - 01 [1080p].mkv"


def test_series_labelled_file_is_not_offered_for_the_cinemeta_season():
    """A Cinemeta 2. évad 1. része a 49. rész, nem a 2. sorozat első része."""
    torrent_info = _torrent_info("[HorribleSubs] Fairy Tail S2 - 01 [1080p].mkv")

    assert _resolve(torrent_info, 2, 1, FAIRY_TAIL) is None


def test_year_in_the_file_name_selects_the_series():
    """
    A Judas csomag fájljai sorozatonként 001-tol számozódnak, a sorozatot az
    évszám jelöli. Az 5. évad 1. része tehát a (2014)-es sorozat első fájlja.
    """
    torrent_info = _torrent_info(
        "[Judas] Fairy Tail (2009-2014) (Seasons 1-8 + OVAs) [BD 1080p]",
        [
            "[Judas] Fairy Tail (2009) - 001.mkv",
            "[Judas] Fairy Tail (2009) - 176.mkv",
            "[Judas] Fairy Tail (2014) - 001.mkv",
        ],
    )

    assert (
        _resolve(torrent_info, 5, 1, FAIRY_TAIL)
        == "[Judas] Fairy Tail (2014) - 001.mkv"
    )


def test_year_labelled_file_keeps_the_first_series_intact():
    """A (2009)-es sorozat első fájlja marad az első évad első része."""
    torrent_info = _torrent_info(
        "[Judas] Fairy Tail (2009-2014) (Seasons 1-8 + OVAs) [BD 1080p]",
        [
            "[Judas] Fairy Tail (2009) - 001.mkv",
            "[Judas] Fairy Tail (2014) - 001.mkv",
        ],
    )

    assert (
        _resolve(torrent_info, 1, 1, FAIRY_TAIL)
        == "[Judas] Fairy Tail (2009) - 001.mkv"
    )


def test_year_label_bounds_the_episode_to_its_series():
    """
    A 2009-es sorozat 175 részes, a "(2009) - 176" tehát önmagával mond
    ellent: nem a 176. rész, vagyis nem az 5. évad első része.
    """
    verdict = episode_matcher.match_episode(
        FAIRY_TAIL,
        "[Judas] Fairy Tail (2009) - 176.mkv",
        SeriesInfo(season=5, episode=1),
    )

    assert verdict is False


def test_sibling_series_file_is_rejected_inside_a_combined_pack():
    """
    A vegyes csomag megmarad, mert a kért epizódot is tartalmazza - a benne
    lévő 100 Years Quest fájl viszont saját IMDb azonosítóval bíró másik
    sorozat, tehát nem az első évad első része.
    """
    episode_matcher.remember_foreign_titles(FAIRY_TAIL, ("fairy tail 100 years quest",))
    torrent_info = _torrent_info(
        "[anime4life.] Fairy Tail Complete Series + 100 Years Quest + Movies",
        [
            "Fairy.Tail.100.Years.Quest.S01E01.1080p.mkv",
            "[Placebo] Fairy Tail - 001.mkv",
        ],
    )

    assert _resolve(torrent_info, 1, 1, FAIRY_TAIL) == "[Placebo] Fairy Tail - 001.mkv"


@pytest.mark.parametrize(
    "name",
    [
        "Fairy Tail Phoenix Priestess Movie 01.mkv",
        "[Anime Time] Fairy Tail - Movie 01 - Dragon Cry.mkv",
        "[AnimeRG] Fairy Tail - OVA - 01 [480p 10bit DVD] [JRR].mkv",
    ],
)
def test_movie_and_special_files_are_not_season_episodes(name):
    """
    Film és különkiadás nem a sorozat évadának epizódja. A csomagon belüli
    fájlnál ezt a core beépített logikája nem látja, ezért itt mondjuk ki.
    """
    verdict = episode_matcher.match_episode(
        FAIRY_TAIL, name, SeriesInfo(season=1, episode=1)
    )

    assert verdict is False


def test_movie_file_is_left_to_the_core_for_season_zero():
    """A 0. évad kérésénél a film/különkiadás épp a keresett tartalom lehet."""
    verdict = episode_matcher.match_episode(
        FAIRY_TAIL,
        "[Anime Time] Fairy Tail - Movie 01 - Dragon Cry.mkv",
        SeriesInfo(season=0, episode=1),
    )

    assert verdict is None
