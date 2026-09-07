"""RSS feldolgozás és tükör-váltás tesztjei."""

import asyncio
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import escape

import httpx
import pytest

from app.modules.indexer_definitions.integrations.nyaa.rss import (
    NyaaRssClient,
    NyaaUnavailableException,
    parse_published,
    parse_rss,
    parse_size,
)
from app.modules.indexer_definitions.integrations.nyaa.settings import NyaaSettings

SAMPLE_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss xmlns:nyaa="https://nyaa.si/xmlns/nyaa" version="2.0">
  <channel>
    <title>Nyaa</title>
    <item>
      <title>[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC12345].mkv</title>
      <link>https://nyaa.si/download/1234567.torrent</link>
      <guid isPermaLink="true">https://nyaa.si/view/1234567</guid>
      <nyaa:seeders>1234</nyaa:seeders>
      <nyaa:leechers>12</nyaa:leechers>
      <nyaa:downloads>4567</nyaa:downloads>
      <nyaa:infoHash>07A748304E430ED0367E293CAB7C3F0D8D89175E</nyaa:infoHash>
      <nyaa:categoryId>1_2</nyaa:categoryId>
      <nyaa:category>Anime - English-translated</nyaa:category>
      <nyaa:size>1.4 GiB</nyaa:size>
      <nyaa:trusted>Yes</nyaa:trusted>
      <nyaa:remake>No</nyaa:remake>
      <pubDate>Sun, 24 Dec 2023 15:04:05 -0000</pubDate>
    </item>
    <item>
      <title>[ToonsHub] Sousou no Frieren S02E05 1080p CR WEB-DL AAC2.0 H.264</title>
      <link>https://nyaa.si/download/7654321.torrent</link>
      <guid isPermaLink="true">https://nyaa.si/view/7654321</guid>
      <nyaa:seeders>42</nyaa:seeders>
      <nyaa:size>700.5 MiB</nyaa:size>
      <nyaa:categoryId>1_2</nyaa:categoryId>
    </item>
  </channel>
