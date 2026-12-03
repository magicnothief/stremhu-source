"""
Nyaa RSS kliens.

A Nyaa a keresési találatokat RSS-ben is kiszolgálja, ami stabilabb, mint a
HTML szerkezet: a `nyaa:` névtérben megkapjuk a seedereket, az info hash-t,
a méretet és a kategóriát is.

A domain gyakran költözik (nyaa.one -> nyaa.media -> ...), ezért több tükröt
tartunk nyilván, és hiba esetén automatikusan a következőre lépünk.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urljoin
from xml.etree import ElementTree

import httpx
from aiolimiter import AsyncLimiter

from app.modules.indexer_definitions.integrations.nyaa.settings import NyaaSettings

logger = logging.getLogger("NyaaRss")

_VIEW_ID_RE = re.compile(r"/view/(\d+)")
_DOWNLOAD_ID_RE = re.compile(r"/download/(\d+)")
_SIZE_RE = re.compile(r"([\d.]+)\s*([KMGT]i?B)", re.IGNORECASE)

_SIZE_MULTIPLIERS = {
    "b": 1,
    "kb": 1024,
    "kib": 1024,
    "mb": 1024**2,
    "mib": 1024**2,
    "gb": 1024**3,
    "gib": 1024**3,
    "tb": 1024**4,
    "tib": 1024**4,
}


_MAX_RATE_LIMIT_RETRIES = 3


def retry_after(response, attempt: int) -> float:
    """A 429 utáni várakozás: a szerver kérése, vagy exponenciális visszalépés."""
    header = None
    try:
        header = response.headers.get("Retry-After")
    except Exception:
        header = None

    if header:
        try:
            return max(0.1, min(float(header), 10.0))
        except (TypeError, ValueError):
            pass

    return min(0.4 * (2 ** (attempt - 1)), 4.0)


class NyaaUnavailableException(Exception):
    """Egyik Nyaa tükör sem válaszolt."""


@dataclass(frozen=True)
class NyaaTorrent:
    """Egy Nyaa RSS találat nyers adatai."""

    torrent_id: str
    title: str
    download_url: str
    view_url: str
    info_hash: str | None
    seeders: int
    leechers: int
    downloads: int
    size_bytes: int | None
    category_id: str
    category: str
    trusted: bool
    remake: bool

    published_at: datetime | None = None
    """A feltöltés ideje (UTC). Ebből derül ki, hogy a kiadás egyáltalán
    tartalmazhatja-e a kért epizódot - lásd `AirDates`."""


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ElementTree.Element, name: str) -> str | None:
    for child in element:
        if _local_name(child.tag) == name:
            return (child.text or "").strip() or None
    return None


def parse_published(value: str | None) -> datetime | None:
    """RSS `pubDate` (RFC 2822) -> UTC datetime."""
    if not value:
        return None

    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None

    if parsed is None:
        return None

    # Időzóna nélküli dátumot UTC-ként értelmezünk: a Nyaa UTC-ben közöl.
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


def _to_int(value: str | None, fallback: int = 0) -> int:
    try:
        return int((value or "").strip())
    except (TypeError, ValueError):
        return fallback


def parse_size(value: str | None) -> int | None:
    """'5.7 GiB' -> bájt."""
    if not value:
        return None
    match = _SIZE_RE.search(value)
    if not match:
        return None
    try:
        amount = float(match.group(1))
    except ValueError:
        return None
    multiplier = _SIZE_MULTIPLIERS.get(match.group(2).lower())
    if not multiplier:
        return None
    return int(amount * multiplier)


def _channel_title(root: ElementTree.Element) -> str | None:
    """A csatorna címe, azaz az első `title` az első `item` előtt."""
    for element in root.iter():
        name = _local_name(element.tag)
        if name == "item":
            break
        if name == "title":
            return (element.text or "").strip()
    return None


def parse_rss(
    payload: str,
    base_url: str,
    download_base: str | None = None,
    query: str | None = None,
) -> list[NyaaTorrent]:
    """
    RSS válasz feldolgozása `NyaaTorrent` listává.

    Néhány tükör (nyaa.one / nyaa.media) RSS-éből hiányzik a `<link>` elem, és
    a saját `/download/` útvonaluk 404-et ad. Ilyenkor a letöltési URL-t a
    `download_base` hosztra építjük, hogy ne pazaroljunk el egy kérést
    torrentenként.
    """
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as error:
        raise NyaaUnavailableException(f"Érvénytelen Nyaa RSS válasz: {error}")

    # Egy tükör 200-as kóddal is kiszolgálhat Cloudflare kihívás- vagy hibaoldalt.
    # Ezt hibaként kezeljük, hogy a hívó a következő tükörre lépjen, és ne
    # nézzük üres találatlistának.
    if _local_name(root.tag).lower() not in ("rss", "feed"):
        raise NyaaUnavailableException(
            f"A válasz nem RSS csatorna (gyökérelem: {_local_name(root.tag)})."
        )

    # Egyes tükrök (nyaa.one -> nyaa.media) 200-as kóddal, érvényes RSS-sel
    # válaszolnak, de a `q` paramétert figyelmen kívül hagyják: a legfrissebb
    # feltöltések általános listáját adják vissza. Ez rosszabb az üres
    # találatnál, mert a keresésbe idegen torrentek kerülnének, a hibát pedig
    # semmi nem jelezné. A nyaa.si a keresett kifejezést visszaírja a csatorna
    # címébe, így ebből látszik, hogy tényleg a keresésre válaszolt-e.
    if query:
        channel_title = _channel_title(root)
        if channel_title and query.lower() not in channel_title.lower():
            raise NyaaUnavailableException(
                f"A tükör nem a keresésre válaszolt (csatorna: {channel_title!r})."
            )

    torrents: list[NyaaTorrent] = []

    for item in root.iter():
        if _local_name(item.tag) != "item":
            continue

        title = _child_text(item, "title")
        link = _child_text(item, "link")
        guid = _child_text(item, "guid")

        if not title:
            continue

        identifier = None
        for source in (guid, link):
            if not source:
                continue
            match = _VIEW_ID_RE.search(source) or _DOWNLOAD_ID_RE.search(source)
            if match:
                identifier = match.group(1)
                break

        if not identifier:
            continue

        download_url = link or urljoin(
            download_base or base_url, f"/download/{identifier}.torrent"
        )

        torrents.append(
            NyaaTorrent(
                torrent_id=identifier,
                title=title,
                download_url=download_url,
                view_url=guid or urljoin(base_url, f"/view/{identifier}"),
                info_hash=(_child_text(item, "infoHash") or "").lower() or None,
                seeders=_to_int(_child_text(item, "seeders")),
                leechers=_to_int(_child_text(item, "leechers")),
                downloads=_to_int(_child_text(item, "downloads")),
                size_bytes=parse_size(_child_text(item, "size")),
                category_id=_child_text(item, "categoryId") or "",
                category=_child_text(item, "category") or "",
                trusted=(_child_text(item, "trusted") or "").lower() == "yes",
                remake=(_child_text(item, "remake") or "").lower() == "yes",
                published_at=parse_published(_child_text(item, "pubDate")),
            )
        )

    return torrents


class NyaaRssClient:
    """Keresés a Nyaa RSS végponton, automatikus tükör-váltással."""

    def __init__(
        self,
        settings: NyaaSettings,
        client: httpx.AsyncClient,
        limiter: AsyncLimiter | None = None,
    ):
        self._settings = settings
        self._client = client
        self._limiter = limiter
        self._mirrors = list(settings.mirrors) or ["https://nyaa.si"]
        self._download_base = (
            settings.download_mirrors[0] if settings.download_mirrors else None
        )
        self._active = 0

    @property
    def active_mirror(self) -> str:
        return self._mirrors[self._active % len(self._mirrors)]

    def _rotate(self) -> None:
        self._active = (self._active + 1) % len(self._mirrors)

    async def search(
        self,
        query: str,
        category: str = "1_2",
        page: int | None = None,
        mirror_index: int | None = None,
    ) -> list[NyaaTorrent]:
        """
        Keresés. A `mirror_index` megadásával a hívó eloszthatja a
        lekérdezéseket a tükrök között: minden tükör külön sorosítja a
        kéréseket, így párhuzamosan gyorsabb, mint egyetlen tükrön.
        """
        params: dict[str, str] = {
            "page": "rss",
            "q": query,
            "c": category,
            "f": "2" if self._settings.trusted_only else "0",
        }
        if page and page > 1:
            params["p"] = str(page)

        return await self._search_with_fallback(
            f"/?{urlencode(params)}", mirror_index, query=query
        )

    def _mirror_order(self, start_index: int | None) -> list[int]:
        """A tükrök bejárási sorrendje a megadott kezdőponttól."""
        count = len(self._mirrors)
        start = (self._active if start_index is None else start_index) % count
        return [(start + offset) % count for offset in range(count)]

    async def _search_with_fallback(
        self,
        path: str,
        start_index: int | None = None,
        query: str | None = None,
    ) -> list[NyaaTorrent]:
        """Lekérés az aktív tükörről; hiba esetén a következőre lép."""
        errors: list[str] = []
        rate_limited = 0
        order = self._mirror_order(start_index)
        position = 0

        # A `position` csak hibánál lép tovább, a 429-es újrapróbálkozások
        # száma pedig korlátos, így a ciklus biztosan véget ér.
        while position < len(order):
            base_url = self._mirrors[order[position]]
            url = urljoin(base_url, path)

            try:
                if self._limiter is not None:
                    async with self._limiter:
                        response = await self._client.get(
                            url, timeout=self._settings.timeout
                        )
                else:
                    response = await self._client.get(
                        url, timeout=self._settings.timeout
                    )
            except (httpx.TimeoutException, httpx.TransportError) as error:
                errors.append(f"{base_url}: {type(error).__name__}")
                logger.warning("Nyaa tükör nem elérhető (%s): %s", base_url, error)
                position += 1
                continue

            # A 429 nem a tükör hibája, hanem sebességkorlát: ugyanazon a
            # tükrön várunk egy kicsit, nem váltunk másikra.
            if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
                if rate_limited < _MAX_RATE_LIMIT_RETRIES:
                    rate_limited += 1
                    await asyncio.sleep(retry_after(response, rate_limited))
                    continue
                errors.append(f"{base_url}: HTTP 429")
                position += 1
                continue

            if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
                errors.append(f"{base_url}: HTTP {response.status_code}")
                position += 1
                continue

            if response.status_code != httpx.codes.OK:
                errors.append(f"{base_url}: HTTP {response.status_code}")
                logger.warning(
                    "Váratlan Nyaa válaszkód (%s): %s", base_url, response.status_code
                )
                position += 1
                continue

            try:
                self._active = order[position]
                return parse_rss(
                    response.text,
                    str(response.url),
                    download_base=self._download_base,
                    query=query,
                )
            except NyaaUnavailableException as error:
                errors.append(f"{base_url}: {error}")
                logger.warning(
                    "Feldolgozhatatlan Nyaa válasz (%s): %s", base_url, error
                )
                position += 1
                continue

        raise NyaaUnavailableException(
            "A Nyaa egyik tükre sem érhető el (" + ", ".join(errors[:4]) + ")."
        )
