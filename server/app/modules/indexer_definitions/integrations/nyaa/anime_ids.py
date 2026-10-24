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
from urllib.parse import quote

import httpx

from app.common.schemas.internal import ImdbInfo, SeriesInfo
from app.modules.indexer_definitions.integrations.nyaa.numbering import (
    SeasonMap,
    SeriesOffsets,
)
from app.modules.indexer_definitions.integrations.nyaa.settings import NyaaSettings
from app.modules.indexer_definitions.integrations.nyaa.titles import (
    has_season_marker,
    matches_any,
)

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

# Frissen indult évadokhoz az adathalmaz gyakran csak MAL/AniList/Kitsu
# azonosítót ad, IMDb-t még nem. Ilyenkor az előzmény (prequel) láncon
# lépkedünk vissza egy leképezhető bejegyzésig, és annyi évadot adunk hozzá,
# ahány lépést megtettünk.
_MAX_PREQUEL_DEPTH = 4

# Csak sorozatformátumot fogadunk el előzménynek: egy film vagy OVA nem
# "előző évad", így nem is növelné az évadszámot.
_PREQUEL_FORMATS = frozenset({"TV", "TV_SHORT", "ONA"})

_PREQUEL_QUERY = """
query ($id: Int) {
  Media(id: $id, type: ANIME) {
    relations {
      edges {
        relationType
        node { id type format }
      }
    }
  }
}
"""


# A cím szerinti feloldás lekérdezése: AniList vagy MAL azonosító alapján
# ugyanaz a bejegyzés kérhető le.
_TITLE_QUERY = """
query ($id: Int, $idMal: Int) {
  Media(id: $id, idMal: $idMal, type: ANIME) {
    id
    format
    startDate { year }
    title { romaji english native }
    synonyms
    relations {
      edges {
        relationType
        node { id type format }
      }
    }
  }
}
"""

# A Cinemeta katalógusában legfeljebb ennyi címmel keresünk, és találatonként
# ennyi jelöltet nézünk meg. A keresők a kért címhez közeli sorozatokat is
# visszaadják, ezért címre és évre is illesztünk.
_TITLE_SEARCH_LIMIT = 2
_TITLE_CANDIDATE_LIMIT = 5
_TITLE_MATCH_THRESHOLD = 0.85
_YEAR_TOLERANCE = 1

# A 0. évadba sorolt különkiadások (OVA, ONA, film) kulcsa az AniList
# indexben. Csak végső esetben alapbejegyzés - lásd `anilist_id_for`.
_SPECIALS_SEASON = 0

# Egy franchise-on belül ennyi idegen címmel hasonlítunk: a hasonlítás
# lineáris, és ennél több cím már nem dönt el több esetet.
_MAX_SIBLING_TITLES = 12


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

    # Évadjelölés nélküli bejegyzés: az eltolás önmagában is érvényes jel. A
    # Fairy Tail 2014-es sorozatánál nincs évad, viszont 175 az eltolás -
    # enélkül az első része a 2009-es sorozat első részére oldódna fel.
    #
    # Csak akkor olvassuk ki, ha az adott forrás évadot egyáltalán nem jelöl:
    # a 0. évadba sorolt különkiadás nem folytatólagos sorszámozás.
    for source in ("tvdb", "tmdb"):
        if seasons.get(source) is not None:
            continue

        offset = as_int(offsets.get(source))
        if offset is not None:
            return None, offset

    # Egyszerű, forrás nélküli alakok
    season = as_int(season_raw)
    offset = as_int(offset_raw) or 0

    if season is not None and season > 0:
        return season, offset

    return None, offset


def _is_special(entry: dict[str, Any]) -> bool:
    """
    A 0. évadba sorolt különkiadás (OVA, ONA, special).

    A `_season_and_offset` ezt is évad nélkülinek adja, holott nem
    folytatólagos sorszámozás: a One Piece bejegyzésének egyáltalán nincs
    évadja, a "Tensei Shitara Slime Datta Ken OVA" viszont kifejezetten a 0.
    évadban ül. Évad nélküliként kezelve az egész sorozatot fedő bejegyzésnek
    látszana, és minden évadnál az OVA címeire keresnénk.
    """
    season, _ = _season_and_offset(entry)
    if season is not None:
        return False

    raw: Any = entry.get("season")
    values = raw.values() if isinstance(raw, dict) else (raw,)

    for value in values:
        try:
            if int(value) == 0:
                return True
        except (TypeError, ValueError):
            continue

    return False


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


