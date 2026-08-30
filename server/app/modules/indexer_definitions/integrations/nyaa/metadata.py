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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeAlias

import httpx

from app.modules.indexer_definitions.integrations.nyaa.episode_matcher import (
    remember_season_map,
)
from app.modules.indexer_definitions.integrations.nyaa.numbering import SeasonMap
from app.modules.indexer_definitions.integrations.nyaa.settings import NyaaSettings
from app.modules.indexer_definitions.integrations.nyaa.titles import (
    main_title,
    normalize_title,
    similarity,
)

logger = logging.getLogger("NyaaMetadata")

# IMDb azonosító -> AniList azonosító. Az azonosító-feloldótól kapjuk meg, hogy
# a címeket ne cím szerinti kereséssel kelljen megtalálni.
AnilistIdProvider: TypeAlias = Callable[[str], Awaitable[int | None]]

_MAX_TITLES = 6

# Ha a teljes címre nincs AniList találat, egyre rövidebb alakkal próbálkozunk.
_SHORT_SEARCH_TOKENS = 4
_LONG_SEARCH_TOKENS = 6

_ANILIST_BY_ID_QUERY = """
query ($id: Int) {
  Media(id: $id, type: ANIME) {
    title { romaji english native }
    synonyms
  }
}
"""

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
        anilist_id_provider: AnilistIdProvider | None = None,
    ):
        self._settings = settings
        self._client = client
        self._anilist_id_provider = anilist_id_provider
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

        cinemeta_titles: list[str] = []
        season_map = SeasonMap()
        kind = "unknown"
        year: int | None = None

        if cinemeta:
            kind = str(cinemeta.get("type") or "unknown")
            cinemeta_titles.append(str(cinemeta.get("name") or ""))
            season_map = SeasonMap.from_videos(cinemeta.get("videos"))
            year = _parse_year(cinemeta.get("year") or cinemeta.get("releaseInfo"))

        anilist_titles: list[str] = []

        if self._settings.enable_anilist:
            # A pontos AniList azonosítót részesítjük előnyben: a cím szerinti
            # keresés elbukik, ha a Cinemeta más átírást használ, mint a Nyaa.
            anilist_id = await self._known_anilist_id(imdb_id)

            if anilist_id is not None:
                anilist_titles = await self._fetch_anilist_titles_by_id(anilist_id)
            elif cinemeta_titles:
                anilist_titles = await self._search_anilist_titles(cinemeta_titles[0])

        # A Nyaa kiadások túlnyomó része az AniList romaji címét használja, a
        # Cinemeta viszont eltérő átírást adhat ("Tomei" / "Toumei"). Epizódra
        # csak az első néhány címet szűkítjük, ezért az AniList címei előrébb
        # kerülnek - különben a hibás átírásra keresnénk.
        titles: list[str] = [*overrides, *anilist_titles, *cinemeta_titles]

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

    async def _known_anilist_id(self, imdb_id: str) -> int | None:
        """Az IMDb azonosítóhoz ismert AniList azonosító, ha van ilyen."""
        if self._anilist_id_provider is None:
            return None

        try:
            return await self._anilist_id_provider(imdb_id)
        except Exception:
            logger.exception("Nem sikerült AniList azonosítót feloldani.")
            return None

    async def _fetch_anilist_titles_by_id(self, anilist_id: int) -> list[str]:
        """Címek lekérése pontos AniList azonosító alapján."""
        payload = await self._post_anilist(_ANILIST_BY_ID_QUERY, {"id": anilist_id})
        if payload is None:
            return []

        try:
            media = payload["data"]["Media"]
        except Exception:
            return []

        return _entry_titles(media or {})

    async def _post_anilist(
        self,
        query: str,
        variables: dict[str, Any],
    ) -> dict[str, Any] | None:
        """AniList GraphQL hívás. Hiba esetén `None`, a hívó ilyenkor kihagyja."""
        client = await self._get_client()

        try:
            response = await client.post(
                self._settings.anilist_url,
                json={"query": query, "variables": variables},
                headers={"Content-Type": "application/json"},
            )
        except (httpx.TimeoutException, httpx.TransportError) as error:
            logger.info("AniList nem érhető el: %s", error)
            return None
        except Exception:
            logger.exception("Váratlan AniList hiba.")
            return None

        if response.status_code != httpx.codes.OK:
            return None

        try:
            return response.json()
        except Exception:
            return None

    async def _search_anilist_titles(self, title: str) -> list[str]:
        """
        Cím szerinti AniList keresés, egyre rövidebb alakokkal.

        Az AniList keresője nem ad találatot a hosszú, eltérő átírású címekre
        ("Saijo no Osewa: Takane no Hana Darake na Meimonkou de, ..."), a cím
        elejére viszont igen. Ez akkor számít, ha a Fribb adathalmazból
        hiányzik a bejegyzés AniList azonosítója, mert ilyenkor a keresés az
        egyetlen út a romaji címhez - a Nyaa kiadások pedig azt viselik.
        """
        for variant in _search_variants(title):
            titles = await self._fetch_anilist_titles(variant)
            if titles:
                return titles

        return []

    async def _fetch_anilist_titles(self, search: str) -> list[str]:
        payload = await self._post_anilist(_ANILIST_QUERY, {"search": search})
        if payload is None:
            return []

        try:
            entries = payload["data"]["Page"]["media"] or []
        except Exception:
            return []

        best = _best_anilist_entry(entries, search)
        if best is None:
            return []

        return _entry_titles(best)


def _search_variants(title: str) -> list[str]:
    """A keresésre adható címváltozatok: teljes, alcím nélküli, csonkolt."""
    variants: list[str] = []

    def add(value: str) -> None:
        cleaned = value.strip()
        if cleaned and cleaned not in variants:
            variants.append(cleaned)

    add(title)
    add(main_title(title))

    tokens = title.split()
    if len(tokens) > _LONG_SEARCH_TOKENS:
        add(" ".join(tokens[:_SHORT_SEARCH_TOKENS]))

    return variants


def _entry_titles(entry: dict[str, Any]) -> list[str]:
    """Egy AniList bejegyzés kereshető címei: romaji, angol, natív, szinonimák."""
    title = entry.get("title") or {}

    titles: list[str] = [
        value
        for value in (
            title.get("romaji"),
            title.get("english"),
            title.get("native"),
        )
        if value
    ]
    titles.extend(str(value) for value in (entry.get("synonyms") or [])[:2])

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
