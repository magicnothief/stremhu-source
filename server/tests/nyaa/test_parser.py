"""A Nyaa cím elemző egységtesztjei valós kiadásneveken."""

import pytest

from app.modules.indexer_definitions.integrations.nyaa.parser import (
    NumberingKind,
    parse_release_title,
)


@pytest.mark.parametrize(
    ("title", "expected_group"),
    [
        ("[SubsPlease] One Piece - 1173 (720p) [D1548DD4].mkv", "SubsPlease"),
        ("[Erai-raws] One Piece - 1174 [480p CR WEB-DL AVC AAC]", "Erai-raws"),
        ("[Anime Time] Naruto Shippuden Complete (001-500) [Batch]", "Anime Time"),
        ("[ex-GJM] Kaguya-sama ~Love is War~ S3 - 13 [30F4DC42].mkv", "ex-GJM"),
        ("[A&C] One Piece - Movie 01 (BD 1080p HEVC)", "A&C"),
        # Scene stílusú aláírás zárójeles kiadó nélkül
        (
            "Jujutsu Kaisen S03E12 Sendai Colony 1080p NF WEB-DL AAC2.0 H 264-VARYG",
            "VARYG",
        ),
        (
            "Bleach S17E42 Thousand-Year Blood War 1080p DSNP WEB-DL AAC2.0 H 264-NTb",
            "NTb",
        ),
        # Tisztán technikai előtag nem kiadó
        ("[1080p] Some Anime - 05", None),
    ],
)
def test_release_group_extraction(title, expected_group):
    assert parse_release_title(title).release_group == expected_group


@pytest.mark.parametrize(
    ("title", "kind", "seasons", "start", "end"),
    [
        # Szabványos SxxExx
        (
            "[ToonsHub] SPY x FAMILY S03E13 1080p CR WEB-DL DUAL AAC2.0 H.264",
            NumberingKind.STANDARD,
            (3,),
            13,
            13,
        ),
        (
            "[Yameii] DAN DA DAN - S02E11 [English Dub] [CR WEB-DL 1080p]",
            NumberingKind.STANDARD,
            (2,),
            11,
            11,
        ),
        # SxxExx tartomány
        ("[Judas] Tokyo Ghoul S01E01-E12 [1080p]", NumberingKind.STANDARD, (1,), 1, 12),
        # Folytatólagos (absolute) sorszám évadjelölés nélkül
        (
            "[SubsPlease] One Piece - 1173 (720p) [D1548DD4].mkv",
            NumberingKind.ABSOLUTE,
            (),
            1173,
            1173,
        ),
        # Hosszú sorszám EP előtaggal
        (
            "[ToonsHub] One Piece EP1172 1080p BILI WEB-DL AAC2.0 H.265",
            NumberingKind.ABSOLUTE,
            (),
            1172,
            1172,
        ),
        # E előtag verzióval
        (
            "[Knight-Subs] Bleach TYBW - E42v2 - Son of Darkness (1080p AMZN WEB-DL)",
            NumberingKind.ABSOLUTE,
            (),
            42,
            42,
        ),
        # Évadjelölés + évadon belüli sorszám
        (
            "[SubsPlease] Sousou no Frieren S2 - 09 (720p) [57A94459].mkv",
            NumberingKind.STANDARD,
            (2,),
            9,
            9,
        ),
        (
            "[Erai-raws] Sousou no Frieren 2nd Season - 10 [1080p CR WEBRip HEVC AAC]",
            NumberingKind.STANDARD,
            (2,),
            10,
            10,
        ),
        # Évad csomag epizódszám nélkül
        (
            "[Ironclad] Sousou no Frieren - S02 [WEB.1080p.AV1]",
            NumberingKind.SEASON_PACK,
            (2,),
            None,
            None,
        ),
        (
            "[Purple] Jujutsu Kaisen (2020) - S03 - The Culling Game Part 1 (BD 1080p)",
            NumberingKind.SEASON_PACK,
            (3,),
            None,
            None,
        ),
        # Batch tartománnyal
        (
            "[SubsPlease] Sousou no Frieren S2 (01-10) (480p) [Batch]",
            NumberingKind.BATCH,
            (2,),
            1,
            10,
        ),
        (
            "[SubsPlease] Sousou no Frieren (01-28) (1080p) [V2] [Batch]",
            NumberingKind.BATCH,
            (),
            1,
            28,
        ),
        ("Some Show 01~12 [Batch][1080p]", NumberingKind.BATCH, (), 1, 12),
        (
            "[Hatsuyuki] Naruto Shippuuden 243-275 [848x480] batch",
            NumberingKind.BATCH,
            (),
            243,
            275,
        ),
        # Batch tartomány nélkül
        (
            "[JacobSwaggedUp] Steins;Gate 0 (BD 1280x720) [MP4 Batch]",
            NumberingKind.BATCH,
            (),
            None,
            None,
        ),
        # Teljes sorozat
        (
            "[Anime Time] Naruto Shippuden Complete (001-500 + Movies) [Batch]",
            NumberingKind.COMPLETE,
            (),
            1,
            500,
        ),
        # Film és special
        ("[A&C] One Piece - Movie 01 (BD 1080p HEVC)", NumberingKind.MOVIE, (), 1, 1),
        (
            "[Erai-raws] Steins Gate 0 - Special [720p].mkv",
            NumberingKind.SPECIAL,
            (),
            None,
            None,
        ),
        # Semmilyen sorszám
        (
            "[Exiled-Destiny] Steins;Gate [Dual Audio]",
            NumberingKind.UNKNOWN,
            (),
            None,
            None,
        ),
    ],
)
def test_numbering_forms(title, kind, seasons, start, end):
    parsed = parse_release_title(title)
    assert parsed.kind is kind
    assert parsed.seasons == seasons
    assert parsed.episode_start == start
    assert parsed.episode_end == end