def build_fallback_index(entries: list[dict[str, Any]]) -> dict[tuple[str, str], int]:
    """
    IMDb leképezés nélküli bejegyzések: (forrás, azonosító) -> AniList azonosító.

    Ezek kimaradnak a fő indexből, de az AniList azonosítójukból még
    kiindulhatunk az előzmény láncon.
    """
    index: dict[tuple[str, str], int] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        if _first_imdb_id(entry.get("imdb_id")):
            continue

        anilist_id = entry.get("anilist_id")
        if not isinstance(anilist_id, int):
            continue

        for source, key in _SOURCE_KEYS.items():
            value = entry.get(key)
            if value is None:
                continue
            index.setdefault((source, str(value)), anilist_id)

    return index


def build_anilist_index(
    entries: list[dict[str, Any]],
) -> dict[str, dict[int | None, int]]:
    """
    IMDb azonosító -> {évad: AniList azonosító}.

    A címeket az AniList keresője adja, ami a Cinemeta címét kapja meg. A
    Cinemeta viszont a hosszú magánhangzókat gyakran másképp írja át, mint a
    Nyaa kiadások ("Tomei" / "Toumei"), és ilyenkor az AniList sem ad
    találatot. Ha ismerjük a bejegyzés AniList azonosítóját, az átírástól
    függetlenül, pontosan lekérhetjük a címeket.
    """
    index: dict[str, dict[int | None, int]] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        imdb_id = _first_imdb_id(entry.get("imdb_id"))
        if not imdb_id:
            continue

        anilist_id = entry.get("anilist_id")
        if not isinstance(anilist_id, int):
            continue

        season, _ = _season_and_offset(entry)

        # A különkiadás külön kulcsot kap, különben évad nélküliként az egész
        # sorozatot fedő bejegyzésnek látszana.
        if _is_special(entry):
            season = _SPECIALS_SEASON

        index.setdefault(imdb_id, {}).setdefault(season, anilist_id)

    return index


@dataclass(frozen=True)
class UnmappedEntry:
    """Egy IMDb leképezés nélküli bejegyzés azonosítói."""

    anilist_id: int | None = None
    mal_id: int | None = None


def build_unmapped_index(
    entries: list[dict[str, Any]],
) -> dict[tuple[str, str], UnmappedEntry]:
    """
    IMDb leképezés nélküli bejegyzések: (forrás, azonosító) -> AniList/MAL.

    A `build_fallback_index` csak az AniList azonosítót tartja meg, mert az
    előzmény lánc csak azon léptethető. A cím szerinti feloldáshoz viszont a
    MAL azonosító is elég: az AniList bejegyzés `idMal` alapján is lekérhető.
    Ez azért kell, mert az adathalmaz ugyanazt a frissen indult sorozatot
    gyakran több, egymásra nem hivatkozó bejegyzésre bontja - az egyikben csak
    a Kitsu/MAL, a másikban csak az AniList azonosító szerepel.
    """
    index: dict[tuple[str, str], UnmappedEntry] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        if _first_imdb_id(entry.get("imdb_id")):
            continue

        anilist_id = entry.get("anilist_id")
        mal_id = entry.get("mal_id")

        reference = UnmappedEntry(
            anilist_id=anilist_id if isinstance(anilist_id, int) else None,
            mal_id=mal_id if isinstance(mal_id, int) else None,
        )

        if reference.anilist_id is None and reference.mal_id is None:
            continue

        for source, key in _SOURCE_KEYS.items():
            value = entry.get(key)
            if value is None:
                continue
            index.setdefault((source, str(value)), reference)

    return index


