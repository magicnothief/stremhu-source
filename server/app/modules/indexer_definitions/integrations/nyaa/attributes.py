"""
A `ParsedRelease` leképezése a core média-attribútum azonosítóira.

A provider az `IndexerDefinitionTorrent.attribute_ids` mezőn keresztül tud
attribútumokat átadni. Ezek a meglévő, seedelt attribútumok azonosítói
(`MediaAttributeKey`), amiket a core a stream nevében és leírásában jelenít
meg (pl. "📺 1080p"). A kiadói badge azonosítója ehhez jön hozzá, ha a
badge regisztráció sikerült.
"""

from __future__ import annotations

from app.modules.indexer_definitions.integrations.nyaa.parser import ParsedRelease
from app.modules.indexer_definitions.integrations.nyaa.publishers import (
    publisher_attribute_id,
)
from app.modules.media_attributes.constants import MediaAttributeKey

_RESOLUTIONS: dict[str, str] = {
    "2160p": MediaAttributeKey.R2160P,
    "1080p": MediaAttributeKey.R1080P,
    "720p": MediaAttributeKey.R720P,
    "576p": MediaAttributeKey.R576P,
    "540p": MediaAttributeKey.R540P,
    "480p": MediaAttributeKey.R480P,
}

_SOURCES: dict[str, str] = {
    "remux": MediaAttributeKey.REMUX,
    "bluray": MediaAttributeKey.BLURAY,
    "bdrip": MediaAttributeKey.BDRIP,
    "web-dl": MediaAttributeKey.WEB_DL,
    "web-rip": MediaAttributeKey.WEB_RIP,
    "hdtv": MediaAttributeKey.HDTV,
    "dvd-rip": MediaAttributeKey.DVD_RIP,
    "cam": MediaAttributeKey.CAM,
}

_VIDEO_CODECS: dict[str, str] = {
    "av1": MediaAttributeKey.AV1,
    "x265": MediaAttributeKey.X265,
    "x264": MediaAttributeKey.X264,
}

_AUDIO_CODECS: dict[str, str] = {
    "flac": MediaAttributeKey.FLAC,
    "truehd": MediaAttributeKey.TRUEHD,
    "dts-hd-ma": MediaAttributeKey.DTS_HD_MA,
    "eac3": MediaAttributeKey.DD_PLUS,
    "dts": MediaAttributeKey.DTS,
    "ac3": MediaAttributeKey.DD,
    "aac": MediaAttributeKey.AAC,
}

_AUDIO_CHANNELS: dict[str, str] = {
    "7.1": MediaAttributeKey.CH_7_1,
    "5.1": MediaAttributeKey.CH_5_1,
    "2.0": MediaAttributeKey.CH_2_0,
}


def resolve_attribute_ids(
    parsed: ParsedRelease,
    publisher_badges_enabled: bool = True,
) -> list[str]:
    """A kiadásból kiolvasható attribútum azonosítók listája."""
    attribute_ids: list[str] = []

    def append(mapping: dict[str, str], value: str | None) -> None:
        if value and value in mapping:
            attribute_ids.append(mapping[value])

    append(_RESOLUTIONS, parsed.resolution)
    append(_SOURCES, parsed.source)
    append(_VIDEO_CODECS, parsed.video_codec)
    append(_AUDIO_CODECS, parsed.audio_codec)
    append(_AUDIO_CHANNELS, parsed.audio_channels)

    # Az angol hangsáv csak akkor biztos, ha szinkronos vagy kétnyelvű a kiadás.
    if parsed.is_dub or parsed.is_dual_audio:
        attribute_ids.append(MediaAttributeKey.ENG)

    if publisher_badges_enabled and parsed.release_group:
        attribute_ids.append(publisher_attribute_id(parsed.release_group))

    # Sorrend megtartása duplikátumok nélkül
    seen: set[str] = set()
    return [
        attribute_id
        for attribute_id in attribute_ids
        if attribute_id and not (attribute_id in seen or seen.add(attribute_id))
    ]
