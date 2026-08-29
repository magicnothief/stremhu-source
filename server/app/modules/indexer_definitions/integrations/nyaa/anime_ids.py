"""
Anime azonosítók feloldása IMDb azonosítóra.

A Stremio / Nuvio anime katalógusai (Anime Kitsu és társai) saját azonosítót
küldenek: `kitsu:50048:8`. Ahhoz, hogy a StremHU meglévő, IMDb-alapú keresési
lánca működjön, ezeket le kell fordítani.

A leképezést a Fribb/anime-lists nyilvános adathalmaza adja, ami a
kitsu / mal / anilist / anidb / simkl azonosítók mellett tartalmazza az
IMDb azonosítót, az évadot és az epizód-eltolást is.

Az adathalmaz ~6 MB, ezért a data könyvtárba mentjük, és csak ritkán frissítjük.
Betöltéskor egy tömör indexet építünk belőle, a nyers JSON nem marad memóriában.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.common.schemas.internal import ImdbInfo, SeriesInfo
from app.modules.indexer_definitions.integrations.nyaa.numbering import SeasonMap

logger = logging.getLogger("NyaaAnimeIds")

ANIME_LIST_URL = (
    "https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-mini.json"
)
_CACHE_FILE_NAME = "nyaa-anime-ids.json"
_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60

_SOURCE_KEYS: dict[str, str] = {
    "kitsu": "kitsu_id",
    "mal": "mal_id",
    "anilist": "anilist_id",
    "anidb": "anidb_id",
    "simkl": "simkl_id",
}


@dataclass(frozen=True)
class AnimeMapping:
    """Egy anime bejegyzés leképezése IMDb-re."""

    imdb_id: str
    season: int | None = None
    episode_offset: int = 0

    @property
    def uses_absolute_numbering(self) -> bool:
        """
        Igaz, ha a bejegyzés a teljes sorozatot fedi (nincs évadjelölés), így a
        kapott epizódszám folytatólagos - évadra kell váltani.
        """
        return self.season is None


def _cache_path() -> Path:
    try:
        from app.config import config

        return Path(config.system_dir) / _CACHE_FILE_NAME
    except Exception:  # pragma: no cover - csak ha a core config nem elérhető
        return Path.cwd() / _CACHE_FILE_NAME


def _first_imdb_id(value: Any) -> str | None:
    if isinstance(value, str):
        return value if value.startswith("tt") else None
    if isinstance(value, list) and value:
        first = value[0]
        return first if isinstance(first, str) and first.startswith("tt") else None
    return None


def _season_and_offset(entry: dict[str, Any]) -> tuple[int | None, int]:
    """
    Évad és epizód-eltolás egyazon forrásból.

    Az adathalmaz forrásonként külön számozást ad, pl.:
        "season": {"tvdb": 2, "tmdb": 1}, "episode_offset": {"tmdb": 28}
    Ez a Frieren 2. évada: TVDB szerint a 2. évad 1. része, TMDB szerint az
    1. évad 29. része. A kettőt keverve (2. évad + 28 eltolás) nem létező
    epizódot kapnánk, ezért mindig ugyanabból a forrásból olvassuk ki mindkettőt.

    A Cinemeta a TVDB-hez közeli számozást használja, ezért az az elsődleges.
    """
    season_raw = entry.get("season")
    offset_raw = entry.get("episode_offset")

    seasons: dict[str, Any] = season_raw if isinstance(season_raw, dict) else {}
    offsets: dict[str, Any] = offset_raw if isinstance(offset_raw, dict) else {}

    def as_int(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    for source in ("tvdb", "tmdb"):
        season = as_int(seasons.get(source))
        if season is None or season <= 0:
            continue
        return season, as_int(offsets.get(source)) or 0

    # Egyszerű, forrás nélküli alakok
    season = as_int(season_raw)
    offset = as_int(offset_raw) or 0

    if season is not None and season > 0:
        return season, offset

    return None, offset


def build_index(entries: list[dict[str, Any]]) -> dict[tuple[str, str], AnimeMapping]:
    """Tömör index a nyers adathalmazból: (forrás, azonosító) -> leképezés."""
    index: dict[tuple[str, str], AnimeMapping] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        imdb_id = _first_imdb_id(entry.get("imdb_id"))
        if not imdb_id:
            continue

        season, episode_offset = _season_and_offset(entry)

        mapping = AnimeMapping(
            imdb_id=imdb_id,
            season=season,
            episode_offset=episode_offset,
        )

        for source, key in _SOURCE_KEYS.items():
            value = entry.get(key)
            if value is None:
                continue
            index.setdefault((source, str(value)), mapping)

    return index


class AnimeIdResolver:
    """Kitsu / MAL / AniList / AniDB / Simkl azonosító -> IMDb + évad/epizód."""

    def __init__(
        self,
        season_map_provider: Any = None,
        client: httpx.AsyncClient | None = None,
    ):
        self._index: dict[tuple[str, str], AnimeMapping] | None = None
        self._lock = asyncio.Lock()
        self._client = client
        self._season_map_provider = season_map_provider

    async def _load_index(self) -> dict[tuple[str, str], AnimeMapping]:
        if self._index is not None:
            return self._index

        async with self._lock:
            if self._index is not None:
                return self._index

            entries = await asyncio.to_thread(self._read_cache)

            if entries is None:
                entries = await self._download()
                if entries is not None:
                    await asyncio.to_thread(self._write_cache, entries)

            self._index = build_index(entries or [])

            if self._index:
                logger.info(
                    "✅ %d anime azonosító leképezés betöltve.", len(self._index)
                )
            else:
                logger.warning(
                    "Nem sikerült betölteni az anime azonosító leképezéseket, "
                    "az anime katalógusok (Kitsu és társai) nem lesznek feloldhatók."
                )

            return self._index

    def _read_cache(self) -> list[dict[str, Any]] | None:
        path = _cache_path()
        try:
            if not path.is_file():
                return None
            if time.time() - path.stat().st_mtime > _CACHE_TTL_SECONDS:
                return None
            with path.open(encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, list) else None
        except Exception:
            logger.warning("Az anime leképezés gyorsítótára nem olvasható: %s", path)
            return None

    def _write_cache(self, entries: list[dict[str, Any]]) -> None:
        path = _cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(entries, handle)
            temporary.replace(path)
        except Exception:
            logger.warning("Az anime leképezés nem menthető: %s", path)

    async def _download(self) -> list[dict[str, Any]] | None:
        client = self._client
        owns_client = client is None

        if client is None:
            client = httpx.AsyncClient(timeout=60.0, follow_redirects=True)

        try:
            response = await client.get(ANIME_LIST_URL)
            if response.status_code != httpx.codes.OK:
                logger.warning(
                    "Az anime leképezés letöltése sikertelen: HTTP %s",
                    response.status_code,
                )
                return None
            data = response.json()
            return data if isinstance(data, list) else None
        except Exception:
            logger.warning("Az anime leképezés letöltése sikertelen.", exc_info=True)
            return None
        finally:
            if owns_client:
                await client.aclose()

    async def lookup(self, source: str, external_id: str) -> AnimeMapping | None:
        index = await self._load_index()
        return index.get((source.lower(), str(external_id)))

    async def resolve(
        self,
        source: str,
        external_id: str,
        episode: int | None = None,
    ) -> ImdbInfo | None:
        """A külső azonosító feloldása IMDb azonosítóra és évad/epizód párra."""
        if source.lower() not in _SOURCE_KEYS:
            return None

        mapping = await self.lookup(source, external_id)
        if mapping is None:
            logger.info(
                "Nincs IMDb leképezés a(z) %s:%s azonosítóhoz.", source, external_id
            )
            return None

        if episode is None:
            return ImdbInfo(imdb_id=mapping.imdb_id)

        series_info = await self._to_series_info(mapping, episode)
        return ImdbInfo(imdb_id=mapping.imdb_id, series_info=series_info)

    async def _to_series_info(
        self,
        mapping: AnimeMapping,
        episode: int,
    ) -> SeriesInfo:
        absolute = episode + mapping.episode_offset

        if not mapping.uses_absolute_numbering:
            return SeriesInfo(season=mapping.season or 1, episode=absolute)

        # A bejegyzés a teljes sorozatot fedi (pl. One Piece), így a kapott
        # sorszám folytatólagos: a sorozat évadszerkezete alapján váltjuk át.
        season_map = await self._season_map(mapping.imdb_id)
        converted = season_map.to_season_episode(absolute) if season_map else None

        if converted is None:
            return SeriesInfo(season=1, episode=absolute)

        return SeriesInfo(season=converted[0], episode=converted[1])

    async def _season_map(self, imdb_id: str) -> SeasonMap | None:
        if self._season_map_provider is None:
            return None
        try:
            return await self._season_map_provider(imdb_id)
        except Exception:
            logger.warning("Nem sikerült lekérni az évadszerkezetet: %s", imdb_id)
            return None