def build_franchise_siblings(
    entries: list[dict[str, Any]],
) -> dict[str, tuple[str, ...]]:
    """
    IMDb azonosító -> a franchise többi, saját azonosítóval bíró sorozatának címe.

    A spin-off a sorozat címével kezdődik ("Fairy Tail: 100 Years Quest"), ezért
    a cím-hasonlóság elfogadja, és a sorrend sem segít: a saját címünk vezet,
    ugyanúgy, mint egy ívcímnél ("Kimetsu no Yaiba: Katanakaji no Sato-hen").
    A kettő között egyedül az azonosító tesz különbséget - a 100 Years Quest
    saját IMDb azonosítót visel, a Kimetsu ívei viszont a sorozatét.

    A címeket az anime-planet "slug"-okból vesszük: a tömör adathalmazban más
    cím nincs, a "fairy-tail-100-years-quest" viszont szóközökkel éppen a
    keresett cím.
    """
    owners: dict[str, str] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        slug = entry.get("anime-planet_id")
        imdb_id = _first_imdb_id(entry.get("imdb_id"))

        if not isinstance(slug, str) or not slug or not imdb_id:
            continue

        owners.setdefault(slug, imdb_id)

    siblings: dict[str, set[str]] = {}
    slugs = sorted(owners)

    for index, slug in enumerate(slugs):
        # Rendezett listában a kötőjeles folytatások közvetlenül a rövidebb
        # név után, egy tömbben állnak, ezért az első nem illeszkedőnél
        # megállhatunk.
        prefix = f"{slug}-"

        for candidate in slugs[index + 1 :]:
            if not candidate.startswith(prefix):
                break

            if owners[candidate] == owners[slug]:
                continue

            siblings.setdefault(owners[slug], set()).add(candidate.replace("-", " "))

    return {
        imdb_id: tuple(sorted(titles)[:_MAX_SIBLING_TITLES])
        for imdb_id, titles in siblings.items()
    }


def build_series_offsets(entries: list[dict[str, Any]]) -> dict[str, tuple[int, ...]]:
    """
    IMDb azonosító -> az alá tartozó sorozatok kezdő eltolásai.

    Csak a folytatólagos sorszámozású (évadjelölés nélküli) bejegyzések
    számítanak: ezek mondják meg, hol kezdődik egy-egy sorozat a folyamatos
    számozásban. A különkiadások kimaradnak, és egyetlen sorozatnál nincs mit
    szétválasztani, ezért azt el sem tartjuk.
    """
    offsets: dict[str, set[int]] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        imdb_id = _first_imdb_id(entry.get("imdb_id"))
        if not imdb_id or _is_special(entry):
            continue

        season, offset = _season_and_offset(entry)
        if season is not None:
            continue

        offsets.setdefault(imdb_id, set()).add(offset)

    return {
        imdb_id: tuple(sorted(values))
        for imdb_id, values in offsets.items()
        if len(values) > 1
    }


def build_imdb_seasons(
    entries: list[dict[str, Any]],
) -> dict[str, tuple[int | None, int]]:
    """
    IMDb azonosító -> az alapbejegyzés (évad, epizód-eltolás) párja.

    A cím szerinti feloldás a sorozat alapbejegyzésére képez le, ezért csak azt
    tartjuk meg: a folytatólagos sorszámozásút (nincs évadjelölés), különben a
    legkorábbi évadot.
    """
    index: dict[str, tuple[int | None, int]] = {}
    specials: dict[str, tuple[int | None, int]] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        imdb_id = _first_imdb_id(entry.get("imdb_id"))
        if not imdb_id:
            continue

        season, offset = _season_and_offset(entry)

        # A különkiadás csak akkor alapbejegyzés, ha más nincs (pl. önálló film
        # saját IMDb azonosítóval) - évad nélküliként ugyanis mindent megelőzne.
        if _is_special(entry):
            specials[imdb_id] = (season, offset)
            continue

        current = index.get(imdb_id)

        if current is None or _is_earlier_base((season, offset), current):
            index[imdb_id] = (season, offset)

    for imdb_id, base in specials.items():
        index.setdefault(imdb_id, base)

    return index


def _is_earlier_base(
    candidate: tuple[int | None, int],
    current: tuple[int | None, int],
) -> bool:
    """
    A sorozat kezdetéhez közelebbi bejegyzés.

    A folytatólagos sorszámozás (évadjelölés nélküli alak) minden évadot
    megelőz. Két folytatólagos bejegyzés közül a kisebb eltolású van előrébb: a
    Fairy Tail 2009-es sorozata 0, a 2014-es 175 epizód után kezdődik.
    """
    season, offset = candidate
    current_season, current_offset = current

    if season is None and current_season is None:
        return offset < current_offset

    if season is None:
        return True

    if current_season is None:
        return False

    return season < current_season


