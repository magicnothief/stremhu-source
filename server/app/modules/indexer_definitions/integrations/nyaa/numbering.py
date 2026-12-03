"""
Sorszámozás feloldása: folytatólagos (absolute) <-> évad/epizód átváltás,
valamint csomagok (batch, season pack, complete) epizód-lefedettsége.

Az anime kiadások jelentős része folytatólagos sorszámot használ
(pl. "One Piece - 1174"), miközben a Stremio évad/epizód alapon kér
tartalmat. Az átváltáshoz a sorozat évadonkénti epizódszáma kell,
amit a metaadat rétegtől (Cinemeta) kapunk.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.modules.indexer_definitions.integrations.nyaa.parser import (
    NumberingKind,
    ParsedRelease,
)

_MAX_EPISODES_IN_PACK = 2000


@dataclass(frozen=True)
class SeasonMap:
    """Évadonkénti epizódszám. A 0. évad (special) nem része a sorszámozásnak."""

    counts: tuple[tuple[int, int], ...] = ()

    @classmethod
    def from_videos(cls, videos: Iterable[dict[str, Any]] | None) -> SeasonMap:
        """Cinemeta `meta.videos` tömbből építi fel a térképet."""
        highest: dict[int, int] = {}

        for video in videos or ():
            raw_season = video.get("season")
            raw_episode = video.get("number")
            if raw_episode is None:
                raw_episode = video.get("episode")

            if raw_season is None or raw_episode is None:
                continue

            try:
                season = int(raw_season)
                episode = int(raw_episode)
            except (TypeError, ValueError):
                continue

            if season <= 0 or episode <= 0:
                continue

            if episode > highest.get(season, 0):
                highest[season] = episode

        return cls(counts=tuple(sorted(highest.items())))

    @property
    def is_empty(self) -> bool:
        return not self.counts

    @property
    def seasons(self) -> tuple[int, ...]:
        return tuple(season for season, _ in self.counts)

    def episode_count(self, season: int) -> int | None:
        for candidate, count in self.counts:
            if candidate == season:
                return count
        return None

    @property
    def total_episodes(self) -> int:
        return sum(count for _, count in self.counts)

    @property
    def is_single_season(self) -> bool:
        return len(self.counts) == 1

    def to_season_episode(self, absolute: int) -> tuple[int, int] | None:
        """Folytatólagos sorszám -> (évad, évadon belüli epizód)."""
        if absolute <= 0:
            return None

        if self.is_empty:
            # Metaadat nélkül a legbiztonságosabb feltételezés az 1. évad.
            return (1, absolute)

        remaining = absolute
        for season, count in self.counts:
            if remaining <= count:
                return (season, remaining)
            remaining -= count

        return None

    def to_absolute(self, season: int, episode: int) -> int | None:
        """(évad, epizód) -> folytatólagos sorszám."""
        if season <= 0 or episode <= 0:
            return None

        if self.is_empty:
            return episode if season == 1 else None

        offset = 0
        for candidate, count in self.counts:
            if candidate == season:
                if episode > count:
                    return None
                return offset + episode
            offset += count

        return None


@dataclass(frozen=True)
class SeriesOffsets:
    """
    Az egy IMDb azonosító alá tartozó sorozatok kezdő eltolásai.

    A Fairy Tail három sorozata a 0., a 175. és a 277. rész után indul,
    miközben a Cinemeta ugyanezt nyolc évadra bontja. A kiadók a sorozat
    sorszámát írják ki ("Fairy Tail S2 - 01"), nem a Cinemeta évadát, ezért a
    kettőt külön kell tudni értelmezni.
    """

    offsets: tuple[int, ...] = ()

    @property
    def is_usable(self) -> bool:
        """Egyetlen sorozatnál a két értelmezés egybeesik, nincs mit szétválasztani."""
        return len(self.offsets) > 1

    def offset_for(self, ordinal: int) -> int | None:
        """A hányadik sorozat kezdő eltolása (1-alapú sorszám)."""
        if 1 <= ordinal <= len(self.offsets):
            return self.offsets[ordinal - 1]
        return None

    def span_for(self, ordinal: int, total_episodes: int) -> int | None:
        """A hányadik sorozat hossza epizódban, amennyire tudjuk."""
        offset = self.offset_for(ordinal)
        if offset is None:
            return None

        if ordinal < len(self.offsets):
            return self.offsets[ordinal] - offset

        return total_episodes - offset if total_episodes > offset else None


@dataclass(frozen=True)
class EpisodeMapping:
    """Egy kiadás által lefedett tartalom évad/epizód szinten."""

    season: int | None
    episodes: tuple[int, ...]
    absolute_episodes: tuple[int, ...]
    seasons: tuple[int, ...]
    is_pack: bool
    numbering_was_absolute: bool
    confident: bool

    @property
    def single_episode(self) -> tuple[int, int] | None:
        """(évad, epizód) ha a kiadás pontosan egy epizódot fed le."""
        if self.season is None or len(self.episodes) != 1:
            return None
        return (self.season, self.episodes[0])

    def covers(self, season: int, episode: int) -> bool:
        if self.seasons and season not in self.seasons:
            return False
        if self.season is not None and season != self.season:
            return False
        if not self.episodes:
            # Évad- vagy teljes csomag, epizódlista nélkül
            return self.is_pack
        return episode in self.episodes


def _clamp_range(start: int, end: int) -> tuple[int, ...]:
    if end < start:
        end = start
    if end - start > _MAX_EPISODES_IN_PACK:
        end = start + _MAX_EPISODES_IN_PACK
    return tuple(range(start, end + 1))


def _map_absolute_range(
    season_map: SeasonMap, absolutes: tuple[int, ...]
) -> tuple[int | None, tuple[int, ...], tuple[int, ...]]:
    """Folytatólagos sorszámok leképezése évadokra."""
    by_season: dict[int, list[int]] = {}

    for absolute in absolutes:
        mapped = season_map.to_season_episode(absolute)
        if mapped is None:
            continue
        by_season.setdefault(mapped[0], []).append(mapped[1])

    if not by_season:
        return None, (), ()

    seasons = tuple(sorted(by_season))
    if len(seasons) == 1:
        season = seasons[0]
        return season, tuple(sorted(by_season[season])), seasons

    return None, (), seasons


_NO_MATCH = EpisodeMapping(
    season=None,
    episodes=(),
    absolute_episodes=(),
    seasons=(),
    is_pack=False,
    numbering_was_absolute=False,
    confident=True,
)


def _resolve_series_relative(
    ordinal: int,
    episodes: tuple[int, ...],
    season_map: SeasonMap,
    series_offsets: SeriesOffsets,
    is_pack: bool,
    allow_first: bool = False,
) -> EpisodeMapping | None:
    """
    A kiadás évadjelölésének értelmezése sorozat-sorszámként.

    Csak több sorozatból álló műnél van értelme, és csak akkor adunk vissza
    leképezést, ha az eltolással számolt rész tényleg létezik. Az első
    sorozatnál (0 eltolás) a két értelmezés egybeesik, ezért azt a beépített
    logikára hagyjuk.
    """
    if not series_offsets.is_usable or season_map.is_empty or not episodes:
        return None

    offset = series_offsets.offset_for(ordinal)
    if offset is None:
        return None

    # Az első sorozatnál a két értelmezés egybeesik, ezért az évadjelölést a
    # beépített logikára hagyjuk. Az évszám viszont ott is azonosít.
    if not offset and not allow_first:
        return None

    span = series_offsets.span_for(ordinal, season_map.total_episodes)
    if span is not None and max(episodes) > span:
        # A megjelölt sorozatba nem fér bele ez a sorszám, vagyis a név
        # önmagával mond ellent ("(2009) - 176", holott az 175 részes).
        return _NO_MATCH

    absolutes = tuple(offset + episode for episode in episodes)
    season, relative, seasons = _map_absolute_range(season_map, absolutes)

    if season is not None and relative:
        return EpisodeMapping(
            season=season,
            episodes=relative,
            absolute_episodes=absolutes,
            seasons=(season,),
            is_pack=is_pack,
            numbering_was_absolute=True,
            confident=True,
        )

    # Több évadra átnyúló sorozat-csomag: évad szinten tudjuk, mit fed le.
    if is_pack and seasons:
        return EpisodeMapping(
            season=None,
            episodes=(),
            absolute_episodes=absolutes,
            seasons=seasons,
            is_pack=True,
            numbering_was_absolute=True,
            confident=True,
        )

    return None


def resolve_episode_mapping(
    parsed: ParsedRelease,
    season_map: SeasonMap | None = None,
    series_offsets: SeriesOffsets | None = None,
    series_ordinal: int | None = None,
) -> EpisodeMapping:
    """
    A `ParsedRelease` sorszámozásának feloldása valós évad/epizód adatokra.

    A `season_map` hiánya nem hiba: ilyenkor az 1. évadot feltételezzük,
    ami az egy évados (és a legtöbb folyamatban lévő) anime esetén helyes.

    A `series_offsets` a franchise sorozat-határait adja: enélkül a kiadás
    évadjelölését mindig Cinemeta évadnak olvassuk. A `series_ordinal` a hívó
    által felismert sorozat (pl. a névben szereplő évszámból), ilyenkor a
    sorszámok ahhoz a sorozathoz képest értendők.
    """
    season_map = season_map or SeasonMap()
    series_offsets = series_offsets or SeriesOffsets()
    kind = parsed.kind
    episodes = parsed.episodes
    is_pack = parsed.is_pack

    # --- Teljes sorozat ---
    if kind is NumberingKind.COMPLETE:
        return EpisodeMapping(
            season=None,
            episodes=(),
            absolute_episodes=_clamp_range(*_complete_range(parsed, season_map)),
            seasons=season_map.seasons,
            is_pack=True,
            numbering_was_absolute=True,
            confident=not season_map.is_empty,
        )

    # --- Évad csomag epizódlista nélkül ---
    if kind is NumberingKind.SEASON_PACK or (is_pack and not episodes):
        seasons = parsed.seasons or ((1,) if season_map.is_single_season else ())
        season = seasons[0] if len(seasons) == 1 else None
        count = season_map.episode_count(season) if season is not None else None
        return EpisodeMapping(
            season=season,
            episodes=tuple(range(1, count + 1)) if count else (),
            absolute_episodes=(),
            seasons=seasons,
            is_pack=True,
            numbering_was_absolute=False,
            # A több évadot jelölő csomagról épp az évadlistából tudjuk, mit
            # fed le ("Seasons 1-8"), még ha egyetlen évadra nem is szűkül.
            confident=season is not None or len(seasons) > 1,
        )

    # --- Filmek és specialek ---
    if kind in (NumberingKind.MOVIE, NumberingKind.SPECIAL):
        return EpisodeMapping(
            season=0 if kind is NumberingKind.SPECIAL else None,
            episodes=episodes,
            absolute_episodes=(),
            seasons=parsed.seasons,
            is_pack=False,
            numbering_was_absolute=False,
            confident=False,
        )

    if not episodes:
        return EpisodeMapping(
            season=parsed.season,
            episodes=(),
            absolute_episodes=(),
            seasons=parsed.seasons,
            is_pack=is_pack,
            numbering_was_absolute=False,
            confident=False,
        )

    declared_season = parsed.season

    # --- Évszámmal megjelölt sorozat ---
    # A hívó az évszámból ismerte fel, melyik sorozatról van szó
    # ("[Judas] Fairy Tail (2014) - 001" = a 2. sorozat első része).
    #
    # Az "S01" jelölést is felülírja: a "(2018) - S01E01" a 2018-as sorozat
    # első évadának első része. Ennél nagyobb évadszám viszont csak Cinemeta
    # évad lehet (három sorozat van, "s05e01" tehát évadot jelöl), azt nem
    # bántjuk.
    if series_ordinal is not None and declared_season in (None, 1):
        series_relative = _resolve_series_relative(
            series_ordinal,
            episodes,
            season_map,
            series_offsets,
            is_pack,
            allow_first=True,
        )
        if series_relative is not None:
            return series_relative

    # --- Évadjelöléssel ellátott kiadás ---
    if declared_season is not None:
        # A jelölés a franchise hányadik sorozatát is jelölheti a Cinemeta
        # évada helyett ("Fairy Tail S2 - 01" = a 2. sorozat első része).
        series_relative = _resolve_series_relative(
            declared_season, episodes, season_map, series_offsets, is_pack
        )
        if series_relative is not None:
            return series_relative

        count = season_map.episode_count(declared_season)
        highest = max(episodes)

        # Egyes kiadók évadot jelölnek, de folytatólagos sorszámot használnak
        # (pl. "S02 - 29"). Ezt onnan ismerjük fel, hogy a sorszám túlmutat
        # az évad epizódszámán, viszont a folytatólagos térképen értelmes.
        if count is not None and highest > count:
            season, relative, seasons = _map_absolute_range(season_map, episodes)
            if season == declared_season and relative:
                return EpisodeMapping(
                    season=declared_season,
                    episodes=relative,
                    absolute_episodes=episodes,
                    seasons=(declared_season,),
                    is_pack=is_pack,
                    numbering_was_absolute=True,
                    confident=True,
                )

        absolute = tuple(
            value
            for value in (
                season_map.to_absolute(declared_season, episode) for episode in episodes
            )
            if value is not None
        )

        return EpisodeMapping(
            season=declared_season,
            episodes=episodes,
            absolute_episodes=absolute,
            seasons=(declared_season,),
            is_pack=is_pack,
            numbering_was_absolute=False,
            confident=True,
        )

    # --- Évadjelölés nélküli, folytatólagos sorszám ---
    season, relative, seasons = _map_absolute_range(season_map, episodes)

    if season is None:
        return EpisodeMapping(
            season=None,
            episodes=(),
            absolute_episodes=episodes,
            seasons=seasons,
            is_pack=is_pack,
            numbering_was_absolute=True,
            confident=False,
        )

    return EpisodeMapping(
        season=season,
        episodes=relative,
        absolute_episodes=episodes,
        seasons=(season,),
        is_pack=is_pack,
        numbering_was_absolute=season_map.is_empty is False and season > 1,
        confident=True,
    )


def _complete_range(parsed: ParsedRelease, season_map: SeasonMap) -> tuple[int, int]:
    if parsed.episode_start and parsed.episode_end:
        return parsed.episode_start, parsed.episode_end
    total = season_map.total_episodes
    return (1, total) if total else (1, 1)
