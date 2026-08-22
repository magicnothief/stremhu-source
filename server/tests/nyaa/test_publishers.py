"""Kiadói szűrés és badge regisztráció tesztjei."""

import re

import pytest

from app.modules.indexer_definitions.integrations.nyaa.attributes import (
    resolve_attribute_ids,
)
from app.modules.indexer_definitions.integrations.nyaa.parser import (
    parse_release_title,
)
from app.modules.indexer_definitions.integrations.nyaa.publishers import (
    PUBLISHER_PREFERENCE_ID,
    PublisherPolicy,
    normalize_publisher,
    publisher_attribute_id,
    publisher_badge,
    publisher_pattern,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ToonsHub", "toonshub"),
        ("toonshub", "toonshub"),
        ("Erai-raws", "erairaws"),
        ("erai raws", "erairaws"),
        ("[SubsPlease]", "subsplease"),
        ("Anime Time", "animetime"),
        ("A&C", "ac"),
        (None, ""),
        ("", ""),
    ],
)
def test_normalize_publisher(value, expected):
    assert normalize_publisher(value) == expected


def test_publisher_badge_format():
    assert publisher_badge("ToonsHub") == "[ToonsHub]"
    assert publisher_badge("[ToonsHub]") == "[ToonsHub]"
    assert publisher_badge("") is None


def test_policy_without_configuration_allows_everything():
    policy = PublisherPolicy()
    assert policy.enabled is False
    assert policy.allows("BármelyikKiadó") is True
    assert policy.allows(None) is True


def test_policy_only_mode_filters_strictly():
    policy = PublisherPolicy(publishers=("ToonsHub", "SubsPlease"), mode="only")

    assert policy.allows("ToonsHub") is True
    assert policy.allows("subsplease") is True  # kis/nagybetű nem számít
    assert policy.allows("Erai-raws") is False
    assert policy.allows(None) is False


def test_policy_prefer_mode_keeps_everything_but_ranks():
    policy = PublisherPolicy(publishers=("ToonsHub", "SubsPlease"), mode="prefer")

    assert policy.allows("Erai-raws") is True
    assert policy.rank("ToonsHub") == 0
    assert policy.rank("SubsPlease") == 1
    assert policy.rank("Erai-raws") > 1


def test_policy_canonical_name_uses_configured_spelling():
    policy = PublisherPolicy(publishers=("ToonsHub",))
    assert policy.canonical_name("toonshub") == "ToonsHub"


@pytest.mark.parametrize(
    ("publisher", "torrent_name"),
    [
        ("ToonsHub", "[ToonsHub] SPY x FAMILY S03E13 1080p CR WEB-DL"),
        ("Erai-raws", "[Erai-raws] One Piece - 1174 [480p CR WEB-DL]"),
        ("Anime Time", "[Anime Time] Naruto Shippuden Complete [Batch]"),
        ("VARYG", "Jujutsu Kaisen S03E12 1080p NF WEB-DL AAC2.0 H 264-VARYG"),
    ],
)
def test_publisher_pattern_matches_torrent_name(publisher, torrent_name):
    pattern = re.compile(publisher_pattern(publisher), re.IGNORECASE)
    assert pattern.search(torrent_name)


def test_publisher_pattern_does_not_match_other_groups():
    pattern = re.compile(publisher_pattern("ToonsHub"), re.IGNORECASE)
    assert not pattern.search("[SubsPlease] One Piece - 1173 (1080p)")


def test_attribute_ids_include_publisher_badge():
    parsed = parse_release_title(
        "[ToonsHub] SPY x FAMILY S03E13 1080p CR WEB-DL DUAL AAC2.0 H.264"
    )
    attribute_ids = resolve_attribute_ids(parsed)

    assert publisher_attribute_id("ToonsHub") in attribute_ids
    assert "1080p" in attribute_ids
    assert "web-dl" in attribute_ids


def test_attribute_ids_can_omit_publisher_badge():
    parsed = parse_release_title("[ToonsHub] SPY x FAMILY S03E13 1080p WEB-DL")
    attribute_ids = resolve_attribute_ids(parsed, publisher_badges_enabled=False)

    assert publisher_attribute_id("ToonsHub") not in attribute_ids
    assert "1080p" in attribute_ids


def test_badge_registration_is_visible_to_core_parser(registered_publishers):
    """
    A regisztrált kiadó megjelenik a core `parse_torrent_name()` eredményében,
    így a stream attribútumai között badge-ként látszik.
    """
    from app.modules.media_attributes.parser import parse_torrent_name
    from app.modules.media_attributes.utils import resolve_attribute_ids as core_resolve

    registered_publishers("ToonsHub", "SubsPlease")

    attributes = parse_torrent_name(
        "[ToonsHub] SPY x FAMILY S03E13 1080p CR WEB-DL DUAL AAC2.0 H.264"
    )
    publisher_attributes = [
        attribute
        for attribute in attributes
        if attribute.preference_id == PUBLISHER_PREFERENCE_ID
    ]

    assert len(publisher_attributes) == 1
    assert publisher_attributes[0].id == publisher_attribute_id("ToonsHub")
    assert publisher_attributes[0].short_name == "[ToonsHub]"

    # A providertől érkező attribútum azonosító is feloldható
    resolved = core_resolve([publisher_attribute_id("ToonsHub")])
    assert [attribute.id for attribute in resolved] == [
        publisher_attribute_id("ToonsHub")
    ]


def test_badge_registration_is_idempotent(registered_publishers):
    from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES

    registered_publishers("ToonsHub")
    first = [
        attribute.id
        for attribute in DEFAULT_ATTRIBUTES
        if attribute.preference_id == PUBLISHER_PREFERENCE_ID
    ]

    registered_publishers("ToonsHub")
    second = [
        attribute.id
        for attribute in DEFAULT_ATTRIBUTES
        if attribute.preference_id == PUBLISHER_PREFERENCE_ID
    ]

    assert first == second == [publisher_attribute_id("ToonsHub")]


def test_badge_registration_replaces_previous_publishers(registered_publishers):
    from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES

    registered_publishers("ToonsHub")
    registered_publishers("SubsPlease")

    remaining = [
        attribute.id
        for attribute in DEFAULT_ATTRIBUTES
        if attribute.preference_id == PUBLISHER_PREFERENCE_ID
    ]
    assert remaining == [publisher_attribute_id("SubsPlease")]


def test_registration_cleanup_restores_core_seeds(registered_publishers):
    """A fixture leállítása után a core seed lista változatlan."""
    from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES

    before = len(DEFAULT_ATTRIBUTES)
    registered_publishers("ToonsHub", "SubsPlease", "Erai-raws")
    assert len(DEFAULT_ATTRIBUTES) == before + 3
