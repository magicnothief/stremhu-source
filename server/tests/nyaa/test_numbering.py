"""Folytatólagos sorszámozás és csomagok feloldásának tesztjei."""

import pytest

from app.modules.indexer_definitions.integrations.nyaa.numbering import (
    SeasonMap,
    resolve_episode_mapping,
)
from app.modules.indexer_definitions.integrations.nyaa.parser import (
    parse_release_title,
)

# Frieren: 1. évad 28 rész, 2. évad 10 rész
FRIEREN = SeasonMap(counts=((1, 28), (2, 10)))
# Rövid, három évados sorozat
THREE_SEASONS = SeasonMap(counts=((1, 12), (2, 12), (3, 12)))


def test_season_map_from_cinemeta_videos():
    videos = [
        {"season": 0, "number": 1},  # special: nem számít bele
        {"season": 1, "number": 1},
        {"season": 1, "number": 12},
        {"season": 2, "number": 5},
        {"season": 2, "number": "nem szám"},
    ]
    season_map = SeasonMap.from_videos(videos)
    assert season_map.counts == ((1, 12), (2, 5))
    assert season_map.total_episodes == 17
    assert season_map.seasons == (1, 2)


def test_season_map_handles_missing_input():
    assert SeasonMap.from_videos(None).is_empty
    assert SeasonMap.from_videos([]).is_empty


@pytest.mark.parametrize(
    ("absolute", "expected"),
    [
        (1, (1, 1)),
        (28, (1, 28)),
        (29, (2, 1)),
        (38, (2, 10)),
        (39, None),
        (0, None),
    ],
)
def test_absolute_to_season_episode(absolute, expected):
    assert FRIEREN.to_season_episode(absolute) == expected


@pytest.mark.parametrize(
    ("season", "episode", "expected"),
    [
        (1, 1, 1),
        (1, 28, 28),
        (2, 1, 29),
        (2, 10, 38),
        (2, 11, None),
        (3, 1, None),
    ],
)
def test_season_episode_to_absolute(season, episode, expected):
    assert FRIEREN.to_absolute(season, episode) == expected


def test_empty_season_map_assumes_first_season():
    """Metaadat nélkül az 1. évadot feltételezzük."""
    empty = SeasonMap()
    assert empty.to_season_episode(7) == (1, 7)
    assert empty.to_absolute(1, 7) == 7
    assert empty.to_absolute(2, 7) is None


def test_absolute_single_episode_maps_to_second_season():
    parsed = parse_release_title("[SubsPlease] Sousou no Frieren - 33 (1080p).mkv")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.numbering_was_absolute is True
    assert mapping.single_episode == (2, 5)
    assert mapping.absolute_episodes == (33,)


def test_absolute_episode_inside_first_season():
    parsed = parse_release_title("[SubsPlease] Sousou no Frieren - 12 (1080p).mkv")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.single_episode == (1, 12)


def test_standard_numbering_is_kept_as_is():
    parsed = parse_release_title("[ToonsHub] Sousou no Frieren S02E05 1080p WEB-DL")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.single_episode == (2, 5)
    assert mapping.absolute_episodes == (33,)
    assert mapping.numbering_was_absolute is False


def test_season_marker_with_absolute_numbering_is_corrected():
    """Egyes kiadók évadot jelölnek, de folytatólagos sorszámot használnak."""
    parsed = parse_release_title("[Group] Sousou no Frieren S02 - 33 (1080p).mkv")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.single_episode == (2, 5)
    assert mapping.numbering_was_absolute is True


def test_long_absolute_numbering():
    parsed = parse_release_title("[SubsPlease] One Piece - 1173 (1080p).mkv")
    one_piece = SeasonMap(counts=tuple((season, 100) for season in range(1, 13)))
    mapping = resolve_episode_mapping(parsed, one_piece)

    assert mapping.single_episode == (12, 73)


def test_batch_range_within_declared_season():
    parsed = parse_release_title("[SubsPlease] Sousou no Frieren S2 (01-10) [Batch]")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.is_pack is True
    assert mapping.season == 2
    assert mapping.episodes == tuple(range(1, 11))
    assert mapping.covers(2, 7) is True
    assert mapping.covers(1, 7) is False


def test_batch_range_with_absolute_numbering():
    """A 29-38 tartomány a 2. évad 1-10. része."""
    parsed = parse_release_title("[Group] Sousou no Frieren (29-38) [Batch]")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.season == 2
    assert mapping.episodes == tuple(range(1, 11))
    assert mapping.absolute_episodes == tuple(range(29, 39))


def test_batch_range_spanning_multiple_seasons_is_not_pinned():
    parsed = parse_release_title("[Group] Sousou no Frieren (20-35) [Batch]")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.season is None
    assert mapping.seasons == (1, 2)


def test_season_pack_expands_to_full_season():
    parsed = parse_release_title("[Ironclad] Sousou no Frieren - S02 [WEB.1080p.AV1]")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.is_pack is True
    assert mapping.season == 2
    assert mapping.episodes == tuple(range(1, 11))


def test_complete_pack_covers_every_season():
    parsed = parse_release_title("[Group] Some Show Complete [Batch][1080p]")
    mapping = resolve_episode_mapping(parsed, THREE_SEASONS)

    assert mapping.is_pack is True
    assert mapping.seasons == (1, 2, 3)
    assert mapping.absolute_episodes == tuple(range(1, 37))


def test_mapping_without_metadata_falls_back_to_first_season():
    parsed = parse_release_title("[SubsPlease] Unknown Show - 07 (1080p).mkv")
    mapping = resolve_episode_mapping(parsed, None)

    assert mapping.single_episode == (1, 7)


def test_out_of_range_absolute_is_not_confident():
    parsed = parse_release_title("[Group] Sousou no Frieren - 500 (1080p).mkv")
    mapping = resolve_episode_mapping(parsed, FRIEREN)

    assert mapping.single_episode is None
    assert mapping.confident is False