def test_title_number_is_not_mistaken_for_episode():
    """A címben szereplő szám (Steins Gate 0) nem epizódszám."""
    parsed = parse_release_title("Steins Gate 0 - 24 (1920x1080 HEVC AAC).mkv")
    assert parsed.episode_start == 24
    assert parsed.title == "Steins Gate 0"


def test_year_range_is_not_an_episode_range():
    parsed = parse_release_title(
        "[AOmundson] Steins;Gate Complete Series (2011-2018) [Dual Audio] (BD 1080p)"
    )
    assert parsed.kind is NumberingKind.COMPLETE
    assert parsed.episode_start is None


def test_resolution_dimensions_are_not_an_episode_range():
    parsed = parse_release_title("[Group] Some Show (BD 1280x720) [MP4 Batch]")
    assert parsed.episode_start is None


@pytest.mark.parametrize(
    ("title", "attribute", "expected"),
    [
        ("[G] Show - 01 [1080p]", "resolution", "1080p"),
        ("[G] Show - 01 [720p]", "resolution", "720p"),
        ("[G] Show - 01 [480p CR WEB-DL AVC AAC]", "source", "web-dl"),
        ("[G] Show - 01 (BD 1080p HEVC)", "source", "bluray"),
        ("[G] Show - 01 [1080p HEVC x265 10Bit][AAC]", "video_codec", "x265"),
        ("[G] Show - 01 [WEB.1080p.AV1]", "video_codec", "av1"),
        ("[G] Show S01E01 1080p WEB-DL AAC2.0 H.264", "audio_codec", "aac"),
        ("[G] Show S01E01 1080p WEB-DL DDP5.1 H.264", "audio_codec", "eac3"),
        ("[G] Show S01E01 1080p WEB-DL DDP5.1 H.264", "audio_channels", "5.1"),
        ("[G] Show - 01 (WEB 1080p FLAC)", "audio_codec", "flac"),
    ],
)
def test_technical_tags(title, attribute, expected):
    assert getattr(parse_release_title(title), attribute) == expected


def test_flags_and_crc():
    parsed = parse_release_title(
        "[Yameii] DAN DA DAN - S02E11 [English Dub] [CR WEB-DL 1080p] [2DD0EAE0]"
    )
    assert parsed.is_dub is True
    assert parsed.crc32 == "2DD0EAE0"

    dual = parse_release_title("[EMBER] Dandadan S02E10 [1080p] [Dual Audio HEVC]")
    assert dual.is_dual_audio is True


def test_alternative_titles_are_kept():
    parsed = parse_release_title(
        "[Ironclad] Sousou no Frieren - S02 [WEB.1080p.AV1] "
        "| Frieren: Beyond Journey's End (Multi-Subs)"
    )
    assert parsed.title == "Sousou no Frieren"
    assert any("Frieren" in alt for alt in parsed.alternative_titles)


def test_version_extraction():
    assert parse_release_title("[G] Show - 05v2 (1080p)").version == 2
    assert parse_release_title("[G] Show S01E05v3 (1080p)").version == 3


def test_empty_and_garbage_titles_do_not_raise():
    for value in ("", "   ", "???", "[]", "[][]"):
        parsed = parse_release_title(value)
        assert parsed.kind is NumberingKind.UNKNOWN


def test_pack_detection():
    assert parse_release_title("[G] Show (01-12) [Batch]").is_pack is True
    assert parse_release_title("[G] Show S01E01-E12 [1080p]").is_pack is True
    assert parse_release_title("[G] Show - 05 (1080p)").is_pack is False
    assert parse_release_title("[G] Show - 05 (1080p)").is_single_episode is True


def test_season_word_range_is_read_as_seasons():
    """
    A "(Seasons 1-8 + OVAs)" nyolc évadot jelöl, nem az 1-8. epizódot. Enélkül
    a teljes sorozatot tartalmazó csomag csak az 1. évadra jelenne meg.
    """
    parsed = parse_release_title(
        "[Judas] Fairy Tail (2009-2014) (Seasons 1-8 + OVAs) [BD 1080p][HEVC x265]"
    )

    assert parsed.seasons == tuple(range(1, 9))
    assert parsed.kind is NumberingKind.SEASON_PACK
    assert parsed.episode_start is None


def test_single_season_word_still_works():
    parsed = parse_release_title(
        "[Judas] Fairy Tail (2018) (Season 1) [BD 1080p] (Batch)"
    )

    assert parsed.seasons == (1,)
