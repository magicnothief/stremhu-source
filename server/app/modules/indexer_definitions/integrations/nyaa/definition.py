"""
Nyaa indexer definíció.

A Nyaa nyilvános anime tracker: nincs bejelentkezés, nincs Hit'n'Run, és nem
ismeri az IMDb azonosítókat. A keresés ezért így épül fel:

    imdb_id -> metaadat (Cinemeta + AniList) -> címek
            -> Nyaa RSS keresés címenként
            -> cím elemzés (kiadó, felbontás, sorszámozás)
            -> relevancia- és kiadószűrés
            -> epizód feloldás + core kompatibilitás ellenőrzés
            -> IndexerDefinitionTorrent

Fontos korlát: a core a providernek csak az `imdb_id`-t adja át, az évadot és
az epizódot nem. Ezért a sorozat találatait egyben kapjuk vissza, és a
konkrét fájl kiválasztását a core `StreamFileResolver` végzi. A
`compat.is_resolvable_by_core()` ellenőrzés azt akadályozza meg, hogy egy
folytatólagos sorszámozású kiadás rossz évad alatt jelenjen meg.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from datetime import timedelta
from urllib.parse import urljoin, urlparse

import httpx
from aiolimiter import AsyncLimiter
from selectolax.lexbor import LexborHTMLParser

from app.common.external_ids import (
    register_external_id_resolver,
    unregister_external_id_resolver,
)
from app.common.schemas.internal import SeriesInfo
from app.common.series_context import get_series_context
from app.modules.indexer_definitions.base_indexer_definition import (
    BaseIndexerDefinition,
)
from app.modules.indexer_definitions.exceptions import AuthenticationOtherException
from app.modules.indexer_definitions.integrations.nyaa import episode_matcher
from app.modules.indexer_definitions.integrations.nyaa.anime_ids import AnimeIdResolver
from app.modules.indexer_definitions.integrations.nyaa.attributes import (
    resolve_attribute_ids,
)
from app.modules.indexer_definitions.integrations.nyaa.compat import (
    is_resolvable_by_core,
)
from app.modules.indexer_definitions.integrations.nyaa.metadata import (
    AnimeMetadata,
    MetadataResolver,
)
from app.modules.indexer_definitions.integrations.nyaa.numbering import (
    resolve_episode_mapping,
)
from app.modules.indexer_definitions.integrations.nyaa.parser import (
    NumberingKind,
    ParsedRelease,
    parse_release_title,
)
from app.modules.indexer_definitions.integrations.nyaa.publishers import (
    PublisherPolicy,
)
from app.modules.indexer_definitions.integrations.nyaa.rss import (
    NyaaRssClient,
    NyaaTorrent,
    NyaaUnavailableException,
)
from app.modules.indexer_definitions.integrations.nyaa.settings import get_settings
from app.modules.indexer_definitions.integrations.nyaa.titles import (
    best_similarity,
    build_episode_queries,
    build_search_queries,
    leads_with_foreign_title,
    names_another_work,
)
from app.modules.indexer_definitions.schemas.internal import (
    AuthError,
    IndexerDefinitionFindTorrentsResult,
    IndexerDefinitionLoginPayload,
    IndexerDefinitionTorrent,
)

_TITLE_MATCH_THRESHOLD = 0.85
_RATE_LIMITED = "__rate_limited__"
_MIN_TORRENT_BYTES = 100


def _looks_like_torrent(content: bytes) -> bool:
    """Teljes, bencode-olt torrent tartalom-e."""
    return (
        len(content) >= _MIN_TORRENT_BYTES
        and content.startswith(b"d")
        and content.endswith(b"e")
    )


_SEEDERS_RE = re.compile(
    r"Seeders:\s*</div>\s*<div[^>]*>\s*(?:<span[^>]*>)?\s*(\d+)",
    re.IGNORECASE,
)

# Sorozatoknál ezek a kiadástípusok a core-ban rossz epizódra oldódnának fel
_REJECTED_SERIES_KINDS = frozenset({NumberingKind.MOVIE, NumberingKind.SPECIAL})

# Egy kiadás nem tartalmazhat még adásba nem került epizódot. A ráhagyás a
# időzóna-eltérést és a néhány napos előzetes kiszivárgásokat fedi le; a jel,
# amiért ez a szűrő van, ennél nagyságrendekkel nagyobb (évek).
_AIR_DATE_MARGIN = timedelta(days=14)


class NyaaIndexerDefinitionBase(BaseIndexerDefinition):
    """A Nyaa provider tényleges megvalósítása."""

    def __init__(self, indexer_account_storage=None):
        super().__init__(indexer_account_storage)

        # A prod naplószint WARNING, a keresésenkénti mérleg viszont csak
        # akkor ér valamit, ha látszik: enélkül utólag nem dönthető el, hogy
        # a provider nem talált semmit, vagy a core dobta el a torrenteket.
        # Csak ennek az osztálynak a naplózóját érinti.
        self.logger.setLevel(logging.INFO)

        self._settings = get_settings()
        self._policy = PublisherPolicy(
            publishers=self._settings.publishers,
            mode=self._settings.publisher_mode,
        )
        # Kérés/másodperc korlát: a Nyaa a hirtelen kérésrohamot 429-cel
        # bünteti. A keresés és a letöltések ugyanazon a korláton osztoznak.
        self._limiter = AsyncLimiter(self._settings.requests_per_second, 1.0)
        self._download_cursor = 0
        self._rss = NyaaRssClient(self._settings, self._client, self._limiter)

        # Anime katalógusok (Anime Kitsu és társai) azonosítóinak feloldása
        # IMDb azonosítóra, hogy a teljes keresési lánc működjön.
        self._anime_ids = AnimeIdResolver(
            season_map_provider=self._season_map_for,
            settings=self._settings,
        )
        register_external_id_resolver(self._anime_ids.resolve)

        # Ugyanaz az adathalmaz adja a címkereséshez az AniList azonosítót is.
        self._metadata = MetadataResolver(
            self._settings,
            anilist_id_provider=self._anime_ids.anilist_id_for,
            foreign_titles_provider=self._anime_ids.known_franchise_siblings,
        )

    # --- Alap tulajdonságok ---

    @property
    def id(self) -> str:
        return "nyaa"

    @property
    def name(self) -> str:
        return "Nyaa"

    @property
    def url(self) -> str:
        mirrors = get_settings().mirrors
        return mirrors[0] if mirrors else "https://nyaa.si"

    @property
    def login_path(self) -> str:
        return "/login"

    @property
    def details_path(self) -> str:
        return "/view/{torrent_id}"

    @property
    def requires_full_download(self) -> bool:
        return False

    @property
    def max_concurrent(self) -> int:
        # A `BaseIndexerDefinition.__init__` még a `self._settings` beállítása
        # előtt olvassa, ezért közvetlenül a beállításokból dolgozunk.
        return get_settings().max_concurrent

    # --- Hitelesítés (nyilvános tracker) ---

    def _detect_authentication_error(self, response: httpx.Response) -> AuthError:
        # A Nyaa nyilvános: a kereséshez nincs munkamenet, így nincs mit
        # detektálni. A hálózati hibákat a hívó ág kezeli.
        return None

    async def _login(self, payload: IndexerDefinitionLoginPayload) -> httpx.Response:
        """
        A Nyaa nem igényel bejelentkezést. A "bejelentkezés" itt csak azt
        ellenőrzi, hogy elérhető-e valamelyik tükör - így a felhasználó a
        felületen visszajelzést kap, ha a tracker nem elérhető.
        """
        try:
            response = await self._client.get(self.url, timeout=self._settings.timeout)
        except Exception as error:
            raise AuthenticationOtherException(
                f"A Nyaa nem érhető el ({self.url}): {error}"
            )

        if response.status_code >= httpx.codes.BAD_REQUEST:
            raise AuthenticationOtherException(
                f"A Nyaa nem érhető el, HTTP {response.status_code}."
            )

        return response

    # --- Letöltés tükrök közti átváltással ---

    def _download_candidates(self, download_url: str) -> list[str]:
        """
        A letöltési URL, majd ugyanaz az útvonal a letöltő tükrökön.

        A tükrök szerepe eltér: a nyaa.one / nyaa.media keresésre jó, de
        .torrent-et nem szolgál ki; a nyaa.land fordítva. Ezért a letöltésnél
        külön (`download_mirrors`) listát járunk végig.
        """
        try:
            parsed = urlparse(download_url)
        except ValueError:
            return [download_url]

        mirrors = list(self._settings.download_mirrors)

        if not parsed.path or not mirrors:
            return [download_url]

        # Körbeforgatjuk a kezdő tükröt: minden tükör külön sorosítja a
        # kéréseket, így elosztva gyorsabb, mint mindent ugyanarra küldeni.
        offset = self._download_cursor % len(mirrors)
        self._download_cursor += 1
        mirrors = mirrors[offset:] + mirrors[:offset]

        candidates = [urljoin(mirror, parsed.path) for mirror in mirrors]

        # Az RSS-ből kapott eredeti URL a leghitelesebb: ha ismeretlen hosztra
        # mutat, azt próbáljuk elsőként.
        if download_url not in candidates:
            candidates.insert(0, download_url)

        return candidates

    async def _fetch_torrent_bytes(self, url: str) -> tuple[bytes | None, str | None]:
        """Egy letöltési kísérlet. Visszatér: (tartalom, hibaüzenet)."""
        try:
            async with self._limiter:
                response = await self._client.get(url, timeout=self._settings.timeout)
        except Exception as error:
            return None, f"{url}: {type(error).__name__}"

        if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            return None, _RATE_LIMITED

        if response.status_code != httpx.codes.OK:
            return None, f"{url}: HTTP {response.status_code}"

        content = response.content

        # Egy tükör 200-as kóddal is kiszolgálhat hibaoldalt, és előfordul
        # csonka válasz is. A bencode szótár 'd'-vel kezdődik és 'e'-vel
        # zárul - ezzel a csonka letöltést is kiszűrjük, mielőtt a core
        # megpróbálná értelmezni.
        if not _looks_like_torrent(content):
            return None, f"{url}: nem torrent vagy csonka tartalom"

        return content, None

    async def download_torrent(self, download_url: str) -> bytes:
        """
        A .torrent letöltése.

        Sebességkorlát (429) esetén nem várunk azonnal, hanem továbblépünk a
        következő tükörre - az sokkal gyorsabb, mint a visszalépés. Csak akkor
        várunk, ha minden tükör korlátozott.
        """
        candidates = self._download_candidates(download_url)
        errors: list[str] = []

        for attempt in range(1, self._settings.max_retries + 2):
            saw_rate_limit = False

            for candidate in candidates:
                content, error = await self._fetch_torrent_bytes(candidate)

                if content is not None:
                    return content

                if error == _RATE_LIMITED:
                    # Átmeneti korlát: érdemes újrapróbálni.
                    saw_rate_limit = True
                elif error:
                    errors.append(error)

            # Csak akkor várunk és próbálkozunk újra, ha volt sebességkorlát -
            # egy 404 vagy hibás tartalom újrapróbálva sem lesz jobb.
            if not saw_rate_limit:
                break

            errors.append(f"429 ({attempt}. próbálkozás)")
            await asyncio.sleep(min(0.4 * (2 ** (attempt - 1)), 4.0))

        message = f"Nem sikerült letölteni a torrentet ({download_url}): " + ", ".join(
            errors[:4]
        )
        self.logger.warning("⚠️ %s", message)
        raise Exception(message)

    async def _fetch_hit_and_run_ids(self) -> list[str]:
        # Nyilvános trackeren nincs Hit'n'Run szabály.
        return []

    # --- Keresés ---

    async def _fetch_torrents(
        self, imdb_id: str, page: int | None = None
    ) -> IndexerDefinitionFindTorrentsResult:
        # Egyetlen menetben dolgozunk fel minden keresőkifejezést, ezért a
        # core lapozó ciklusát nem használjuk.
        if page is not None:
            return IndexerDefinitionFindTorrentsResult(torrents=[])

        metadata = await self._metadata.resolve(imdb_id)

        if not metadata.is_usable:
            return IndexerDefinitionFindTorrentsResult(torrents=[])

        # A kért évad/epizód (ha van) a core-tól érkezik a kérés kontextusában.
        # Ettől a keresés célzottá válik, és a találatokat is le tudjuk szűkíteni.
        series = get_series_context() if metadata.kind == "series" else None

        # A franchise sorozat-határai: ettől derül ki, hogy egy kiadás "S2"
        # jelölése a második sorozatot jelenti-e a Cinemeta második évada
        # helyett. A core fájlválasztója ugyanezt az illesztőn keresztül kéri.
        series_offsets = self._anime_ids.known_series_offsets(imdb_id)
        episode_matcher.remember_series_offsets(imdb_id, series_offsets)
        episode_matcher.remember_series_years(
            imdb_id, metadata.series_start_years(series_offsets)
        )
        episode_matcher.remember_foreign_titles(imdb_id, metadata.foreign_titles)

        results = await self._search_all(metadata, series)

        torrents = self._map_results(results, metadata, imdb_id, series)

        return IndexerDefinitionFindTorrentsResult(
            torrents=torrents[: self._settings.max_results],
        )

    async def _search_all(
        self,
        metadata: AnimeMetadata,
        series: SeriesInfo | None = None,
    ) -> list[NyaaTorrent]:
        """Az összes keresőkifejezés és kategória lefuttatása, deduplikálva."""
        queries = self._build_queries(metadata, series)

        # A lekérdezéseket szétosztjuk a kereső tükrök között: mindegyik
        # külön sorosítja a kéréseket, így párhuzamosan gyorsabb.
        tasks = [
            self._rss.search(query, category, mirror_index=index)
            for index, (query, category) in enumerate(
                (query, category)
                for query in queries
                for category in self._settings.categories
            )
        ]

        if not tasks:
            return []

        responses = await asyncio.gather(*tasks, return_exceptions=True)

        unavailable: BaseException | None = None
        merged: dict[str, NyaaTorrent] = {}

        for response in responses:
            if isinstance(response, NyaaUnavailableException):
                unavailable = response
                continue
            if isinstance(response, BaseException):
                self.logger.warning("Nyaa keresési hiba: %s", response)
                continue
            for torrent in response:
                merged.setdefault(torrent.torrent_id, torrent)

        if not merged and unavailable is not None:
            # Egyetlen keresés sem sikerült: ezt hibaként jelezzük, hogy a
            # felhasználó lássa az indexer hibaüzenetét.
            raise unavailable

        return list(merged.values())

    def _build_queries(
        self,
        metadata: AnimeMetadata,
        series: SeriesInfo | None,
    ) -> tuple[str, ...]:
        """Keresőkifejezések: epizódra szűkítve, ha ismerjük a kért részt."""
        if series is None:
            return build_search_queries(metadata.titles)

        absolute = metadata.season_map.to_absolute(series.season, series.episode)

        return build_episode_queries(
            metadata.titles,
            season=series.season,
            episode=series.episode,
            absolute=absolute,
        )

    def _map_results(
        self,
        results: list[NyaaTorrent],
        metadata: AnimeMetadata,
        imdb_id: str,
        series: SeriesInfo | None = None,
    ) -> list[IndexerDefinitionTorrent]:
        is_series = metadata.kind == "series"
        accepted: list[tuple[int, int, IndexerDefinitionTorrent]] = []
        drops: Counter[str] = Counter()

        for result in results:
            if result.seeders < self._settings.min_seeders:
                drops["seeder"] += 1
                continue

            parsed = parse_release_title(result.title)

            if not self._policy.allows(parsed.release_group):
                drops["kiadó"] += 1
                continue

            if not self._is_relevant(parsed, metadata):
                drops["cím"] += 1
                continue

            # A kiadás minden címváltozatát nézzük: a csővel elválasztott
            # második cím gyakran a spin-offot nevezi meg először.
            if any(
                leads_with_foreign_title(title, metadata.titles)
                for title in parsed.all_titles
            ):
                drops["idegen cím"] += 1
                self.logger.debug(
                    "Nyaa találat kihagyva (másik mű címe vezeti be): %s",
                    result.title,
                )
                continue

            if self._is_other_series(parsed, metadata):
                drops["idegen sorozat"] += 1
                self.logger.debug(
                    "Nyaa találat kihagyva (a franchise másik sorozata): %s",
                    result.title,
                )
                continue

            if not self._is_published_after_air(result, metadata, series):
                drops["bemutató"] += 1
                continue

            if is_series and not self._is_usable_for_series(parsed, result, metadata):
                drops["kiadástípus"] += 1
                continue

            if series is not None and not self._covers_requested_episode(
                parsed, metadata, series
            ):
                drops["epizód"] += 1
                continue

            accepted.append(
                (
                    self._policy.rank(parsed.release_group),
                    -result.seeders,
                    IndexerDefinitionTorrent(
                        torrent_id=result.torrent_id,
                        download_url=result.download_url,
                        imdb_id=imdb_id,
                        seeders=result.seeders,
                        attribute_ids=resolve_attribute_ids(
                            parsed,
                            publisher_badges_enabled=self._settings.publisher_badges,
                        ),
                    ),
                )
            )

        accepted.sort(key=lambda entry: (entry[0], entry[1]))

        self._log_search_outcome(imdb_id, series, len(results), len(accepted), drops)

        return [torrent for _, _, torrent in accepted]

    def _log_search_outcome(
        self,
        imdb_id: str,
        series: SeriesInfo | None,
        found: int,
        kept: int,
        drops: Counter[str],
    ) -> None:
        """
        Keresésenkénti mérleg: mennyi jött, mennyi maradt, mi vitte el a többit.

        Enélkül egy hiányzó találat utólag nem vizsgálható: a szerver csak annyit
        mutat, hogy kevés stream jött, azt viszont nem, hogy a provider nem talált
        semmit, vagy a core dobta el a torrenteket. A teljes kiesés (találat volt,
        de egy sem maradt) figyelmeztetés, mert az a gyanús eset.
        """
        episode = f" S{series.season:02d}E{series.episode:02d}" if series else ""
        breakdown = ", ".join(f"{name}={count}" for name, count in drops.most_common())

        message = "Nyaa %s%s: %d találatból %d maradt (kiesett: %s)"
        args = (imdb_id, episode, found, kept, breakdown or "-")

        if found and not kept:
            self.logger.warning(message, *args)
        else:
            self.logger.info(message, *args)

    def _covers_requested_episode(
        self,
        parsed: ParsedRelease,
        metadata: AnimeMetadata,
        series: SeriesInfo,
    ) -> bool:
        """
        Csak a kért epizódot (vagy az azt tartalmazó csomagot) tartjuk meg.

        Ha a sorszámozás nem olvasható ki egyértelműen, megengedőek vagyunk:
        a fájlkiválasztásnál a core úgyis eldönti.
        """
        mapping = resolve_episode_mapping(
            parsed,
            metadata.season_map,
            episode_matcher.known_series_offsets(metadata.imdb_id),
            series_ordinal=episode_matcher.series_ordinal_for_name(
                metadata.imdb_id, parsed.raw_title
            ),
        )

        if not mapping.confident:
            return True

        return mapping.covers(series.season, series.episode)

    def _is_relevant(self, parsed: ParsedRelease, metadata: AnimeMetadata) -> bool:
        """A találat tényleg a keresett sorozathoz tartozik-e."""
        candidates = parsed.all_titles or (parsed.raw_title,)
        return best_similarity(candidates, metadata.titles) >= _TITLE_MATCH_THRESHOLD

    def _is_other_series(self, parsed: ParsedRelease, metadata: AnimeMetadata) -> bool:
        """
        A kiadás a franchise egy másik, saját IMDb azonosítóval bíró sorozata-e.

        A nyers nevet vizsgáljuk, mert a parser a címbe írt számot
        epizódszámnak veheti: a "100 Years Quest" a feldolgozás után
        "Years Quest"-re rövidül, és onnan már a sorozat címéhez hasonlít
        jobban. Lásd `names_another_work`.
        """
        if not metadata.foreign_titles:
            return False

        return names_another_work(parsed.raw_title, metadata.foreign_titles)

    def _is_published_after_air(
        self,
        result: NyaaTorrent,
        metadata: AnimeMetadata,
        series: SeriesInfo | None,
    ) -> bool:
        """
        A feltöltés ideje összefér-e a kért epizód bemutatójával.

        Az azonos című újrafeldolgozásokat a cím nem választja szét: a
        "Devil May Cry" (2025) keresésére a 2007-es sorozat kiadásai
        hibátlanul illeszkednek, hiszen a két sorozat címe és szinonimái
        megegyeznek. A feltöltés ideje viszont eldönti a kérdést - ami 2017-ben
        került fel, az nem lehet egy 2025-ben bemutatott epizód kiadása.

        Csak a biztos ellentmondást vetjük el: ismeretlen dátumnál átengedjük a
        találatot, és a későbbi feltöltés (BD, batch, újrakiadás) mindig jó.
        """
        if result.published_at is None:
            return True

        if series is None:
            threshold = metadata.air_dates.series_start
        else:
            threshold = metadata.air_dates.earliest_for(series.season, series.episode)

        if threshold is None:
            return True

        if result.published_at >= threshold - _AIR_DATE_MARGIN:
            return True

        self.logger.debug(
            "Nyaa találat kihagyva (a bemutató előtt került fel: %s < %s): %s",
            result.published_at.date(),
            threshold.date(),
            result.title,
        )
        return False

    def _is_usable_for_series(
        self,
        parsed: ParsedRelease,
        result: NyaaTorrent,
        metadata: AnimeMetadata,
    ) -> bool:
        """Sorozatoknál eldobjuk azt, amit a core rosszul oldana fel."""
        if parsed.kind in _REJECTED_SERIES_KINDS:
            return False

        if not self._settings.strict_episode_mapping:
            return True

        mapping = resolve_episode_mapping(
            parsed,
            metadata.season_map,
            episode_matcher.known_series_offsets(metadata.imdb_id),
            series_ordinal=episode_matcher.series_ordinal_for_name(
                metadata.imdb_id, parsed.raw_title
            ),
        )

        # Ha a core epizód-illesztő aktív, a fájlkiválasztás ugyanezt a
        # feloldást fogja használni, így a szigorú szűrésre nincs szükség.
        if episode_matcher.is_active() and mapping.confident:
            return True

        if not is_resolvable_by_core(result.title, mapping):
            self.logger.debug(
                "Nyaa találat kihagyva (a core más epizódra oldaná fel): %s",
                result.title,
            )
            return False

        return True

    # --- Egy torrent lekérése azonosító alapján ---

    async def _fetch_torrent(self, torrent_id: str) -> IndexerDefinitionTorrent | None:
        details_path = self.details_path.replace("{torrent_id}", torrent_id)
        response = await self._client.get(details_path, timeout=self._settings.timeout)

        if response.status_code == httpx.codes.NOT_FOUND:
            return None

        response.raise_for_status()

        tree = LexborHTMLParser(response.text)

        title_node = tree.css_first("h3.panel-title")
        title = title_node.text(strip=True) if title_node else ""

        download_node = tree.css_first('a[href*="/download/"]')
        download_path = download_node.attributes.get("href") if download_node else None

        if not download_path:
            raise Exception("A letöltési link nem található a Nyaa oldalon!")

        seeders_match = _SEEDERS_RE.search(response.text)
        seeders = int(seeders_match.group(1)) if seeders_match else 0

        parsed = parse_release_title(title)

        return IndexerDefinitionTorrent(
            torrent_id=torrent_id,
            download_url=str(response.url.join(download_path)),
            seeders=seeders,
            attribute_ids=resolve_attribute_ids(
                parsed,
                publisher_badges_enabled=self._settings.publisher_badges,
            ),
        )

    async def _season_map_for(self, imdb_id: str):
        """Évadszerkezet az anime azonosító-feloldó számára."""
        metadata = await self._metadata.resolve(imdb_id)
        return metadata.season_map

    async def close(self) -> None:
        unregister_external_id_resolver(self._anime_ids.resolve)
        await self._anime_ids.close()
        await self._metadata.close()
        await super().close()
