"""
Metaadat feloldás: IMDb azonosító -> kereshető anime címek + évadszerkezet.

A Nyaa nem ismeri az IMDb azonosítókat, a torrentek címre kereshetők.
Ezért két forrást használunk:

- Cinemeta (a Stremio hivatalos katalógusa): angol cím és az évadonkénti
  epizódlista, amiből a folytatólagos sorszámozás átváltható.
- AniList (opcionális): romaji / natív cím és szinonimák, mert a Nyaa
  kiadások túlnyomó része romaji címet használ ("Sousou no Frieren").

Mindkét forrás hibája esetén a provider nem áll le: kevesebb címmel, vagy
üres találatlistával tér vissza.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.modules.indexer_definitions.integrations.nyaa.episode_matcher import (
    remember_season_map,
)
from app.modules.indexer_definitions.integrations.nyaa.numbering import SeasonMap
from app.modules.indexer_definitions.integrations.nyaa.settings import NyaaSettings
from app.modules.indexer_definitions.integrations.nyaa.titles import (
    normalize_title,
    similarity,
)

logger = logging.getLogger("NyaaMetadata")

_MAX_TITLES = 6

_ANILIST_QUERY = """
query ($search: String) {
  Page(perPage: 5) {
    media(search: $search, type: ANIME) {
      title { romaji english native }
      synonyms
      format
      seasonYear
    }
  }
}
"""


@dataclass(frozen=True)
class AnimeMetadata:
    """Egy IMDb azonosítóhoz tartozó kereshető címek és évadszerkezet."""

    imdb_id: str
    titles: tuple[str, ...] = ()
    season_map: SeasonMap = field(default_factory=SeasonMap)
    kind: str = "unknown"
    year: int | None = None

    @property
    def is_usable(self) -> bool:
        return bool(self.titles)


def _unique_titles(titles: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for title in titles:
        cleaned = (title or "").strip()
        if not cleaned:
            continue
        key = normalize_title(cleaned)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return tuple(result)


def _is_searchable(title: str) -> bool:
    """A Nyaa keresője latin betűs és japán címekkel működik jól."""
    if not title or len(title) < 2:
        return False
    latin = sum(1 for char in title if char.isascii())
    return latin / len(title) > 0.6 or _has_japanese(title)


def _has_japanese(title: str) -> bool:
    return any("぀" <= char <= "ヿ" or "一" <= char <= "鿿" for char in title)


class MetadataResolver:
    """Cinemeta + AniList lekérdezés TTL cache-sel."""

    def __init__(
        self,
        settings: NyaaSettings,
        client: httpx.AsyncClient | None = None,
    ):
        self._settings = settings
        self._client = client
        self._owns_client = client is None
        self._cache: dict[str, tuple[float, AnimeMetadata]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._settings.timeout,
                follow_redirects=True,
                headers={"Accept": "application/json"},
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def resolve(self, imdb_id: str) -> AnimeMetadata:
        cached = self._cache.get(imdb_id)
        now = time.monotonic()
        if cached and now - cached[0] < self._settings.metadata_ttl_seconds:
            return cached[1]

        lock = self._locks.setdefault(imdb_id, asyncio.Lock())
        async with lock:
            # A várakozás alatt egy másik kérés már feltölthette a cache-t
            cached = self._cache.get(imdb_id)
            if cached and time.monotonic() - cached[0] < (
                self._settings.metadata_ttl_seconds
            ):
                return cached[1]

            metadata = await self._resolve_uncached(imdb_id)
            self._cache[imdb_id] = (time.monotonic(), metadata)

            # Az évadszerkezetet a core epizód-illesztő szinkron módon kéri le,
            # ezért egy modulszintű gyorsítótárban is eltesszük.
            remember_season_map(imdb_id, metadata.season_map)

            return metadata

    async def _resolve_uncached(self, imdb_id: str) -> AnimeMetadata:
        overrides = self._settings.title_overrides_for(imdb_id)

        cinemeta = await self._fetch_cinemeta(imdb_id)

        titles: list[str] = list(overrides)
        season_map = SeasonMap()
        kind = "unknown"
        year: int | None = None

        if cinemeta:
            kind = str(cinemeta.get("type") or "unknown")
            titles.append(str(cinemeta.get("name") or ""))
            season_map = SeasonMap.from_videos(cinemeta.get("videos"))
            year = _parse_year(cinemeta.get("year") or cinemeta.get("releaseInfo"))

        if self._settings.enable_anilist and titles:
            titles.extend(await self._fetch_anilist_titles(titles[0]))

        searchable = tuple(
            title for title in _unique_titles(titles) if _is_searchable(title)
        )

        if not searchable:
            logger.warning(
                "Nem sikerült címet feloldani a(z) %s azonosítóhoz, "
                "a Nyaa keresés kimarad.",
                imdb_id,
            )

        return AnimeMetadata(
            imdb_id=imdb_id,
            titles=searchable[:_MAX_TITLES],
            season_map=season_map,
            kind=kind,
            year=year,
        )

    async def _fetch_cinemeta(self, imdb_id: str) -> dict[str, Any] | None:
        client = await self._get_client()
        base = self._settings.cinemeta_url

        for media_type in ("series", "movie"):
            url = f"{base}/meta/{media_type}/{imdb_id}.json"
            try:
                response = await client.get(url)
            except (httpx.TimeoutException, httpx.TransportError) as error:
                logger.warning("Cinemeta nem érhető el (%s): %s", url, error)
                continue
            except Exception:
                logger.exception("Váratlan Cinemeta hiba: %s", url)
                continue

            if response.status_code != httpx.codes.OK:
                continue

            try:
                meta = response.json().get("meta")
            except Exception:
                logger.warning("Érvénytelen Cinemeta válasz: %s", url)
                continue

            if isinstance(meta, dict) and meta:
                return meta

        return None

    async def _fetch_anilist_titles(self, search: str) -> list[str]:
        client = await self._get_client()

        try:
            response = await client.post(
                self._settings.anilist_url,
                json={"query": _ANILIST_QUERY, "variables": {"search": search}},
                headers={"Content-Type": "application/json"},
            )
        except (httpx.TimeoutException, httpx.TransportError) as error:
            logger.info("AniList nem érhető el: %s", error)
            return []
        except Exception:
            logger.exception("Váratlan AniList hiba.")
            return []

        if response.status_code != httpx.codes.OK:
            return []

        try:
            entries = response.json()["data"]["Page"]["media"] or []
        except Exception:
            return []

        best = _best_anilist_entry(entries, search)
        if best is None:
            return []

        title = best.get("title") or {}
        titles: list[str] = [
            value
            for value in (
                title.get("romaji"),
                title.get("english"),
                title.get("native"),
            )
            if value
        ]
        titles.extend(str(value) for value in (best.get("synonyms") or [])[:2])

        return titles


def _best_anilist_entry(
    entries: list[dict[str, Any]], search: str
) -> dict[str, Any] | None:
    """
    Az AniList kereső a spin-offokat is visszaadja (pl. "Mini Anime"), ezért
    a keresett címhez leginkább hasonló találatot választjuk ki, a TV
    formátumot előnyben részesítve.
    """
    best: dict[str, Any] | None = None
    best_score = 0.0

    for entry in entries:
        title = entry.get("title") or {}
        candidates = [
            value for value in (title.get("romaji"), title.get("english")) if value
        ]
        candidates.extend(str(value) for value in (entry.get("synonyms") or [])[:4])

        score = max((similarity(search, value) for value in candidates), default=0.0)
        if entry.get("format") == "TV":
            score += 0.05

        if score > best_score:
            best_score, best = score, entry

    return best if best_score >= 0.6 else None


def _parse_year(value: Any) -> int | None:
    if value is None:
        return None
    text = str(value)[:4]
    try:
        year = int(text)
    except ValueError:
        return None
    return year if 1900 <= year <= 2100 else None
