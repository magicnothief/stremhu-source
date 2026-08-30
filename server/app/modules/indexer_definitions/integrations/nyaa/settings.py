"""
Nyaa provider konfiguráció.

A beállítások kizárólag a provider mappán belül élnek, így a core fájlok
(app/config.py, settings modul, kliens űrlapok) érintetlenek maradnak.

Prioritás (a magasabb felülírja az alacsonyabbat):
  1. Környezeti változók (NYAA_*)
  2. JSON fájl a data könyvtárban (data/system/nyaa.json)
  3. Beépített alapértelmezések
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

logger = logging.getLogger("NyaaSettings")

# A hivatalos domain gyakran cserélődik, ezért több tükröt is végigpróbálunk.
#
# Keresésre egyedül a nyaa.si használható: az RSS-e tartalmazza a tényleges
# letöltési linket (`<link>`), és ő az egyetlen, amelyik a `q` paramétert
# figyelembe is veszi.
#
# A nyaa.one 2026 augusztusa óta a nyaa.media-ra irányít át, az pedig a
# keresőkifejezéstől függetlenül a legfrissebb feltöltések általános listáját
# adja vissza - 200-as kóddal, érvényes RSS-ben. Ez keresésnek használhatatlan,
# és mivel hibát sem jelez, idegen torrentek kerülnének a találatok közé.
# A `parse_rss` ezért a csatorna címéből ellenőrzi, hogy a tükör tényleg a
# keresésre válaszolt-e; ha valamelyik tükör újra működni kezd, a
# `NYAA_MIRRORS` beállítással visszavehető a sorba.
DEFAULT_MIRRORS: tuple[str, ...] = ("https://nyaa.si",)

# A .torrent letöltést más tükrök szolgálják ki, mint a keresést:
#   - nyaa.one / nyaa.media: keresés igen, letöltés 404
#   - nyaa.land: letöltés igen, RSS 403
# A nyaa.si mindkettőt tudja, de kérésenként ~0.5 s és egyszerre csak néhányat
# enged (utána 429), ezért a letöltéseknél a nyaa.land jó kiegészítő.
DEFAULT_DOWNLOAD_MIRRORS: tuple[str, ...] = (
    "https://nyaa.si",
    "https://nyaa.land",
)

# 1_2 = Anime - English-translated. A 1_0 az összes anime alkategóriát jelenti.
DEFAULT_CATEGORIES: tuple[str, ...] = ("1_2",)

_ENV_PREFIX = "NYAA_"
_CONFIG_FILE_NAME = "nyaa.json"


def _split_list(value: str) -> list[str]:
    """Vesszővel, pontosvesszővel vagy sortöréssel elválasztott lista beolvasása."""
    parts = (
        part.strip()
        for chunk in value.replace(";", ",").splitlines()
        for part in chunk.split(",")
    )
    return [part for part in parts if part]


def _as_bool(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return fallback
    return str(value).strip().lower() in {"1", "true", "yes", "on", "igen"}


def _as_int(value: Any, fallback: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return fallback


def _as_float(value: Any, fallback: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return fallback


@dataclass(frozen=True)
class NyaaSettings:
    # --- Kiadói (release group) szűrés ---
    publishers: tuple[str, ...] = ()
    """Előnyben részesített kiadók. Üres lista = nincs kiadói szűrés."""

    publisher_mode: str = "only"
    """'only' = csak a felsorolt kiadók; 'prefer' = mindet visszaadjuk, de a
    felsoroltak kerülnek előre."""

    publisher_badges: bool = True
    """Kiadói badge (pl. '[ToonsHub]') hozzáfűzése a stream attribútumokhoz."""

    episode_matcher: bool = True
    """Bejegyzés a core epizód-illesztő horgára, hogy a folytatólagos
    sorszámozású kiadások a helyes évad/epizód alatt oldódjanak fel."""

    # --- Hálózat ---
    mirrors: tuple[str, ...] = DEFAULT_MIRRORS
    """Keresésre használt tükrök."""

    download_mirrors: tuple[str, ...] = DEFAULT_DOWNLOAD_MIRRORS
    """A .torrent letöltésére használt tükrök, ebben a sorrendben."""

    timeout: float = 12.0
    max_retries: int = 2

    max_concurrent: int = 6
    """Egyidejű HTTP kérések száma a Nyaa felé.

    Ez szabja meg a keresés és a .torrent letöltések párhuzamosságát is.
    A Nyaa nyilvános tracker, de a hirtelen kérésrohamot 429-cel bünteti,
    ezért mértékletes az alapérték."""

    requests_per_second: float = 8.0
    """Kérés/másodperc korlát a Nyaa felé (429 elkerülése)."""

    # --- Keresés ---
    categories: tuple[str, ...] = DEFAULT_CATEGORIES
    min_seeders: int = 1
    max_results: int = 150
    trusted_only: bool = False

    # --- Epizód feloldás ---
    strict_episode_mapping: bool = True
    """Ha igaz, azokat a torrenteket eldobjuk, amelyeket a core StreamFileResolver
    rossz évadhoz/epizódhoz rendelne (tipikusan a 2. évadtól folytatólagos
    sorszámozású kiadások)."""

    # --- Metaadat ---
    enable_anilist: bool = True
    metadata_ttl_seconds: int = 6 * 60 * 60
    cinemeta_url: str = "https://v3-cinemeta.strem.io"
    anilist_url: str = "https://graphql.anilist.co"

    extra_titles: tuple[str, ...] = ()
    """Kézzel megadott extra keresőkifejezések (pl. 'tt1234567=Sousou no Frieren')."""

    _title_overrides: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def title_overrides_for(self, imdb_id: str) -> tuple[str, ...]:
        return self._title_overrides.get(imdb_id, ())

    @property
    def publisher_filter_enabled(self) -> bool:
        return bool(self.publishers) and self.publisher_mode == "only"


def _read_config_file() -> dict[str, Any]:
    """Opcionális JSON konfiguráció beolvasása a data könyvtárból."""
    try:
        from app.config import config

        path = Path(config.system_dir) / _CONFIG_FILE_NAME
    except Exception:  # pragma: no cover - csak ha a core config nem elérhető
        path = Path.cwd() / _CONFIG_FILE_NAME

    try:
        if not path.is_file():
            return {}
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            logger.warning("A %s tartalma nem objektum, figyelmen kívül hagyva.", path)
            return {}
        return data
    except Exception:
        logger.exception("Nem sikerült beolvasni a Nyaa konfigurációt: %s", path)
        return {}


def _read_env() -> dict[str, Any]:
    return {
        key[len(_ENV_PREFIX) :].lower(): value
        for key, value in os.environ.items()
        if key.startswith(_ENV_PREFIX) and value.strip()
    }


def _parse_title_overrides(values: list[str]) -> dict[str, tuple[str, ...]]:
    """'tt123=Cím|Másik cím' alakú bejegyzések feldolgozása."""
    overrides: dict[str, list[str]] = {}
    for entry in values:
        imdb_id, separator, titles = entry.partition("=")
        if not separator:
            continue
        imdb_id = imdb_id.strip()
        parsed = [title.strip() for title in titles.split("|") if title.strip()]
        if imdb_id and parsed:
            overrides.setdefault(imdb_id, []).extend(parsed)
    return {imdb_id: tuple(titles) for imdb_id, titles in overrides.items()}


def load_settings() -> NyaaSettings:
    """Beállítások összeállítása fájlból és környezeti változókból."""
    raw: dict[str, Any] = {}
    raw.update(_read_config_file())
    raw.update(_read_env())

    defaults = NyaaSettings()

    def raw_list(key: str, fallback: tuple[str, ...]) -> tuple[str, ...]:
        value = raw.get(key)
        if value is None:
            return fallback
        if isinstance(value, (list, tuple)):
            items = [str(item).strip() for item in value if str(item).strip()]
        else:
            items = _split_list(str(value))
        return tuple(items) if items else fallback

    publishers = raw_list("publishers", ())
    publisher_mode = str(raw.get("publisher_mode", defaults.publisher_mode)).lower()
    if publisher_mode not in {"only", "prefer"}:
        publisher_mode = defaults.publisher_mode

    extra_titles = raw_list("extra_titles", ())

    return NyaaSettings(
        publishers=publishers,
        publisher_mode=publisher_mode,
        publisher_badges=_as_bool(
            raw.get("publisher_badges"), defaults.publisher_badges
        ),
        episode_matcher=_as_bool(raw.get("episode_matcher"), defaults.episode_matcher),
        mirrors=raw_list("mirrors", defaults.mirrors),
        download_mirrors=raw_list("download_mirrors", defaults.download_mirrors),
        timeout=_as_float(raw.get("timeout"), defaults.timeout),
        max_retries=_as_int(raw.get("max_retries"), defaults.max_retries),
        max_concurrent=max(
            1, _as_int(raw.get("max_concurrent"), defaults.max_concurrent)
        ),
        requests_per_second=max(
            0.5, _as_float(raw.get("requests_per_second"), defaults.requests_per_second)
        ),
        categories=raw_list("categories", defaults.categories),
        min_seeders=_as_int(raw.get("min_seeders"), defaults.min_seeders),
        max_results=_as_int(raw.get("max_results"), defaults.max_results),
        trusted_only=_as_bool(raw.get("trusted_only"), defaults.trusted_only),
        strict_episode_mapping=_as_bool(
            raw.get("strict_episode_mapping"), defaults.strict_episode_mapping
        ),
        enable_anilist=_as_bool(raw.get("enable_anilist"), defaults.enable_anilist),
        metadata_ttl_seconds=_as_int(
            raw.get("metadata_ttl_seconds"), defaults.metadata_ttl_seconds
        ),
        cinemeta_url=str(raw.get("cinemeta_url", defaults.cinemeta_url)).rstrip("/"),
        anilist_url=str(raw.get("anilist_url", defaults.anilist_url)),
        extra_titles=extra_titles,
        _title_overrides=_parse_title_overrides(list(extra_titles)),
    )


_settings: NyaaSettings | None = None


def get_settings() -> NyaaSettings:
    """Cache-elt beállítások. A `reload_settings()` üríti a cache-t."""
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def reload_settings() -> NyaaSettings:
    global _settings
    _settings = load_settings()
    return _settings


def override_settings(**changes: Any) -> NyaaSettings:
    """Teszteléshez: az aktuális beállítások felülírása."""
    global _settings
    _settings = replace(get_settings(), **changes)
    return _settings
