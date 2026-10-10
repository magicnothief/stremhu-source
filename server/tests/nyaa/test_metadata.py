"""
A metaadat-feloldás tesztjei: bemutató dátumok és AniList találatválasztás.

Mindkettő ugyanazt a kérdést válaszolja meg: az azonos című, de eltérő
évjáratú sorozatok közül melyikről van szó. A "Devil May Cry" (2007) és a
"Devil May Cry" (2025) címe szóról szóra egyezik, ezért a cím önmagában nem
elég - az évjárat és a bemutató dátuma dönt.
"""

from datetime import datetime, timezone

import pytest

from app.modules.indexer_definitions.integrations.nyaa.metadata import (
    AirDates,
    _best_anilist_entry,
    _parse_air_date,
)

DMC_2025_META = {
    "name": "Devil May Cry",
    "type": "series",
    "released": "2025-04-03T00:00:00.000Z",
    "videos": [
        {"season": 1, "number": 1, "released": "2025-04-03T11:00:00.000Z"},
        {"season": 1, "number": 2, "released": "2025-04-03T11:00:00.000Z"},
        {"season": 2, "number": 1, "released": "2026-04-03T11:00:00.000Z"},
    ],
}


# ──────────────────────────────────────────────
# _parse_air_date
# ──────────────────────────────────────────────


def test_parse_air_date_handles_the_zulu_suffix():
    assert _parse_air_date("2025-04-03T11:00:00.000Z") == datetime(
        2025, 4, 3, 11, 0, tzinfo=timezone.utc
    )


def test_parse_air_date_assumes_utc_without_a_zone():
    assert _parse_air_date("2025-04-03") == datetime(
        2025, 4, 3, 0, 0, tzinfo=timezone.utc
    )


@pytest.mark.parametrize("value", ["", None, "nem dátum"])
def test_parse_air_date_returns_none_for_unusable_input(value):
    assert _parse_air_date(value) is None


# ──────────────────────────────────────────────
# AirDates
# ──────────────────────────────────────────────


def test_air_dates_are_built_per_episode():
    dates = AirDates.from_meta(DMC_2025_META)

    assert dates.earliest_for(1, 1) == datetime(2025, 4, 3, 11, 0, tzinfo=timezone.utc)
    assert dates.earliest_for(2, 1) == datetime(2026, 4, 3, 11, 0, tzinfo=timezone.utc)


def test_unknown_episode_falls_back_to_the_series_start():
    dates = AirDates.from_meta(DMC_2025_META)

    assert dates.earliest_for(9, 9) == datetime(2025, 4, 3, 0, 0, tzinfo=timezone.utc)


def test_series_start_falls_back_to_the_earliest_episode():
    dates = AirDates.from_meta(
        {"videos": [{"season": 1, "number": 2, "released": "2025-04-10T00:00:00Z"}]}
    )

    assert dates.series_start == datetime(2025, 4, 10, tzinfo=timezone.utc)


def test_earliest_duplicate_wins():
    """Ugyanarra az epizódra több bejegyzés is jöhet; a szűrés ne legyen szigorúbb."""
    dates = AirDates.from_meta(
        {
            "videos": [
                {"season": 1, "number": 1, "released": "2025-04-10T00:00:00Z"},
                {"season": 1, "number": 1, "released": "2025-04-03T00:00:00Z"},
            ]
        }
    )

    assert dates.earliest_for(1, 1) == datetime(2025, 4, 3, tzinfo=timezone.utc)


def test_specials_and_broken_rows_are_skipped():
    dates = AirDates.from_meta(
        {
            "videos": [
                {"season": 0, "number": 1, "released": "2025-01-01T00:00:00Z"},
                {"season": 1, "number": None, "released": "2025-01-01T00:00:00Z"},
                {"season": 1, "number": 1, "released": "nem dátum"},
                "nem is szótár",
            ]
        }
    )

    assert dates.episodes == {}
    assert dates.series_start is None


def test_empty_meta_yields_no_dates():
    dates = AirDates.from_meta(None)

    assert dates.earliest_for(1, 1) is None


def test_first_aired_is_used_when_released_is_missing():
    dates = AirDates.from_meta(
        {"videos": [{"season": 1, "number": 1, "firstAired": "2025-04-03T00:00:00Z"}]}
    )

    assert dates.earliest_for(1, 1) == datetime(2025, 4, 3, tzinfo=timezone.utc)


# ──────────────────────────────────────────────
# AniList találatválasztás
# ──────────────────────────────────────────────

DMC_ENTRIES = [
    {
        "title": {"romaji": "Devil May Cry", "english": "Devil May Cry"},
        "synonyms": [],
        "format": "TV",
        "seasonYear": 2007,
    },
    {
        "title": {"romaji": "Devil May Cry", "english": "Devil May Cry"},
        "synonyms": [],
        "format": "ONA",
        "seasonYear": 2025,
    },
]


def test_matching_year_beats_the_tv_bonus():
    """
    Azonos címnél a formátum döntene - a 2025-ös Netflix sorozat viszont ONA,
    a 2007-es pedig TV, így a TV előny a rossz bejegyzést hozná ki.
    """
    best = _best_anilist_entry(DMC_ENTRIES, "Devil May Cry", 2025)

    assert best is not None
    assert best["seasonYear"] == 2025


def test_the_other_year_selects_the_other_entry():
    best = _best_anilist_entry(DMC_ENTRIES, "Devil May Cry", 2007)

    assert best is not None
    assert best["seasonYear"] == 2007


def test_without_a_year_the_tv_format_still_wins():
    best = _best_anilist_entry(DMC_ENTRIES, "Devil May Cry")

    assert best is not None
    assert best["format"] == "TV"


def test_a_year_off_by_one_still_matches():
    """Az évadok átnyúlnak a naptári éven, ezért egy év eltérést megengedünk."""
    best = _best_anilist_entry(DMC_ENTRIES, "Devil May Cry", 2026)

    assert best is not None
    assert best["seasonYear"] == 2025


def test_the_year_does_not_rescue_an_unrelated_title():
    best = _best_anilist_entry(
        [
            {
                "title": {"romaji": "Teljesen más cím", "english": None},
                "synonyms": [],
                "format": "TV",
                "seasonYear": 2025,
            }
        ],
        "Devil May Cry",
        2025,
    )

    assert best is None


def test_series_start_years_map_to_their_ordinals():
    """
    A kiadók évszámmal is jelölik, melyik sorozatról van szó. Az évet a
    sorozat első részének bemutatójából tudjuk.
    """
    from app.modules.indexer_definitions.integrations.nyaa.metadata import AnimeMetadata
    from app.modules.indexer_definitions.integrations.nyaa.numbering import (
        SeasonMap,
        SeriesOffsets,
    )

    meta = {
        "videos": [
            {"season": 1, "number": 1, "released": "2009-10-11T00:00:00.000Z"},
            {"season": 5, "number": 1, "released": "2014-04-04T00:00:00.000Z"},
            {"season": 8, "number": 1, "released": "2018-10-06T00:00:00.000Z"},
        ]
    }
    metadata = AnimeMetadata(
        imdb_id="tt1528406",
        titles=("Fairy Tail",),
        season_map=SeasonMap(
            counts=(
                (1, 48),
                (2, 48),
                (3, 54),
                (4, 25),
                (5, 51),
                (6, 39),
                (7, 12),
                (8, 51),
            )
        ),
        air_dates=AirDates.from_meta(meta),
    )

    years = metadata.series_start_years(SeriesOffsets(offsets=(0, 175, 277)))

    assert years == {2009: 1, 2014: 2, 2018: 3}
