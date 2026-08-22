"""Címnormalizálás, hasonlóság és keresőkifejezés-építés tesztjei."""

import pytest

from app.modules.indexer_definitions.integrations.nyaa.titles import (
    build_search_queries,
    matches_any,
    normalize_title,
    similarity,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Frieren: Beyond Journey's End", "frieren beyond journey s end"),
        ("SPY×FAMILY", "spyxfamily"),
        ("Kaguya-sama: Love is War", "kaguya sama love is war"),
        ("", ""),
    ],
)
def test_normalize_title(value, expected):
    assert normalize_title(value) == expected


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Sousou no Frieren", "Sousou no Frieren"),
        ("DAN DA DAN", "Dandadan"),
        ("SPY x FAMILY", "SPY×FAMILY"),
        ("Sousou no Frieren 2nd Season", "Sousou no Frieren"),
        ("Frieren Beyond Journeys End", "Frieren: Beyond Journey's End"),
        # A kiadás címét gyakran az epizód címe követi
        ("DAN DA DAN Hey its a Kaiju", "Dandadan"),
    ],
)
def test_similar_titles_match(left, right):
    assert similarity(left, right) >= 0.85


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Sousou no Frieren", "Jujutsu Kaisen"),
        ("One Piece", "Steins;Gate"),
        ("Bleach", "Naruto Shippuden"),
    ],
)
def test_different_titles_do_not_match(left, right):
    assert similarity(left, right) < 0.85


def test_matches_any_requires_known_titles():
    assert matches_any(("Sousou no Frieren",), ()) is False
    assert matches_any(("Sousou no Frieren",), ("Sousou no Frieren 2nd Season",))


def test_matches_any_checks_every_candidate():
    """A kiadás alternatív címe is egyezhet az ismert címek bármelyikével."""
    assert matches_any(
        ("Sousou no Frieren", "Frieren: Beyond Journey's End"),
        ("Frieren Beyond Journeys End",),
    )


def test_build_search_queries_adds_shortened_variant():
    queries = build_search_queries(("Frieren: Beyond Journey's End",))

    assert "frieren beyond journeys end" in queries
    assert "frieren beyond journeys" in queries


def test_build_search_queries_deduplicates_and_caps():
    queries = build_search_queries(
        (
            "Sousou no Frieren",
            "Sousou no Frieren",
            "Frieren: Beyond Journey's End",
            "葬送のフリーレン",
            "Frieren at the Funeral",
            "Egy hatodik cím",
        )
    )

    assert len(queries) <= 4
    assert len(set(queries)) == len(queries)


def test_build_search_queries_handles_empty_input():
    assert build_search_queries(()) == ()
    assert build_search_queries(("", "   ")) == ()