def _prequel_id(media: dict[str, Any]) -> int | None:
    """A bejegyzés előzményének AniList azonosítója, ha sorozatformátumú."""
    relations = media.get("relations")
    edges = relations.get("edges") if isinstance(relations, dict) else None

    for edge in edges or []:
        if not isinstance(edge, dict) or edge.get("relationType") != "PREQUEL":
            continue

        node = edge.get("node")
        if not isinstance(node, dict):
            continue
        if node.get("type") != "ANIME":
            continue
        if node.get("format") not in _PREQUEL_FORMATS:
            continue

        node_id = node.get("id")
        if isinstance(node_id, int):
            return node_id

    return None


def _media_titles(media: dict[str, Any]) -> tuple[str, ...]:
    """Egy AniList bejegyzés címei: romaji, angol, natív, majd a szinonimák."""
    title = media.get("title") or {}

    values: list[str] = [
        str(value)
        for value in (
            title.get("romaji"),
            title.get("english"),
            title.get("native"),
        )
        if value
    ]
    values.extend(str(value) for value in (media.get("synonyms") or [])[:2] if value)

    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        cleaned = value.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            result.append(cleaned)

    return tuple(result)


def _searchable_titles(titles: tuple[str, ...]) -> list[str]:
    """A Cinemeta katalógusában latin betűs címmel érdemes keresni."""
    return [
        title
        for title in titles
        if sum(1 for char in title if char.isascii()) / len(title) > 0.8
    ]


def _first_matching_meta(
    metas: list[Any],
    titles: tuple[str, ...],
    year: int | None,
) -> str | None:
    """Az első jelölt, aminek a címe és az évjárata is illeszkedik."""
    for meta in metas[:_TITLE_CANDIDATE_LIMIT]:
        if not isinstance(meta, dict):
            continue

        imdb_id = meta.get("id")
        if not isinstance(imdb_id, str) or not imdb_id.startswith("tt"):
            continue

        name = str(meta.get("name") or "")
        if not matches_any((name,), titles, _TITLE_MATCH_THRESHOLD):
            continue

        if not _year_matches(year, meta.get("year") or meta.get("releaseInfo")):
            continue

        return imdb_id

    return None


def _year_matches(expected: int | None, raw: Any) -> bool:
    """Hiányzó évjárat esetén nem zárunk ki jelöltet."""
    if expected is None or raw is None:
        return True

    try:
        found = int(str(raw)[:4])
    except ValueError:
        return True

    return abs(found - expected) <= _YEAR_TOLERANCE


