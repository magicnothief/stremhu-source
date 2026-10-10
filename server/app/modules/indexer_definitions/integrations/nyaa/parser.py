"""
Anime kiadás (release) cím elemző.

Tisztán reguláris kifejezésekre épül, nincs natív függősége (pl. anitomy),
így Debian 12 headless környezetben is fordítás nélkül működik.

A Nyaa címek jellemző alakjai:
    [SubsPlease] Sousou no Frieren - 12 (1080p) [A1B2C3D4].mkv
    [ToonsHub] SPY x FAMILY S03E13 1080p CR WEB-DL DUAL AAC2.0 H.264 (Multi-Subs)
    [Erai-raws] One Piece - 1174 [480p CR WEB-DL AVC AAC][MultiSub][3A699CAE]
    [SubsPlease] Sousou no Frieren S2 (01-10) (480p) [Batch]
    Bleach S17E42 ... 1080p DSNP WEB-DL AAC2.0 H 264-NTb
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

VIDEO_EXTENSIONS = ("mkv", "mp4", "avi", "m2ts", "ts", "mov", "webm", "ogm")


class NumberingKind(str, Enum):
    """A kiadás sorszámozásának típusa."""

    STANDARD = "standard"
    """Évad + évadon belüli epizód (S02E10, vagy 'S2 - 09')."""

    ABSOLUTE = "absolute"
    """Évadjelölés nélküli, folytatólagos sorszám (One Piece - 1174, EP1172)."""

    BATCH = "batch"
    """Epizódtartomány vagy batch csomag ((01-12), [Batch])."""

    SEASON_PACK = "season-pack"
    """Teljes évad epizódszám nélkül (S02, Season 2)."""

    COMPLETE = "complete"
    """Teljes sorozat (Complete, Complete Series)."""

    MOVIE = "movie"
    SPECIAL = "special"
    UNKNOWN = "unknown"


PACK_KINDS = frozenset(
    {
        NumberingKind.BATCH,
        NumberingKind.SEASON_PACK,
        NumberingKind.COMPLETE,
    }
)


# ──────────────────────────────────────────────
# Minták
# ──────────────────────────────────────────────

_EXTENSION_RE = re.compile(
    rf"\.(?:{'|'.join(VIDEO_EXTENSIONS)})\s*$",
    re.IGNORECASE,
)

# Szögletes / kerek / kapcsos zárójeles blokkok (nem egymásba ágyazottak)
_BLOCK_RE = re.compile(r"[\[\(\{]([^\[\]\(\)\{\}]*)[\]\)\}]")

_LEADING_GROUP_RE = re.compile(r"^\s*[\[\(]\s*([^\[\]\(\)]{1,40}?)\s*[\]\)]")

# Scene stílusú aláírás: ...H.264-VARYG / ...AAC2.0 H 264-NTb
_SCENE_SUFFIX_RE = re.compile(
    r"(?P<codec>"
    r"x26[45]|h[ .]?26[45]|hevc|avc|av1|"
    r"aac(?:\s?\d(?:\.\d)?)?|ac3|eac3|e-ac-3|ddp?\d?(?:\.\d)?|flac|opus|truehd|"
    r"dts(?:-hd)?(?:[ .]ma)?|web[- ]?dl|web-?rip|blu-?ray|bd-?rip|remux|\d{3,4}p"
    r")\s*-(?P<group>[A-Za-z][A-Za-z0-9]{1,14})\s*$",
    re.IGNORECASE,
)

_CRC32_RE = re.compile(r"\b([0-9A-F]{8})\b")

_SXXEXX_RE = re.compile(
    r"\bS(\d{1,2})\s*[._ -]?\s*E(\d{1,4})(?:\s*[-~]\s*E?(\d{1,4}))?(?:v(\d))?",
    re.IGNORECASE,
)
_X_FORMAT_RE = re.compile(r"\b(\d{1,2})x(\d{2,3})\b")

_SEASON_RANGE_RE = re.compile(r"\bS(\d{1,2})\s*[-~+]\s*S(\d{1,2})\b", re.IGNORECASE)
# "Seasons 1-8" nyolc évadot jelöl, nem az 1-8. epizódot. A szó nélküli
# "S01-S08" alakot a `_SEASON_RANGE_RE` fogja.
_SEASON_WORD_RANGE_RE = re.compile(
    r"\bSeasons?\s*(\d{1,2})\s*(?:[-–~+]|to)\s*(\d{1,2})\b", re.IGNORECASE
)
_SEASON_WORD_RE = re.compile(r"\bSeasons?\s*(\d{1,2})\b", re.IGNORECASE)
_SEASON_ORDINAL_RE = re.compile(
    r"\b(\d{1,2})\s*(?:st|nd|rd|th)\s+Season\b", re.IGNORECASE
)
_SEASON_SHORT_RE = re.compile(r"\bS(\d{1,2})\b(?!\s*[Ee]\d)")

# "- 1174", "- 09", "- 01v2"
_DASH_EPISODE_RE = re.compile(r"(?:^|\s)-\s*(\d{1,4})(?:v(\d))?(?=\s|$)")
# "EP1172", "E42v2", "Episode 5"
_EP_PREFIX_RE = re.compile(
    r"(?:^|[\s._\[\(-])(?:EP|Episode|Ep|E)[\s._-]?(\d{1,4})(?:v(\d))?\b",
    re.IGNORECASE,
)

_RANGE_RE = re.compile(r"\b(\d{1,4})\s*[-~–]\s*(\d{1,4})\b")

_BATCH_KEYWORD_RE = re.compile(r"\b(?:batch|seasonpack|season\s?pack)\b", re.IGNORECASE)
_COMPLETE_KEYWORD_RE = re.compile(
    r"\b(?:complete|completo|full\s?series|teljes)\b", re.IGNORECASE
)
_MOVIE_RE = re.compile(
    r"\b(?:movie|gekijou-?ban|gekijouban|film)\s*(\d{1,2})?\b", re.IGNORECASE
)
_SPECIAL_RE = re.compile(
    r"\b(?:special|specials|ova|oad|ona|nced|ncop|omake|picture\s?drama)\b",
    re.IGNORECASE,
)
_VERSION_RE = re.compile(r"\bv(\d)\b", re.IGNORECASE)

# Streaming szolgáltatások rövidítései - a címben zajnak számítanak
_CONTAINER_RE = re.compile(
    rf"\b(?:{'|'.join(VIDEO_EXTENSIONS)}|mp4|x264|10\s?bits?|hi10p?)\b",
    re.IGNORECASE,
)

_PLATFORM_RE = re.compile(
    r"\b(?:CR|AMZN|NF|DSNP|HMAX|ATVP|BILI|B-Global|IQIYI|VIU|ADN|FUNI|HIDIVE)\b"
)

_DUAL_AUDIO_RE = re.compile(r"\b(?:dual[\s._-]?audio|dual)\b", re.IGNORECASE)
_DUB_RE = re.compile(r"\b(?:english\s?dub|eng\s?dub|dubbed|dub)\b", re.IGNORECASE)
_MULTI_SUB_RE = re.compile(
    r"\b(?:multi[\s._-]?subs?|multisub|multi[\s._-]?audio)\b", re.IGNORECASE
)

_RESOLUTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:2160p|4k|3840\s?x\s?2160)\b", re.IGNORECASE), "2160p"),
    (re.compile(r"\b(?:1080p|1920\s?x\s?1080)\b", re.IGNORECASE), "1080p"),
    (re.compile(r"\b(?:720p|1280\s?x\s?720)\b", re.IGNORECASE), "720p"),
    (re.compile(r"\b(?:576p)\b", re.IGNORECASE), "576p"),
    (re.compile(r"\b(?:540p)\b", re.IGNORECASE), "540p"),
    (re.compile(r"\b(?:480p|848\s?x\s?480|640\s?x\s?480)\b", re.IGNORECASE), "480p"),
)

_SOURCES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bremux\b", re.IGNORECASE), "remux"),
    (re.compile(r"\bbd-?rip\b", re.IGNORECASE), "bdrip"),
    (re.compile(r"\b(?:blu-?ray|bd|bdmv|bdremux)\b", re.IGNORECASE), "bluray"),
    (re.compile(r"\bweb-?dl\b", re.IGNORECASE), "web-dl"),
    (re.compile(r"\b(?:web-?rip|web)\b", re.IGNORECASE), "web-rip"),
    (re.compile(r"\bhdtv\b", re.IGNORECASE), "hdtv"),
    (re.compile(r"\bdvd-?rip\b", re.IGNORECASE), "dvd-rip"),
    (re.compile(r"\b(?:cam|camrip)\b", re.IGNORECASE), "cam"),
)

_VIDEO_CODECS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bav1\b", re.IGNORECASE), "av1"),
    (re.compile(r"\b(?:x265|h[ .]?265|hevc)\b", re.IGNORECASE), "x265"),
    (re.compile(r"\b(?:x264|h[ .]?264|avc)\b", re.IGNORECASE), "x264"),
)

# A hangkodek után gyakran közvetlenül a csatornaszám áll (AAC2.0, DDP5.1),
# ezért a lezáró szóhatár előtt megengedjük azt is.
_CHANNEL_SUFFIX = r"(?:[\s._-]?\d(?:[._]\d)?)?"

_AUDIO_CODECS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bflac\b", re.IGNORECASE), "flac"),
    (re.compile(r"\btrue-?hd\b", re.IGNORECASE), "truehd"),
    (
        re.compile(rf"\bdts-?hd(?:[ .]ma)?{_CHANNEL_SUFFIX}\b", re.IGNORECASE),
        "dts-hd-ma",
    ),
    (
        re.compile(rf"\b(?:e-?ac-?3|eac3|ddp|dd\+){_CHANNEL_SUFFIX}\b", re.IGNORECASE),
        "eac3",
    ),
    (re.compile(rf"\bdts{_CHANNEL_SUFFIX}\b", re.IGNORECASE), "dts"),
    (re.compile(rf"\b(?:ac-?3|dd){_CHANNEL_SUFFIX}\b", re.IGNORECASE), "ac3"),
    (re.compile(rf"\baac{_CHANNEL_SUFFIX}\b", re.IGNORECASE), "aac"),
)

_AUDIO_CHANNELS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:\b|(?<=[a-z]))7[ ._]1\b", re.IGNORECASE), "7.1"),
    (re.compile(r"(?:\b|(?<=[a-z]))5[ ._]1\b", re.IGNORECASE), "5.1"),
    (re.compile(r"(?:\b|(?<=[a-z]))2[ ._]0\b", re.IGNORECASE), "2.0"),
)

# Olyan zárójeles blokkok, amelyek biztosan technikai címkék, nem kiadói név
_TAG_BLOCK_RE = re.compile(
    r"^(?:"
    r"\d{3,4}p|[0-9A-F]{8}|v\d|batch|complete|"
    r"(?:multi|eng|english|dual|jap|jp)[\s._-]?(?:sub|subs|audio|dub)?|"
    r"sub(?:bed|s)?|dub(?:bed)?|raw|uncensored|hi10p?|10\s?bits?"
    r")$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedRelease:
    """Egy Nyaa találat címéből kinyert strukturált adatok."""

    raw_title: str
    release_group: str | None
    title: str
    alternative_titles: tuple[str, ...]

    kind: NumberingKind
    seasons: tuple[int, ...]
    episode_start: int | None
    episode_end: int | None
    version: int | None

    resolution: str | None
    source: str | None
    video_codec: str | None
    audio_codec: str | None
    audio_channels: str | None

    is_dual_audio: bool
    is_dub: bool
    is_multi_sub: bool

    crc32: str | None
    extension: str | None

    @property
    def season(self) -> int | None:
        """Az egyértelmű évad, ha pontosan egy van megjelölve."""
        return self.seasons[0] if len(self.seasons) == 1 else None

    @property
    def is_pack(self) -> bool:
        if self.kind in PACK_KINDS:
            return True
        # S01E01-E12 alak: tartomány, tehát csomag
        return (
            self.episode_start is not None
            and self.episode_end is not None
            and self.episode_end > self.episode_start
        )

    @property
    def is_single_episode(self) -> bool:
        return (
            self.kind in (NumberingKind.STANDARD, NumberingKind.ABSOLUTE)
            and self.episode_start is not None
            and self.episode_start == self.episode_end
        )

    @property
    def episodes(self) -> tuple[int, ...]:
        """A lefedett epizódok listája (legfeljebb 1000 elem)."""
        if self.episode_start is None:
            return ()
        end = self.episode_end if self.episode_end is not None else self.episode_start
        if end < self.episode_start:
            end = self.episode_start
        return tuple(range(self.episode_start, min(end, self.episode_start + 999) + 1))

    @property
    def all_titles(self) -> tuple[str, ...]:
        titles = [self.title, *self.alternative_titles]
        return tuple(title for title in titles if title)


def _first_match(
    patterns: tuple[tuple[re.Pattern[str], str], ...], text: str
) -> str | None:
    for pattern, value in patterns:
        if pattern.search(text):
            return value
    return None


def _extract_release_group(raw: str, without_blocks_tail: str) -> str | None:
    """Kiadó kinyerése: nyitó [Csoport] vagy scene stílusú '-GROUP' aláírás."""
    leading = _LEADING_GROUP_RE.match(raw)
    if leading:
        candidate = leading.group(1).strip()
        if candidate and not _TAG_BLOCK_RE.match(candidate):
            for pattern, _ in (*_RESOLUTIONS, *_SOURCES, *_VIDEO_CODECS):
                if pattern.fullmatch(candidate):
                    break
            else:
                return candidate

    scene = _SCENE_SUFFIX_RE.search(without_blocks_tail)
    if scene:
        return scene.group("group")

    return None


def _split_titles(primary: str) -> tuple[str, tuple[str, ...]]:
    """Elsődleges cím és alternatív címek szétválasztása a '|' mentén."""
    segments = [segment.strip() for segment in primary.split("|")]
    segments = [segment for segment in segments if segment]
    if not segments:
        return "", ()
    return segments[0], tuple(segments[1:])


def _clean_title(text: str) -> str:
    """Technikai címkék eltávolítása a címrészből."""
    cleaned = text
    for pattern, _ in (
        *_RESOLUTIONS,
        *_SOURCES,
        *_VIDEO_CODECS,
        *_AUDIO_CODECS,
        *_AUDIO_CHANNELS,
    ):
        cleaned = pattern.sub(" ", cleaned)

    cleaned = _SXXEXX_RE.sub(" ", cleaned)
    cleaned = _SEASON_RANGE_RE.sub(" ", cleaned)
    cleaned = _SEASON_WORD_RANGE_RE.sub(" ", cleaned)
    cleaned = _SEASON_WORD_RE.sub(" ", cleaned)
    cleaned = _SEASON_ORDINAL_RE.sub(" ", cleaned)
    cleaned = _SEASON_SHORT_RE.sub(" ", cleaned)
    cleaned = _DASH_EPISODE_RE.sub(" ", cleaned)
    cleaned = _EP_PREFIX_RE.sub(" ", cleaned)
    cleaned = _RANGE_RE.sub(" ", cleaned)
    cleaned = _CONTAINER_RE.sub(" ", cleaned)
    cleaned = _BATCH_KEYWORD_RE.sub(" ", cleaned)
    cleaned = _COMPLETE_KEYWORD_RE.sub(" ", cleaned)
    cleaned = _VERSION_RE.sub(" ", cleaned)
    cleaned = _DUAL_AUDIO_RE.sub(" ", cleaned)
    cleaned = _MULTI_SUB_RE.sub(" ", cleaned)
    cleaned = _PLATFORM_RE.sub(" ", cleaned)

    cleaned = re.sub(r"[\[\(\{][^\]\)\}]*[\]\)\}]", " ", cleaned)
    # Az eltávolított részek után maradt üres elválasztók összevonása
    cleaned = re.sub(r"(?:\s*[-–~]\s*){2,}", " - ", cleaned)
    cleaned = re.sub(r"\s*[-–~:]\s*$", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip(" -–~:.,")


def _detect_seasons(text: str) -> tuple[int, ...]:
    season_range = _SEASON_RANGE_RE.search(text) or _SEASON_WORD_RANGE_RE.search(text)
    if season_range:
        start, end = int(season_range.group(1)), int(season_range.group(2))
        if end >= start and end - start <= 50:
            return tuple(range(start, end + 1))
        return (start,)

    for pattern in (_SEASON_ORDINAL_RE, _SEASON_WORD_RE, _SEASON_SHORT_RE):
        match = pattern.search(text)
        if match:
            return (int(match.group(1)),)

    return ()


def _strip_season_ranges(text: str) -> str:
    """Évadtartomány eltávolítása, hogy ne epizódtartománynak látsszon."""
    return _SEASON_WORD_RANGE_RE.sub(" ", _SEASON_RANGE_RE.sub(" ", text))


def _looks_like_year_range(start: int, end: int) -> bool:
    return 1900 <= start <= 2100 and 1900 <= end <= 2100


def _detect_range(texts: list[str]) -> tuple[int | None, int | None]:
    """Epizódtartomány keresése: (01-12), [001-500 + Movies], 243-275."""
    for text in texts:
        for match in _RANGE_RE.finditer(text):
            start, end = int(match.group(1)), int(match.group(2))
            if end <= start:
                continue
            if _looks_like_year_range(start, end):
                continue
            if end - start > 2000:
                continue
            return start, end
    return None, None


def _detect_episode(text: str) -> tuple[int | None, int | None]:
    """Epizódszám kinyerése: 'EPxxx'/'Exx' előtag, vagy az utolsó '- xx' alak."""
    ep_prefix = _EP_PREFIX_RE.search(text)
    if ep_prefix:
        return int(ep_prefix.group(1)), (
            int(ep_prefix.group(2)) if ep_prefix.group(2) else None
        )

    dash_matches = list(_DASH_EPISODE_RE.finditer(text))
    if dash_matches:
        last = dash_matches[-1]
        return int(last.group(1)), (int(last.group(2)) if last.group(2) else None)

    return None, None


def parse_release_title(raw_title: str) -> ParsedRelease:
    """Nyaa cím elemzése strukturált `ParsedRelease` objektummá."""
    raw = (raw_title or "").strip()

    extension: str | None = None
    extension_match = _EXTENSION_RE.search(raw)
    if extension_match:
        extension = extension_match.group(0).strip().lstrip(".").lower()
        raw = raw[: extension_match.start()].strip()

    primary, alternative_titles = _split_titles(raw)

    blocks = [block.strip() for block in _BLOCK_RE.findall(raw)]
    primary_without_blocks = _BLOCK_RE.sub(" ", primary)

    release_group = _extract_release_group(raw, primary_without_blocks.rstrip())

    # A címkeblokkokat kivéve marad a "mag", amelyben a sorszámozást keressük.
    core = primary_without_blocks
    if release_group and core.strip().startswith(release_group):
        core = core.replace(release_group, " ", 1)
    core = _SCENE_SUFFIX_RE.sub(lambda match: match.group("codec"), core)
    for pattern, _ in (*_RESOLUTIONS, *_SOURCES, *_VIDEO_CODECS, *_AUDIO_CHANNELS):
        core = pattern.sub(" ", core)
    core = re.sub(r"\s+", " ", core)

    resolution = _first_match(_RESOLUTIONS, raw)
    source = _first_match(_SOURCES, raw)
    video_codec = _first_match(_VIDEO_CODECS, raw)
    audio_codec = _first_match(_AUDIO_CODECS, raw)
    audio_channels = _first_match(_AUDIO_CHANNELS, raw)

    crc_match = next(
        (
            block
            for block in blocks
            if len(block) == 8 and _CRC32_RE.fullmatch(block.upper())
        ),
        None,
    )

    version: int | None = None
    seasons: tuple[int, ...] = ()
    episode_start: int | None = None
    episode_end: int | None = None
    kind = NumberingKind.UNKNOWN

    sxxexx = _SXXEXX_RE.search(core)
    x_format = None if sxxexx else _X_FORMAT_RE.search(core)

    if sxxexx:
        seasons = (int(sxxexx.group(1)),)
        episode_start = int(sxxexx.group(2))
        episode_end = int(sxxexx.group(3)) if sxxexx.group(3) else episode_start
        version = int(sxxexx.group(4)) if sxxexx.group(4) else None
        kind = NumberingKind.STANDARD
    elif x_format:
        seasons = (int(x_format.group(1)),)
        episode_start = episode_end = int(x_format.group(2))
        kind = NumberingKind.STANDARD
    else:
        seasons = _detect_seasons(core) or _detect_seasons(raw)

        has_batch = bool(_BATCH_KEYWORD_RE.search(raw))
        has_complete = bool(_COMPLETE_KEYWORD_RE.search(raw))

        # Tartomány keresése a zárójeles blokkokban: (01-12), [001-500 + Movies].
        # A csupasz szövegben csak akkor keresünk, ha batch/complete kulcsszó is
        # van - különben a "Steins Gate 0 - 24" alakot tartománynak néznénk.
        # Az évadtartományt kivesszük: a "Seasons 1-8" nem epizódtartomány.
        range_sources = [_strip_season_ranges(block) for block in blocks]
        if has_batch or has_complete:
            range_sources.append(_strip_season_ranges(core))
        range_start, range_end = _detect_range(range_sources)

        episode, episode_version = _detect_episode(core)
        version = episode_version

        if has_complete:
            kind = NumberingKind.COMPLETE
            episode_start, episode_end = range_start, range_end
        elif range_start is not None:
            kind = NumberingKind.BATCH
            episode_start, episode_end = range_start, range_end
        elif has_batch:
            kind = NumberingKind.BATCH
        elif episode is not None:
            episode_start = episode_end = episode
            kind = (
                NumberingKind.STANDARD if len(seasons) == 1 else NumberingKind.ABSOLUTE
            )
        elif _MOVIE_RE.search(core):
            kind = NumberingKind.MOVIE
            movie_match = _MOVIE_RE.search(core)
            if movie_match and movie_match.group(1):
                episode_start = episode_end = int(movie_match.group(1))
        elif _SPECIAL_RE.search(core):
            kind = NumberingKind.SPECIAL
        elif seasons:
            kind = NumberingKind.SEASON_PACK

    if version is None:
        standalone_version = _VERSION_RE.search(raw)
        if standalone_version:
            version = int(standalone_version.group(1))

    title = _clean_title(core) or _clean_title(primary)

    return ParsedRelease(
        raw_title=raw_title,
        release_group=release_group,
        title=title,
        alternative_titles=tuple(
            cleaned
            for cleaned in (_clean_title(alt) for alt in alternative_titles)
            if cleaned
        ),
        kind=kind,
        seasons=seasons,
        episode_start=episode_start,
        episode_end=episode_end,
        version=version,
        resolution=resolution,
        source=source,
        video_codec=video_codec,
        audio_codec=audio_codec,
        audio_channels=audio_channels,
        is_dual_audio=bool(_DUAL_AUDIO_RE.search(raw)),
        is_dub=bool(_DUB_RE.search(raw)),
        is_multi_sub=bool(_MULTI_SUB_RE.search(raw)),
        crc32=crc_match.upper() if crc_match else None,
        extension=extension,
    )
