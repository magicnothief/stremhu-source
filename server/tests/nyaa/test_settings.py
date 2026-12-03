"""A provider konfigurációs rétegének tesztjei."""

import json

import pytest

from app.modules.indexer_definitions.integrations.nyaa import settings as nyaa_settings
from app.modules.indexer_definitions.integrations.nyaa.settings import (
    DEFAULT_MIRRORS,
    load_settings,
)


@pytest.fixture
def clean_env(monkeypatch):
    for key in list(nyaa_settings.os.environ):
        if key.startswith("NYAA_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(nyaa_settings, "_read_config_file", dict)
    return monkeypatch


def test_defaults(clean_env):
    settings = load_settings()

    assert settings.publishers == ()
    assert settings.publisher_filter_enabled is False
    assert settings.mirrors == DEFAULT_MIRRORS
    assert settings.strict_episode_mapping is True
    assert settings.publisher_badges is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ToonsHub", ("ToonsHub",)),
        ("ToonsHub,SubsPlease", ("ToonsHub", "SubsPlease")),
        ("ToonsHub, SubsPlease , Erai-raws", ("ToonsHub", "SubsPlease", "Erai-raws")),
        ("ToonsHub;SubsPlease", ("ToonsHub", "SubsPlease")),
        ("ToonsHub,,SubsPlease,", ("ToonsHub", "SubsPlease")),
    ],
)
def test_publishers_are_comma_separated(clean_env, value, expected):
    clean_env.setenv("NYAA_PUBLISHERS", value)
    assert load_settings().publishers == expected


def test_publisher_filter_enabled_in_only_mode(clean_env):
    clean_env.setenv("NYAA_PUBLISHERS", "ToonsHub")
    assert load_settings().publisher_filter_enabled is True

    clean_env.setenv("NYAA_PUBLISHER_MODE", "prefer")
    assert load_settings().publisher_filter_enabled is False


def test_invalid_publisher_mode_falls_back_to_default(clean_env):
    clean_env.setenv("NYAA_PUBLISHER_MODE", "valami-más")
    assert load_settings().publisher_mode == "only"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("1", True), ("igen", True), ("false", False), ("0", False)],
)
def test_boolean_settings(clean_env, value, expected):
    clean_env.setenv("NYAA_STRICT_EPISODE_MAPPING", value)
    assert load_settings().strict_episode_mapping is expected


def test_numeric_settings(clean_env):
    clean_env.setenv("NYAA_MIN_SEEDERS", "5")
    clean_env.setenv("NYAA_TIMEOUT", "7.5")
    clean_env.setenv("NYAA_MAX_RESULTS", "20")

    settings = load_settings()
    assert settings.min_seeders == 5
    assert settings.timeout == 7.5
    assert settings.max_results == 20


def test_invalid_numeric_setting_falls_back(clean_env):
    clean_env.setenv("NYAA_MIN_SEEDERS", "nem szám")
    assert load_settings().min_seeders == 1


def test_mirrors_can_be_overridden(clean_env):
    clean_env.setenv("NYAA_MIRRORS", "https://a.test,https://b.test")
    assert load_settings().mirrors == ("https://a.test", "https://b.test")


def test_config_file_is_used(clean_env):
    clean_env.setattr(
        nyaa_settings,
        "_read_config_file",
        lambda: {"publishers": ["ToonsHub", "Yameii"], "min_seeders": 3},
    )

    settings = load_settings()
    assert settings.publishers == ("ToonsHub", "Yameii")
    assert settings.min_seeders == 3


def test_environment_overrides_config_file(clean_env):
    clean_env.setattr(
        nyaa_settings, "_read_config_file", lambda: {"publishers": ["FájlbólJövő"]}
    )
    clean_env.setenv("NYAA_PUBLISHERS", "KörnyezetbőlJövő")

    assert load_settings().publishers == ("KörnyezetbőlJövő",)


def test_broken_config_file_does_not_raise(clean_env, tmp_path, monkeypatch):
    broken = tmp_path / "nyaa.json"
    broken.write_text("{ ez nem json", encoding="utf-8")

    class _Config:
        system_dir = tmp_path

    monkeypatch.setattr(
        nyaa_settings, "_read_config_file", nyaa_settings._read_config_file
    )
    monkeypatch.setitem(
        __import__("sys").modules, "app.config", type("M", (), {"config": _Config})
    )

    assert nyaa_settings._read_config_file() == {}


def test_config_file_is_read_from_disk(tmp_path, monkeypatch):
    payload = {"publishers": ["ToonsHub"], "trusted_only": True}
    (tmp_path / "nyaa.json").write_text(json.dumps(payload), encoding="utf-8")

    class _Config:
        system_dir = tmp_path

    monkeypatch.setitem(
        __import__("sys").modules, "app.config", type("M", (), {"config": _Config})
    )

    assert nyaa_settings._read_config_file() == payload


def test_title_overrides(clean_env):
    clean_env.setenv(
        "NYAA_EXTRA_TITLES", "tt123=Sousou no Frieren|Frieren,tt456=One Piece"
    )
    settings = load_settings()

    assert settings.title_overrides_for("tt123") == ("Sousou no Frieren", "Frieren")
    assert settings.title_overrides_for("tt456") == ("One Piece",)
    assert settings.title_overrides_for("tt999") == ()
