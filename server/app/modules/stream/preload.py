"""
Lejátszás előtti előtöltés.

A lejátszó indításkor a fájl elejét, majd a végét (MKV index) olvassa, és
mindkettő egy teljes darab letöltésére vár. Nyilvános torrenteknél a lassú
seederek miatt ez darabonként 5-15 másodperc, ami a lejátszó időkorlátját is
túllépheti. Ezért a streamlista kiszolgálásakor a lista elején álló néhány
forrás torrentjét már hozzáadjuk a relay-hez, és a fájl két végét háttérben
letöltjük: mire a felhasználó kiválasztja, a lejátszás azonnal indul.

Csak a `PRELOAD_INDEXER_IDS` indexerekre fut. Privát trackernél egy torrent
hozzáadása arány- és Hit'n'Run következménnyel járna, ezért ott nem töltünk
elő semmit.

A soha el nem indított előtöltéseket a `run_preload_cleanup` távolítja el,
az adatbázis alapján, így egy újraindítás után sem maradnak vissza.
"""

from __future__ import annotations

import asyncio
import datetime
import os

from fastapi import HTTPException

from app.common.database import isolated_db_session
from app.common.logger import logger
from app.modules.indexer_accounts.dependencies import create_indexer_accounts_service
from app.modules.playback_histories.models import PlaybackHistoryModel
from app.modules.relay.dependencies import get_relay_service
from app.modules.stream.service import torrent_locks
from app.modules.torrent_files.dependencies import create_torrent_files_service
from app.modules.torrent_streams.schemas import TorrentStream
from app.modules.torrents.dependencies import create_torrents_service
from app.modules.torrents.models import TorrentModel

PRELOAD_INDEXER_IDS = frozenset({"nyaa"})


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


PRELOAD_COUNT = _env_int("STREMHU_PRELOAD_COUNT", 2)
"""Hány forrást töltünk elő a lista elejéről. 0 = kikapcsolva."""

PRELOAD_TTL = datetime.timedelta(minutes=_env_int("STREMHU_PRELOAD_TTL_MINUTES", 20))
"""Ennyi idő után töröljük az el nem indított előtöltést."""

_HEAD_BYTES = 4 * 1024 * 1024
_TAIL_BYTES = 2 * 1024 * 1024

# Futó előtöltések: ugyanarra a fájlra nem indítunk párhuzamosan újat, és a
# taszkokra erős hivatkozás kell, különben a szemétgyűjtő félbeszakíthatja őket.
_running: dict[tuple[str, str, int], asyncio.Task[None]] = {}


def schedule_preload(torrent_streams: list[TorrentStream]) -> None:
    """A lista elején álló előtölthető források előtöltése a háttérben."""
    if PRELOAD_COUNT <= 0:
        return

    selected = [
        stream
        for stream in torrent_streams
        if stream.indexer_account.indexer_id in PRELOAD_INDEXER_IDS
    ][:PRELOAD_COUNT]

    for stream in selected:
        key = (stream.indexer_account.indexer_id, stream.torrent_id, stream.file_index)
        if key in _running:
            continue

        task = asyncio.create_task(_preload(*key))
        _running[key] = task
        task.add_done_callback(lambda _, key=key: _running.pop(key, None))


async def _preload(indexer_id: str, torrent_id: str, file_index: int) -> None:
    try:
        async with torrent_locks(f"{indexer_id}:{torrent_id}"):
            info_hash = await asyncio.to_thread(
                _ensure_torrent, indexer_id, torrent_id, file_index
            )

        if info_hash is None:
            return

        get_relay_service().warm_file(
            info_hash,
            file_index,
            head_bytes=_HEAD_BYTES,
            tail_bytes=_TAIL_BYTES,
        )
    except Exception:
        # Az előtöltés csak gyorsítás: a hibája nem érintheti a streamlistát.
        logger.exception(
            "⚠️ Az előtöltés nem sikerült: %s/%s (%d. fájl)",
            indexer_id,
            torrent_id,
            file_index,
        )


def _ensure_torrent(indexer_id: str, torrent_id: str, file_index: int) -> str | None:
    """A torrent a relay-ben (szükség esetén hozzáadva). Visszatér: info hash."""
    with isolated_db_session() as db:
        torrents_service = create_torrents_service(db)

        try:
            existing = torrents_service.find_by_id(
                indexer_id=indexer_id,
                torrent_id=torrent_id,
            )
        except HTTPException:
            # Az adatbázisban megvan, a relay-ben nincs (pl. sikertelen
            # visszaállítás): ezt a lejátszás kezeli, az előtöltés kimarad.
            return None

        if existing is not None:
            return existing.info_hash

        # Teljes letöltésre állított fióknál a hozzáadás a teljes torrent
        # letöltését indítaná el, nem csak a két fájlvégét.
        indexer_account = create_indexer_accounts_service(db).find_by_id(indexer_id)
        if indexer_account is None or indexer_account.download_full_torrent:
            return None

        torrent_file = create_torrent_files_service(db).find_by_id(
            indexer_id=indexer_id,
            torrent_id=torrent_id,
        )
        if torrent_file is None:
            return None

        files = torrent_file.info.files
        if file_index not in range(len(files)) or not files[file_index].is_video:
            return None

        created = torrents_service.create_from_torrent_file(torrent_file)
        return created.info_hash


def run_preload_cleanup() -> None:
    """
    A soha el nem indított, lejárt előtöltések törlése.

    Előtöltésnek az számít, ami egy előtölthető indexerhez tartozik, nincs
    megtartásra jelölve, és egyetlen lejátszás sem indult belőle. Egy
    lejátszás a stream végpontján mindig előzményt ír, így a ténylegesen
    nézett torrenteket ez soha nem érinti.
    """
    relay_service = get_relay_service()
    cutoff = datetime.datetime.now() - PRELOAD_TTL

    try:
        with isolated_db_session() as db:
            played = (
                db.query(PlaybackHistoryModel.torrent_id)
                .filter(
                    PlaybackHistoryModel.indexer_id == TorrentModel.indexer_id,
                    PlaybackHistoryModel.torrent_id == TorrentModel.torrent_id,
                )
                .exists()
            )
            stale = (
                db.query(TorrentModel)
                .filter(
                    TorrentModel.indexer_id.in_(PRELOAD_INDEXER_IDS),
                    TorrentModel.is_persisted.is_(False),
                    TorrentModel.created_at < cutoff,
                    ~played,
                )
                .all()
            )

            torrents_service = create_torrents_service(db)
            for torrent in stale:
                if relay_service.has_active_streams(torrent.info_hash):
                    continue
                torrents_service.delete(torrent.info_hash)
                logger.info("🧹 Lejárt előtöltés törölve: %s", torrent.info_hash)
    except Exception:
        logger.exception("‼️ Hiba az előtöltések takarítása során.")
