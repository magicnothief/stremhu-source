import asyncio
import re

from app.common.external_ids import (
    EXTERNAL_ID_SOURCES,
    has_external_id_resolver,
    resolve_external_id,
)
from app.config import NodeEnv, config
from app.modules.settings.service import SettingsService
from app.modules.stream.preload import schedule_preload
from app.modules.stremio.constants import (
    ADDON_APP_PREFIX_ID,
    SEARCH_ID,
)
from app.modules.stremio.enums import (
    ContentType,
    ExtraName,
    ShortManifestResource,
)
from app.modules.stremio.schemas import (
    ExternalStreamId,
    Manifest,
    ManifestBehaviorHints,
    ManifestCatalog,
    ManifestExtra,
    StreamId,
    StremioStream,
    TorrentStreamId,
)
from app.modules.torrent_streams.service import TorrentStreamsService
from app.modules.users.models import UserModel


class StremioService:
    def __init__(
        self,
        torrent_streams_service: TorrentStreamsService,
        settings_service: SettingsService,
    ):
        self._torrent_streams_service = torrent_streams_service
        self._settings_service = settings_service

    def manifest(self, user: UserModel) -> Manifest:
        app_url = self._settings_service.get_app_url()

        addon_id = "hu.stremhu-source.addon"
        name = "StremHU Source"
        version = config.version.removeprefix("v")

        if not re.match(r"^\d+\.\d+\.\d+(?:-[a-zA-Z0-9.]+)?$", version):
            version = "0.0.0"
            addon_id = f"{addon_id}.beta"
            name = f"{name} (Beta)"

        if config.node_env != NodeEnv.PROD:
            version = "0.0.0"
            addon_id = f"{addon_id}.dev"
            name = f"{name} (DEV)"

        catalogs: list[ManifestCatalog] = [
            ManifestCatalog(
                id=SEARCH_ID,
                name="🔍 Torrent - StremHU",
                type=ContentType.MOVIE,
                extra=[
                    ManifestExtra(
                        name=ExtraName.SEARCH,
                        is_required=True,
                    )
                ],
            ),
        ]

        return Manifest(
            id=addon_id,
            version=version,
            name=name,
            description=config.description,
            resources=[
                ShortManifestResource.STREAM,
                ShortManifestResource.CATALOG,
                ShortManifestResource.META,
            ],
            types=[ContentType.MOVIE, ContentType.SERIES, ContentType.ANIME],
            # Az anime katalógusok (Anime Kitsu és társai) saját azonosítót
            # használnak; ezeket csak akkor hirdetjük meg, ha van feloldójuk.
            id_prefixes=[
                "tt",
                ADDON_APP_PREFIX_ID,
                *(EXTERNAL_ID_SOURCES if has_external_id_resolver() else ()),
            ],
            catalogs=catalogs,
            behavior_hints=ManifestBehaviorHints(
                configurable=True,
                configuration_required=False,
            ),
            logo=f"{app_url}/logo.png",
        )

    async def get_streams(
        self,
        user: UserModel,
        parsed_id: StreamId,
    ) -> list[StremioStream]:
        """Lekéri a lejátszható streameket az adatbázisból vagy indexerekből."""
        app_url = await asyncio.to_thread(self._settings_service.get_app_url)
        if isinstance(parsed_id, TorrentStreamId):
            torrent_streams = await self._torrent_streams_service.find_by_torrent_id(
                indexer_id=parsed_id.indexer_id,
                torrent_id=parsed_id.torrent_id,
                user=user,
            )

            return [
                StremioStream.from_id_torrent_stream(torrent_stream=torrent_stream)
                for torrent_stream in torrent_streams
            ]

        # Külső (anime) azonosító feloldása IMDb azonosítóra
        if isinstance(parsed_id, ExternalStreamId):
            resolved = await resolve_external_id(
                parsed_id.source,
                parsed_id.external_id,
                parsed_id.episode,
            )

            if resolved is None:
                return []

            imdb_id = resolved.imdb_id
            series_info = resolved.series_info
        else:
            imdb_id = parsed_id.imdb_id
            series_info = parsed_id.series_info

        # IMDb alapú stream lekérdezés kereséssel és feloldással
        torrent_streams, errors = await self._torrent_streams_service.find_by_imdb(
            user=user,
            imdb_id=imdb_id,
            series=series_info,
        )

        # A lista elején álló Nyaa források két fájlvégének háttérbeli
        # letöltése, hogy a kiválasztott stream azonnal induljon.
        schedule_preload(torrent_streams)

        stremio_streams = [
            StremioStream.from_imdb_torrent_stream(torrent_stream=torrent_stream)
            for torrent_stream in torrent_streams
        ]

        for error in errors:
            stremio_streams.append(
                StremioStream(
                    name="⚠️ [StremHU] Hiba",
                    description=error,
                    external_url=app_url,
                )
            )

        return stremio_streams
