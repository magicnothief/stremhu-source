import asyncio
from types import SimpleNamespace
from typing import Any, cast

from app.modules.relay.entities import WARM_PIECE_DEADLINE_MS, File, Torrent
from app.modules.stream import preload

PIECE = 1024 * 1024


class FakeHandle:
    def __init__(self, have: set[int] | None = None) -> None:
        self.have = have or set()

    def have_piece(self, piece_index: int) -> bool:
        return piece_index in self.have


class FakeService:
    def __init__(self) -> None:
        self.triggered: list[str] = []

    def trigger_priority_update(self, info_hash: str) -> None:
        self.triggered.append(info_hash)


def make_torrent(file_offset: int, file_size: int, have: set[int] | None = None):
    """Egyfájlos torrent a libtorrent session nélkül."""
    handle = FakeHandle(have)
    service = FakeService()
    torrent = object.__new__(Torrent)
    torrent.torrent_handle = cast(Any, handle)
    torrent.service = cast(Any, service)
    torrent.info_hash = "a" * 40
    torrent.piece_size = PIECE
    torrent.warm_pieces = set()
    torrent.critical_piece_count = 1
    torrent.prefetch_piece_count = 4

    file = object.__new__(File)
    file.torrent = torrent
    file.offset = file_offset
    file.size = file_size
    file.start_piece_index = file_offset // PIECE
    file.end_piece_index = (file_offset + file_size - 1) // PIECE
    file.streams = {}
    torrent.files = {0: file}
    return torrent, handle, service


def test_warm_file_marks_head_and_tail_pieces_of_the_file():
    # Batch közepén álló fájl: a 10,5 MiB-os eltolás miatt a darabhatárok
    # nem esnek egybe a fájl határaival.
    torrent, _, service = make_torrent(
        file_offset=10 * PIECE + PIECE // 2, file_size=100 * PIECE
    )

    assert torrent.warm_file(0, head_bytes=2 * PIECE, tail_bytes=PIECE)

    # Fej: 10,5 MiB .. 12,5 MiB -> 10, 11, 12. darab.
    # Vég: 109,5 MiB .. 110,5 MiB -> 109, 110. darab.
    assert torrent.warm_pieces == {10, 11, 12, 109, 110}
    assert service.triggered == ["a" * 40]


def test_warm_file_skips_pieces_already_on_disk():
    torrent, _, _ = make_torrent(file_offset=0, file_size=50 * PIECE, have={0, 49})

    torrent.warm_file(0, head_bytes=2 * PIECE, tail_bytes=PIECE)

    assert torrent.warm_pieces == {1}


def test_warm_file_rejects_unknown_file():
    torrent, _, _ = make_torrent(file_offset=0, file_size=PIECE)

    assert not torrent.warm_file(5, head_bytes=PIECE, tail_bytes=PIECE)
    assert torrent.warm_pieces == set()


def test_warm_deadlines_yield_to_stream_pieces_and_drop_finished_ones():
    torrent, handle, _ = make_torrent(file_offset=0, file_size=50 * PIECE)
    torrent.warm_pieces = {0, 1, 49}

    handle.have.add(1)
    deadlines = torrent.get_deadlines()

    assert deadlines == {0: WARM_PIECE_DEADLINE_MS, 49: WARM_PIECE_DEADLINE_MS}
    assert torrent.warm_pieces == {0, 49}
    # Egy futó stream sürgősebb darabjai mindig megelőzik az előtöltést.
    assert WARM_PIECE_DEADLINE_MS > 2000


def make_stream(indexer_id: str, torrent_id: str, file_index: int = 0):
    return cast(
        Any,
        SimpleNamespace(
            indexer_account=SimpleNamespace(indexer_id=indexer_id),
            torrent_id=torrent_id,
            file_index=file_index,
        ),
    )


def test_schedule_preload_takes_only_the_first_nyaa_sources(monkeypatch):
    started: list[tuple[str, str, int]] = []

    async def fake_preload(indexer_id: str, torrent_id: str, file_index: int) -> None:
        started.append((indexer_id, torrent_id, file_index))

    monkeypatch.setattr(preload, "_preload", fake_preload)
    monkeypatch.setattr(preload, "PRELOAD_COUNT", 2)

    streams = [
        make_stream("ncore", "1"),
        make_stream("nyaa", "2", 3),
        make_stream("ncore", "4"),
        make_stream("nyaa", "5"),
        make_stream("nyaa", "6"),
    ]

    async def run() -> None:
        preload.schedule_preload(streams)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())

    assert started == [("nyaa", "2", 3), ("nyaa", "5", 0)]
    assert preload._running == {}


def test_schedule_preload_disabled_with_zero_count(monkeypatch):
    monkeypatch.setattr(preload, "PRELOAD_COUNT", 0)

    async def run() -> None:
        preload.schedule_preload([make_stream("nyaa", "1")])

    asyncio.run(run())

    assert preload._running == {}
