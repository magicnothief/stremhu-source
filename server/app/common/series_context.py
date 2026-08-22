"""
Kérésszintű sorozat-kontextus.

Az indexer providerek kereséskor csak az `imdb_id`-t kapják meg, a kért évadot
és epizódot nem. A legtöbb indexernél ez elég, mert a torrenteket úgyis a
sorozat egészére keressük, és a fájlkiválasztást a `StreamFileResolver` végzi.

Anime forrásoknál viszont nem elég: a folytatólagos sorszámozás
(pl. "One Piece - 1174") csak akkor váltható át évad/epizód alakra, ha tudjuk,
melyik részt keressük - és egy 1000+ részes sorozatnál a találatokat is szűkíteni
kell a kért részre.

A kontextust a `TorrentStreamsService` állítja be, és a `contextvars` révén
minden leszármazott taszkban (`asyncio.create_task`, `asyncio.gather`) elérhető.

Aki nem olvassa, annak a működése változatlan - ezért nem kell hozzányúlni sem
a `BaseIndexerDefinition` szignatúrájához, sem a meglévő indexer
integrációkhoz.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager

from app.common.schemas.internal import SeriesInfo

_series_context: contextvars.ContextVar[SeriesInfo | None] = contextvars.ContextVar(
    "stremhu_series_context",
    default=None,
)


def get_series_context() -> SeriesInfo | None:
    """A jelenleg keresett évad/epizód, ha sorozatról van szó."""
    return _series_context.get()


@contextmanager
def series_context(series: SeriesInfo | None) -> Iterator[None]:
    """A kért évad/epizód elérhetővé tétele a keresési lánc számára."""
    token = _series_context.set(series)
    try:
        yield
    finally:
        _series_context.reset(token)