</rss>
"""


class _StubResponse:
    def __init__(self, status_code: int, text: str, url: str):
        self.status_code = status_code
        self.text = text
        self.url = url


def _echo_query(payload: str, url: str) -> str:
    """
    A nyaa.si a keresett kifejezést visszaírja a csatorna címébe. A kliens
    ebből ellenőrzi, hogy a tükör tényleg a keresésre válaszolt-e, ezért a
    válaszokat itt is így állítjuk elő.
    """
    query = parse_qs(urlparse(url).query).get("q", [""])[0]
    if not query:
        return payload

    return payload.replace(
        "<title>Nyaa</title>",
        f'<title>Nyaa - "{escape(query)}" - Torrent File RSS</title>',
        1,
    )


class _StubClient:
    """Minimális httpx.AsyncClient helyettesítő."""

    def __init__(self, behaviours: dict[str, object]):
        self._behaviours = behaviours
        self.calls: list[str] = []

    async def get(self, url: str, **kwargs):
        self.calls.append(url)
        for prefix, behaviour in self._behaviours.items():
            if url.startswith(prefix):
                if isinstance(behaviour, Exception):
                    raise behaviour
                if isinstance(behaviour, int):
                    return _StubResponse(behaviour, "", url)
                return _StubResponse(200, _echo_query(str(behaviour), url), url)
        raise httpx.ConnectError(f"nincs beállítva: {url}")


def test_parse_rss_extracts_all_fields():
    torrents = parse_rss(SAMPLE_RSS, "https://nyaa.si")

    assert len(torrents) == 2

    first = torrents[0]
    assert first.torrent_id == "1234567"
    assert first.download_url == "https://nyaa.si/download/1234567.torrent"
    assert first.view_url == "https://nyaa.si/view/1234567"
    assert first.seeders == 1234
    assert first.leechers == 12
    assert first.info_hash == "07a748304e430ed0367e293cab7c3f0d8d89175e"
    assert first.size_bytes == int(1.4 * 1024**3)
    assert first.category_id == "1_2"
    assert first.trusted is True
    assert first.remake is False

    # Hiányzó mezők nem okoznak hibát
    assert torrents[1].seeders == 42
    assert torrents[1].leechers == 0
    assert torrents[1].info_hash is None


def test_parse_rss_works_with_other_mirror_namespace():
    """A tükrök saját névtér URI-t használnak (nyaa.media vs nyaa.si)."""
    payload = SAMPLE_RSS.replace(
        "https://nyaa.si/xmlns/nyaa", "https://nyaa.media/xmlns/nyaa"
    )
    torrents = parse_rss(payload, "https://nyaa.media")

    assert len(torrents) == 2
    assert torrents[0].seeders == 1234


def test_parse_rss_rejects_malformed_payload():
    with pytest.raises(NyaaUnavailableException):
        parse_rss("<html><body>Cloudflare", "https://nyaa.si")


def test_parse_rss_rejects_non_rss_document():
    """200-as kóddal érkező kihívás-oldal nem "üres találat", hanem hiba."""
    with pytest.raises(NyaaUnavailableException):
        parse_rss("<html><body>Just a moment...</body></html>", "https://nyaa.si")


def test_parse_rss_accepts_empty_channel():
    payload = '<rss version="2.0"><channel><title>Nyaa</title></channel></rss>'
    assert parse_rss(payload, "https://nyaa.si") == []


def test_search_falls_back_when_mirror_serves_challenge_page():
    client = _StubClient(
        {
            "https://first.invalid": "<html><body>Just a moment...</body></html>",
            "https://second.invalid": SAMPLE_RSS,
        }
    )
    rss = NyaaRssClient(_settings(), client)  # type: ignore[arg-type]

    assert len(asyncio.run(rss.search("frieren"))) == 2


def test_parse_rss_skips_items_without_identifier():
    payload = """<rss version="2.0"><channel>
      <item><title>Cím azonosító nélkül</title></item>
    </channel></rss>"""
    assert parse_rss(payload, "https://nyaa.si") == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.4 GiB", int(1.4 * 1024**3)),
        ("700.5 MiB", int(700.5 * 1024**2)),
        ("5.7 GiB", int(5.7 * 1024**3)),
        ("nincs méret", None),
        (None, None),
    ],
)
def test_parse_size(value, expected):
    assert parse_size(value) == expected


def _settings(**changes) -> NyaaSettings:
    return NyaaSettings(
        mirrors=("https://first.invalid", "https://second.invalid"),
        max_retries=0,
        timeout=1.0,
        **changes,
    )


def test_search_falls_back_to_next_mirror_on_timeout():
    client = _StubClient(
        {
            "https://first.invalid": httpx.ConnectTimeout("időtúllépés"),
            "https://second.invalid": SAMPLE_RSS,
        }
    )
    rss = NyaaRssClient(_settings(), client)  # type: ignore[arg-type]

    torrents = asyncio.run(rss.search("frieren"))

    assert len(torrents) == 2
    assert rss.active_mirror == "https://second.invalid"
    assert client.calls[0].startswith("https://first.invalid")
    assert client.calls[1].startswith("https://second.invalid")


def test_search_falls_back_on_server_error():
    client = _StubClient(
        {
            "https://first.invalid": 503,
            "https://second.invalid": SAMPLE_RSS,
        }
    )
    rss = NyaaRssClient(_settings(), client)  # type: ignore[arg-type]

    assert len(asyncio.run(rss.search("frieren"))) == 2


def test_search_raises_when_every_mirror_fails():
    client = _StubClient(
        {
            "https://first.invalid": httpx.ConnectError("nincs kapcsolat"),
            "https://second.invalid": httpx.ConnectError("nincs kapcsolat"),
        }
    )
    rss = NyaaRssClient(_settings(), client)  # type: ignore[arg-type]

    with pytest.raises(NyaaUnavailableException):
        asyncio.run(rss.search("frieren"))


def test_search_builds_expected_query():
    client = _StubClient({"https://first.invalid": SAMPLE_RSS})
    rss = NyaaRssClient(_settings(), client)  # type: ignore[arg-type]

    asyncio.run(rss.search("sousou no frieren", category="1_2"))

    url = client.calls[0]
    assert "page=rss" in url
    assert "q=sousou+no+frieren" in url
    assert "c=1_2" in url
    assert "f=0" in url


def test_trusted_only_sets_filter_flag():
    client = _StubClient({"https://first.invalid": SAMPLE_RSS})
    rss = NyaaRssClient(_settings(trusted_only=True), client)  # type: ignore[arg-type]

    asyncio.run(rss.search("frieren"))

    assert "f=2" in client.calls[0]


GENERIC_FEED = SAMPLE_RSS.replace(
    "<title>Nyaa</title>",
    "<title>Nyaa – Anime, Manga &amp; Music Torrent Index</title>",
)


def test_parse_rss_rejects_feed_that_ignores_the_query():
    """
    A nyaa.one / nyaa.media 200-as kóddal, érvényes RSS-sel válaszol, de a `q`
    paramétert figyelmen kívül hagyja: a legfrissebb feltöltések általános
    listáját adja vissza. Ez nem találat, hanem hibás tükör.
    """
    with pytest.raises(NyaaUnavailableException):
        parse_rss(GENERIC_FEED, "https://nyaa.media", query="sousou no frieren")


def test_parse_rss_accepts_feed_that_echoes_the_query():
    payload = _echo_query(SAMPLE_RSS, "https://nyaa.si/?q=sousou+no+frieren")

    assert len(parse_rss(payload, "https://nyaa.si", query="sousou no frieren")) == 2


def test_parse_rss_accepts_feed_without_channel_title():
    """Cím híján nem tudjuk megítélni a választ, ezért elfogadjuk."""
    payload = SAMPLE_RSS.replace("<title>Nyaa</title>", "")

    assert len(parse_rss(payload, "https://nyaa.si", query="frieren")) == 2


def test_search_falls_back_when_mirror_ignores_the_query():
    client = _StubClient(
        {
            "https://first.invalid": GENERIC_FEED,
            "https://second.invalid": SAMPLE_RSS,
        }
    )
    rss = NyaaRssClient(_settings(), client)  # type: ignore[arg-type]

    assert len(asyncio.run(rss.search("frieren"))) == 2
    assert rss.active_mirror == "https://second.invalid"


# ──────────────────────────────────────────────
# Feltöltési idő
# ──────────────────────────────────────────────


def test_pub_date_is_parsed_into_utc():
    torrents = parse_rss(SAMPLE_RSS, "https://nyaa.si")

    assert torrents[0].published_at == datetime(
        2023, 12, 24, 15, 4, 5, tzinfo=timezone.utc
    )


def test_missing_pub_date_is_none():
    torrents = parse_rss(SAMPLE_RSS, "https://nyaa.si")

    assert torrents[1].published_at is None


def test_parse_published_normalises_to_utc():
    parsed = parse_published("Sun, 24 Dec 2023 16:04:05 +0100")

    assert parsed == datetime(2023, 12, 24, 15, 4, 5, tzinfo=timezone.utc)


def test_parse_published_assumes_utc_without_a_zone():
    parsed = parse_published("Sun, 24 Dec 2023 15:04:05")

    assert parsed == datetime(2023, 12, 24, 15, 4, 5, tzinfo=timezone.utc)


@pytest.mark.parametrize("value", ["", None, "nem dátum", "2023-12-24"])
def test_parse_published_returns_none_for_unusable_input(value):
    assert parse_published(value) is None