class AnimeIdResolver:
    """Kitsu / MAL / AniList / AniDB / Simkl azonosító -> IMDb + évad/epizód."""

    def __init__(
        self,
        season_map_provider: Any = None,
        client: httpx.AsyncClient | None = None,
        settings: NyaaSettings | None = None,
    ):
        self._index: dict[tuple[str, str], AnimeMapping] | None = None
        self._fallback_index: dict[tuple[str, str], int] = {}
        self._anilist_index: dict[str, dict[int | None, int]] = {}
        self._unmapped_index: dict[tuple[str, str], UnmappedEntry] = {}
        self._imdb_seasons: dict[str, tuple[int | None, int]] = {}
        self._series_offsets: dict[str, tuple[int, ...]] = {}
        self._franchise_siblings: dict[str, tuple[str, ...]] = {}
        self._lock = asyncio.Lock()
        self._client = client
        self._season_map_provider = season_map_provider
        self._settings = settings
        self._http_client: httpx.AsyncClient | None = None
        self._prequel_cache: dict[int, AnimeMapping | None] = {}
        self._title_cache: dict[tuple[str, str], AnimeMapping | None] = {}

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
            self._fallback_index = build_fallback_index(entries or [])
            self._anilist_index = build_anilist_index(entries or [])
            self._series_offsets = build_series_offsets(entries or [])
            self._franchise_siblings = build_franchise_siblings(entries or [])
            self._unmapped_index = build_unmapped_index(entries or [])
            self._imdb_seasons = build_imdb_seasons(entries or [])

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

    async def anilist_id_for(self, imdb_id: str) -> int | None:
        """
        Az IMDb azonosítóhoz tartozó alapbejegyzés AniList azonosítója.

        Szándékosan a legkorábbi évadot választjuk. A Nyaa kiadások a sorozat
        alapcímét viselik ("Sousou no Frieren"), nem az évadét ("Sousou no
        Frieren 2nd Season"), az évadot pedig a lekérdezés külön jelöli - a
        évadcímre keresve a találatok nagy része kimaradna.

        Így a válasz nem függ a kért évadtól, vagyis a címeket IMDb
        azonosítónként gyorsítótárazni is biztonságos.
        """
        await self._load_index()

        seasons = self._anilist_index.get(imdb_id)
        if not seasons:
            return None

        # Folytatólagos sorszámozású bejegyzés: egyetlen azonosító fedi az
        # egész sorozatot.
        if None in seasons:
            return seasons[None]

        numbered = [
            season
            for season in seasons
            if season is not None and season != _SPECIALS_SEASON
        ]
        if numbered:
            return seasons[min(numbered)]

        # Csak különkiadás tartozik az azonosítóhoz (önálló film vagy OVA saját
        # IMDb azonosítóval): ilyenkor maga a különkiadás a keresett tétel.
        return seasons.get(_SPECIALS_SEASON)

    def known_franchise_siblings(self, imdb_id: str) -> tuple[str, ...]:
        """
        A franchise többi sorozatának címe a már betöltött indexből.

        A `known_series_offsets`-hez hasonlóan nem tölt be indexet: a keresési
        útvonalon a metaadat feloldása ezt amúgy is megteszi.
        """
        return self._franchise_siblings.get(imdb_id, ())

    def known_series_offsets(self, imdb_id: str) -> SeriesOffsets:
        """
        A franchise sorozat-határai a már betöltött indexből.

        Szándékosan nem tölti be az indexet: a keresési útvonalon a metaadat
        feloldása (AniList azonosító) ezt amúgy is megteszi, egy 6 MB-os
        adathalmaz beolvasását viszont nem akarjuk a találatok szűréséhez
        kötni. Betöltetlen index esetén a kiadás évadjelölését a beépített
        logika értelmezi, ahogy korábban.
        """
        return SeriesOffsets(offsets=self._series_offsets.get(imdb_id, ()))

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
            mapping = await self._resolve_via_prequel(source, external_id)

        if mapping is None:
            mapping = await self._resolve_via_title(source, external_id)

        if mapping is None:
            logger.info(
                "Nincs IMDb leképezés a(z) %s:%s azonosítóhoz.", source, external_id
            )
            return None

        if episode is None:
            return ImdbInfo(imdb_id=mapping.imdb_id)

        series_info = await self._to_series_info(mapping, episode)
        return ImdbInfo(imdb_id=mapping.imdb_id, series_info=series_info)

    # --- Előzmény (prequel) lánc ---

    async def _resolve_via_prequel(
        self,
        source: str,
        external_id: str,
    ) -> AnimeMapping | None:
        """
        Leképezés a sorozat egy korábbi évadán keresztül.

        A friss évadok gyakran csak MAL/AniList/Kitsu azonosítót kapnak az
        adathalmazban, IMDb-t még nem (pl. a Hell Mode 2. évada). Az AniList
        `PREQUEL` relációján visszalépkedve viszont eljutunk egy leképezhető
        bejegyzésig, és annyi évadot adunk hozzá, ahány lépést megtettünk.
        """
        if self._settings is None or not self._settings.enable_anilist:
            return None

        await self._load_index()

        anilist_id = self._fallback_index.get((source.lower(), str(external_id)))
        if anilist_id is None:
            return None

        if anilist_id in self._prequel_cache:
            return self._prequel_cache[anilist_id]

        resolved = await self._walk_prequels(anilist_id)
        self._prequel_cache[anilist_id] = resolved

        if resolved is not None:
            logger.info(
                "A(z) %s:%s bejegyzésnek nincs IMDb leképezése; az előzmény "
                "láncon a(z) %s %s. évadaként oldottuk fel.",
                source,
                external_id,
                resolved.imdb_id,
                resolved.season,
            )

        return resolved

    async def _walk_prequels(self, anilist_id: int) -> AnimeMapping | None:
        """
        Visszalépkedés az előzmény láncon az első leképezhető bejegyzésig.

        Annyi évadot adunk hozzá, ahány lépést megtettünk.
        """
        index = await self._load_index()
        current = anilist_id

        for depth in range(1, _MAX_PREQUEL_DEPTH + 1):
            prequel = await self._fetch_prequel(current)
            if prequel is None:
                return None

            base = index.get(("anilist", str(prequel)))
            if base is None:
                current = prequel
                continue

            if base.season is None:
                # Folytatólagos sorszámozású bejegyzés (pl. One Piece): itt az
                # "évad + n" ugrás értelmetlen, ezért inkább nem tippelünk.
                return None

            season = base.season + depth
            if not await self._season_exists(base.imdb_id, season):
                return None

            return AnimeMapping(imdb_id=base.imdb_id, season=season)

        return None

    async def _season_exists(self, imdb_id: str, season: int) -> bool:
        """Igaz, ha a Cinemeta ismeri az évadot - vagy ha nem tudjuk ellenőrizni."""
        season_map = await self._season_map(imdb_id)
        if season_map is None or season_map.is_empty:
            return True
        return season in season_map.seasons

    async def _fetch_prequel(self, anilist_id: int) -> int | None:
        """A megadott AniList bejegyzés előzményének azonosítója."""
        if self._settings is None:
            return None

        client = await self._get_http_client()

        try:
            response = await client.post(
                self._settings.anilist_url,
                json={"query": _PREQUEL_QUERY, "variables": {"id": anilist_id}},
                headers={"Content-Type": "application/json"},
            )
        except (httpx.TimeoutException, httpx.TransportError) as error:
            logger.info("AniList nem érhető el: %s", error)
            return None
        except Exception:
            logger.exception("Váratlan AniList hiba az előzmény lekérdezésekor.")
            return None

        if response.status_code != httpx.codes.OK:
            return None

        try:
            media = response.json()["data"]["Media"]
        except Exception:
            return None

        return _prequel_id(media) if isinstance(media, dict) else None

    # --- Cím szerinti feloldás ---

    async def _resolve_via_title(
        self,
        source: str,
        external_id: str,
    ) -> AnimeMapping | None:
        """
        Leképezés a sorozat címén keresztül.

        Az adathalmaz egy frissen indult sorozatot gyakran több, egymásra nem
        hivatkozó bejegyzésre bont: az egyikben csak az AniList, a másikban
        csak a Kitsu/MAL, a harmadikban csak az IMDb azonosító szerepel. Nincs
        közös kulcs, amin az előzmény lánc elindulhatna - és előzmény sincs,
        mert első évadról van szó. A címek viszont mindhárom bejegyzésben
        ugyanarra a sorozatra mutatnak: az AniList címeire a Cinemeta
        katalógusában rákeresve megkapjuk az IMDb azonosítót.
        """
        if self._settings is None or not self._settings.enable_anilist:
            return None

        await self._load_index()

        key = (source.lower(), str(external_id))
        reference = self._unmapped_index.get(key)
        if reference is None:
            return None

        if key in self._title_cache:
            return self._title_cache[key]

        resolved = await self._lookup_by_title(reference)
        self._title_cache[key] = resolved

        if resolved is not None:
            logger.info(
                "A(z) %s:%s bejegyzésnek nincs IMDb leképezése; a cím alapján "
                "a(z) %s azonosítóra oldottuk fel (évad: %s).",
                source,
                external_id,
                resolved.imdb_id,
                resolved.season,
            )

        return resolved

    async def _lookup_by_title(self, reference: UnmappedEntry) -> AnimeMapping | None:
        media = await self._fetch_anilist_media(reference)
        if not media:
            return None

        titles = _media_titles(media)
        if not titles:
            return None

        # Évadjelölést viselő címnél nem tippelünk: a Cinemeta keresője a
        # sorozat alapbejegyzését adná vissza, amiből nem derül ki a keresett
        # évad. Az ilyen eseteket az előzmény lánc kezeli.
        if any(has_season_marker(title) for title in titles):
            return None

        anilist_id = media.get("id")

        # A cím nem mindig árulja el az évadot ("Kimetsu no Yaiba: Katanakaji
        # no Sato-hen"). Ha a bejegyzésnek van előzménye, akkor nem első
        # évadról van szó, és a cím szerinti keresés az alapbejegyzésre - vagyis
        # rossz évadra - vinne. Ilyenkor az előzmény láncon lépkedünk vissza.
        if _prequel_id(media) is not None:
            if not isinstance(anilist_id, int):
                return None
            return await self._walk_prequels(anilist_id)

        year = (media.get("startDate") or {}).get("year")
        media_type = "movie" if media.get("format") == "MOVIE" else "series"

        imdb_id = await self._search_cinemeta(
            titles,
            year if isinstance(year, int) else None,
            media_type,
        )
        if imdb_id is None:
            return None

        season, episode_offset = self._imdb_seasons.get(imdb_id, (1, 0))

        if season is not None and not await self._season_exists(imdb_id, season):
            return None

        # A megtalált AniList azonosítót a metaadat feloldó is használja: így a
        # kereshető címeket pontos azonosítóval kéri le, nem cím szerinti
        # kereséssel.
        if isinstance(anilist_id, int):
            self._anilist_index.setdefault(imdb_id, {}).setdefault(season, anilist_id)

        return AnimeMapping(
            imdb_id=imdb_id,
            season=season,
            episode_offset=episode_offset,
        )

    async def _fetch_anilist_media(
        self,
        reference: UnmappedEntry,
    ) -> dict[str, Any] | None:
        """A bejegyzés címei az AniList azonosító vagy a MAL azonosító alapján."""
        if self._settings is None:
            return None

        # Csak a kitöltött azonosítót küldjük: az AniList a kifejezetten null
        # értékű szűrőt is figyelembe veszi, és "Not Found" hibát ad.
        if reference.anilist_id is not None:
            variables: dict[str, Any] = {"id": reference.anilist_id}
        elif reference.mal_id is not None:
            variables = {"idMal": reference.mal_id}
        else:
            return None

        client = await self._get_http_client()

        try:
            response = await client.post(
                self._settings.anilist_url,
                json={"query": _TITLE_QUERY, "variables": variables},
                headers={"Content-Type": "application/json"},
            )
        except (httpx.TimeoutException, httpx.TransportError) as error:
            logger.info("AniList nem érhető el: %s", error)
            return None
        except Exception:
            logger.exception("Váratlan AniList hiba a címek lekérdezésekor.")
            return None

        if response.status_code != httpx.codes.OK:
            return None

        try:
            media = response.json()["data"]["Media"]
        except Exception:
            return None

        return media if isinstance(media, dict) else None

    async def _search_cinemeta(
        self,
        titles: tuple[str, ...],
        year: int | None,
        media_type: str,
    ) -> str | None:
        """A címekre leginkább illeszkedő Cinemeta bejegyzés IMDb azonosítója."""
        if self._settings is None:
            return None

        client = await self._get_http_client()
        base = self._settings.cinemeta_url

        for title in _searchable_titles(titles)[:_TITLE_SEARCH_LIMIT]:
            url = f"{base}/catalog/{media_type}/top/search={quote(title)}.json"

            try:
                response = await client.get(url)
            except (httpx.TimeoutException, httpx.TransportError) as error:
                logger.info("Cinemeta nem érhető el (%s): %s", url, error)
                return None
            except Exception:
                logger.exception("Váratlan Cinemeta hiba: %s", url)
                return None

            if response.status_code != httpx.codes.OK:
                continue

            try:
                metas = response.json().get("metas") or []
            except Exception:
                continue

            imdb_id = _first_matching_meta(metas, titles, year)
            if imdb_id is not None:
                return imdb_id

        return None

    async def _get_http_client(self) -> httpx.AsyncClient:
        """Közös kliens az AniList és a Cinemeta lekérdezésekhez."""
        if self._http_client is None:
            timeout = self._settings.timeout if self._settings else 12.0
            self._http_client = httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=True,
                headers={"Accept": "application/json"},
            )
        return self._http_client

    async def close(self) -> None:
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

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
