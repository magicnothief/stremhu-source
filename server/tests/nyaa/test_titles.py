"""Címnormalizálás, hasonlóság és keresőkifejezés-építés tesztjei."""

import pytest

from app.modules.indexer_definitions.integrations.nyaa.titles import (
    build_search_queries,
    has_season_marker,
    main_title,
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


# ──────────────────────────────────────────────
# Főcím és évadjelölés
# ──────────────────────────────────────────────

LONG_TITLE = (
    "Saijo no Osewa: Takane no Hanadarake na Meimonkou de, Gakuin Ichi no "
    "Ojou-sama (Seikatsu Nouryoku Kaimu) wo Kagenagara Osewa suru Koto ni "
    "Narimashita"
)


def test_main_title_drops_a_long_subtitle():
    """A light novel adaptációk alcímét egyetlen Nyaa kiadás sem írja ki."""
    assert main_title(LONG_TITLE) == "Saijo no Osewa"
    assert (
        main_title(
            "Rich Girl Caretaker: I'm Secretly the Caregiver of the Most "
            "Popular Girl in This Rich Kid School"
        )
        == "Rich Girl Caretaker"
    )


@pytest.mark.parametrize(
    "title",
    [
        # A főcím önmagában nem elég beszédes
        "Frieren: Beyond Journey's End",
        "Kaguya-sama: Love is War",
        # Szóköz nélküli kettőspont: nem alcím-határ
        "Re:Zero kara Hajimeru Isekai Seikatsu",
        # Nincs kettőspont, a hossz önmagában nem ok a vágásra
        "That Time I Got Reincarnated as a Slime",
        "Sousou no Frieren",
        "",
    ],
)
def test_main_title_keeps_titles_that_are_unsafe_to_cut(title):
    assert main_title(title) == title


def test_main_title_keeps_short_titles_with_a_subtitle():
    """A teljes cím nem érdemben hosszabb a főcímnél, ezért marad."""
    assert main_title("Rich Girl Caretaker: A Story") == "Rich Girl Caretaker: A Story"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Sousou no Frieren 2nd Season", True),
        ("Hell Mode Season 2", True),
        ("Sousou no Frieren", False),
        ("", False),
    ],
)
def test_has_season_marker(title, expected):
    assert has_season_marker(title) is expected


def test_build_search_queries_uses_the_main_title():
    """A teljes címre keresve a Nyaa nulla találatot ad, a főcímre nem."""
    queries = build_search_queries((LONG_TITLE,))

    assert queries[0] == "saijo no osewa"
