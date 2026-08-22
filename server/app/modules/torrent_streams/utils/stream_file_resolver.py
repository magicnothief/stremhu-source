from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from app.common.schemas.internal import SeriesInfo
from app.common.torrent_info import TorrentFileInfo, TorrentInfo
from app.modules.torrent_streams.utils.resolver_helpers import is_sample_or_trash
from app.modules.torrent_streams.utils.series_parser import SeriesParser

logger = logging.getLogger(__name__)

# Külső epizód-illesztő.
#
# A `SeriesParser` a nyugati sorozatok elnevezési szokásait ismeri, az anime
# kiadások viszont gyakran folytatólagos sorszámot használnak
# ("One Piece - 1174" = 23. évad 20. rész). Az átváltáshoz a sorozat
# évadszerkezete kell, ami indexer-specifikus metaadat, ezért nem a core
# feladata.
#
# Egy illesztő azt válaszolja meg, hogy az adott név (torrent-, mappa- vagy
# fájlnév) lefedi-e a kért évadot/epizódot:
#   True  - igen, ez a kért epizód
#   False - nem, biztosan más epizód
#   None  - nem illetékes, döntsön a beépített logika
EpisodeMatcher = Callable[[str, str, SeriesInfo], "bool | None"]

_episode_matchers: list[EpisodeMatcher] = []


def register_episode_matcher(matcher: EpisodeMatcher) -> None:
    """Külső epizód-illesztő regisztrálása."""
    if matcher not in _episode_matchers:
        _episode_matchers.append(matcher)


def unregister_episode_matcher(matcher: EpisodeMatcher) -> None:
    if matcher in _episode_matchers:
        _episode_matchers.remove(matcher)


def match_episode_externally(
    imdb_id: str,
    name: str,
    series: SeriesInfo,
) -> bool | None:
    """Az első illetékes illesztő válasza, vagy None."""
    for matcher in _episode_matchers:
        try:
            result = matcher(imdb_id, name, series)
        except Exception:
            logger.exception("Hiba a külső epizód-illesztőben: %s", name)
            continue
        if result is not None:
            return result
    return None


@dataclass
class FileNode:
    name: str
    file_info: TorrentFileInfo


@dataclass
class FolderNode:
    name: str
    children: dict[str, FileNode | FolderNode] = field(default_factory=dict)


class StreamFileResolver:
    def __init__(
        self,
        torrent_info: TorrentInfo,
        series: SeriesInfo | None = None,
        imdb_id: str | None = None,
    ):
        self.torrent_info = torrent_info
        self.series = series
        self.imdb_id = imdb_id

        self.valid_files = [
            file for file in torrent_info.files if not is_sample_or_trash(file.name)
        ]

    def _external_match(self, name: str) -> bool | None:
        """Külső illesztő megkérdezése, ha van regisztrálva és van imdb_id."""
        if not _episode_matchers or self.series is None or not self.imdb_id:
            return None
        return match_episode_externally(self.imdb_id, name, self.series)

    @staticmethod
    def _get_largest_video_file(
        valid_files: list[TorrentFileInfo],
    ) -> TorrentFileInfo:
        return max(valid_files, key=lambda f: f.size)

    def _build_tree(self) -> FolderNode:
        root = FolderNode(
            name=self.torrent_info.name,
        )

        for file in self.valid_files:
            parts = file.path.split("/")
            current_node = root

            for index, part in enumerate(parts):
                if index == len(parts) - 1:
                    current_node.children[part] = FileNode(
                        name=part,
                        file_info=file,
                    )
                else:
                    if part not in current_node.children:
                        current_node.children[part] = FolderNode(name=part)

                    next_node = current_node.children[part]

                    if isinstance(next_node, FolderNode):
                        current_node = next_node
        return root

    def _get_all_files_in_folder(self, folder: FolderNode) -> list[TorrentFileInfo]:
        files: list[TorrentFileInfo] = []
        for child in folder.children.values():
            if isinstance(child, FileNode):
                files.append(child.file_info)
            elif isinstance(child, FolderNode):
                files.extend(self._get_all_files_in_folder(child))
        return files

    def _traverse_tree(
        self,
        node: FolderNode | FileNode,
        inherited_season: int | None,
    ) -> list[TorrentFileInfo]:
        if self.series is None:
            return []

        if isinstance(node, FileNode):
            external = self._external_match(node.name)
            if external is not None:
                return [node.file_info] if external else []

            parser = SeriesParser(node.name)
            seasons, episodes = parser.parse(
                context_seasons=[inherited_season] if inherited_season else None
            )

            file_season = inherited_season

            if seasons and len(seasons) == 1:
                file_season = seasons[0]

            effective_file_season = file_season if file_season is not None else 1

            if (
                effective_file_season == self.series.season
                and episodes
                and self.series.episode in episodes
            ):
                return [node.file_info]
            return []

        elif isinstance(node, FolderNode):
            external = self._external_match(node.name)
            if external is False:
                return []

            parser = SeriesParser(node.name)
            seasons, episodes = parser.parse()

            folder_season = inherited_season

            if seasons and len(seasons) == 1:
                folder_season = seasons[0]

            if (
                external is None
                and folder_season is not None
                and folder_season != self.series.season
            ):
                return []

            effective_folder_season = folder_season if folder_season is not None else 1

            if (
                effective_folder_season == self.series.season
                and episodes
                and len(episodes) == 1
                and self.series.episode in episodes
            ):
                return self._get_all_files_in_folder(node)

            matches: list[TorrentFileInfo] = []

            for child in node.children.values():
                matches.extend(
                    self._traverse_tree(
                        child,
                        folder_season,
                    )
                )

            return matches

    def resolve(self) -> TorrentFileInfo | None:
        if not self.valid_files:
            return None

        # Filmek esetén: csak visszaadjuk a legnagyobbat
        if not self.series:
            return self._get_largest_video_file(self.valid_files)

        # Torrent root feldolgozása (gyökér kontextus) egyszer
        torrent_seasons, torrent_episodes = SeriesParser(self.torrent_info.name).parse()

        # Külső illesztő elsőbbséget élvez a torrent nevének értelmezésében
        external = self._external_match(self.torrent_info.name)

        if external is False:
            return None

        if external is True and len(self.valid_files) == 1:
            return self.valid_files[0]

        if external is None:
            if torrent_seasons and self.series.season not in torrent_seasons:
                return None

            # Early optimization 1: Exact episode match in torrent name
            if torrent_episodes:
                exact_episode = len(torrent_episodes) == 1
                if exact_episode:
                    if self.series.episode in torrent_episodes:
                        return self._get_largest_video_file(self.valid_files)
                    else:
                        return None

        # Fa felépítése
        root_node = self._build_tree()

        # A root node nevének (torrent_info.name) feldolgozása már megtörtént feljebb.
        inherited_season = torrent_seasons[0] if len(torrent_seasons) == 1 else None

        exact_matches: list[TorrentFileInfo] = []

        for child in root_node.children.values():
            exact_matches.extend(
                self._traverse_tree(
                    child,
                    inherited_season,
                )
            )

        if exact_matches:
            return self._get_largest_video_file(exact_matches)

        return None
