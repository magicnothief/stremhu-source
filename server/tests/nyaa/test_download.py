"""
A .torrent letöltés tükrök közti átváltásának tesztjei.

Egyes Nyaa tükrök (nyaa.one / nyaa.media) RSS-éből hiányzik a `<link>` elem,
és a saját `/download/` útvonaluk 404-et ad - a torrenteket a nyaa.si szolgálja
ki. Ezért a letöltésnél is végig kell próbálni a tükröket.
"""

import asyncio

import pytest

from app.modules.indexer_definitions.integrations.nyaa import NyaaIndexerDefinition
from app.modules.indexer_definitions.integrations.nyaa.settings import (
    DEFAULT_DOWNLOAD_MIRRORS,
    DEFAULT_MIRRORS,
    override_settings,
)

TORRENT_BYTES = b"d8:announce20:http://tracker.test" + b"x" * 100 + b"e"
HTML_ERROR_PAGE = b"<html><body>404 Not Found</body></html>"


class _StubResponse:
    def __init__(self, status_code: int, content: bytes):
        self.status_code = status_code
        self.content = content


Behaviour = bytes | int | Exception


class _StubClient:
    def __init__(self, behaviours: dict[str, Behaviour]):
        self._behaviours = behaviours
        self.calls: list[str] = []

    async def get(self, url: str, **kwargs):
        self.calls.append(url)
        for prefix, behaviour in self._behaviours.items():
            if url.startswith(prefix):
                if isinstance(behaviour, Exception):
                    raise behaviour
                if isinstance(behaviour, int):
                    return _StubResponse(behaviour, HTML_ERROR_PAGE)
                return _StubResponse(200, behaviour)
        return _StubResponse(404, HTML_ERROR_PAGE)


def _provider(behaviours: dict[str, Behaviour], **settings) -> NyaaIndexerDefinition:
    override_settings(**settings)
    provider = NyaaIndexerDefinition()
    provider._client = _StubClient(behaviours)  # type: ignore[assignment]
    return provider


def _close(provider: NyaaIndexerDefinition) -> None:
    asyncio.run(provider._metadata.close())


def test_canonical_mirrors_are_separated_by_role():
    """
    A keresés és a letöltés más tükröket igényel:
    a nyaa.one keresésre jó, de nem szolgál ki .torrent-et.
    """
    assert DEFAULT_MIRRORS[0] == "https://nyaa.si"
    assert DEFAULT_DOWNLOAD_MIRRORS[0] == "https://nyaa.si"
    assert "https://nyaa.one" not in DEFAULT_DOWNLOAD_MIRRORS


def test_download_candidates_cover_every_mirror():
    provider = _provider({}, download_mirrors=("https://a.test", "https://b.test"))
    try:
        candidates = provider._download_candidates(
            "https://a.test/download/123.torrent"
        )
    finally:
        _close(provider)

    assert candidates[0] == "https://a.test/download/123.torrent"
    assert "https://b.test/download/123.torrent" in candidates
    # Nincs duplikátum
    assert len(candidates) == len(set(candidates))


def test_download_falls_back_to_another_mirror_on_404():
    """Ez a hiba fordult elő élesben: a tükör RSS-e link nélkül jött, és a
    belőle összerakott /download/ útvonal 404-et adott."""
    client = {
        "https://broken.test": 404,
        "https://good.test": TORRENT_BYTES,
    }
    provider = _provider(
        client, download_mirrors=("https://broken.test", "https://good.test")
    )
    try:
        content = asyncio.run(
            provider.download_torrent("https://broken.test/download/2148063.torrent")
        )
    finally:
        _close(provider)

    assert content == TORRENT_BYTES
    assert provider._client.calls == [  # type: ignore[attr-defined]
        "https://broken.test/download/2148063.torrent",
        "https://good.test/download/2148063.torrent",
    ]


def test_download_rejects_html_served_with_200():
    """Egy tükör 200-as kóddal is kiszolgálhat hibaoldalt."""
    provider = _provider(
        {
            "https://liar.test": HTML_ERROR_PAGE,
            "https://good.test": TORRENT_BYTES,
        },
        download_mirrors=("https://liar.test", "https://good.test"),
    )
    try:
        content = asyncio.run(
            provider.download_torrent("https://liar.test/download/1.torrent")
        )
    finally:
        _close(provider)

    assert content == TORRENT_BYTES


def test_download_survives_transport_errors():
    provider = _provider(
        {
            "https://dead.test": OSError("nincs kapcsolat"),
            "https://good.test": TORRENT_BYTES,
        },
        download_mirrors=("https://dead.test", "https://good.test"),
    )
    try:
        content = asyncio.run(
            provider.download_torrent("https://dead.test/download/1.torrent")
        )
    finally:
        _close(provider)

    assert content == TORRENT_BYTES


def test_download_rejects_truncated_content():
    """Csonka letöltés: a bencode szótár nem záródik le."""
    provider = _provider(
        {
            "https://short.test": TORRENT_BYTES[:-1],
            "https://good.test": TORRENT_BYTES,
        },
        download_mirrors=("https://short.test", "https://good.test"),
    )
    try:
        content = asyncio.run(
            provider.download_torrent("https://short.test/download/1.torrent")
        )
    finally:
        _close(provider)

    assert content == TORRENT_BYTES


def test_download_raises_when_every_mirror_fails():
    provider = _provider(
        {"https://a.test": 404, "https://b.test": 500},
        download_mirrors=("https://a.test", "https://b.test"),
    )
    try:
        with pytest.raises(Exception, match="Nem sikerült letölteni"):
            asyncio.run(provider.download_torrent("https://a.test/download/1.torrent"))
    finally:
        _close(provider)
