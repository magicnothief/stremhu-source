"""
Címnormalizálás és -egyeztetés.

A Nyaa találatok címe és a metaadat szolgáltatóktól kapott cím ritkán egyezik
karakterre: "Frieren: Beyond Journey's End" vs "Frieren Beyond Journeys End",
"DAN DA DAN" vs "Dandadan", "SPY x FAMILY" vs "SPY×FAMILY".
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

_SEASON_NOISE_RE = re.compile(
    r"\b(?:season\s*\d{1,2}|s\d{1,2}|\d{1,2}(?:st|nd|rd|th)\s+season|"
    r"part\s*\d{1,2}|cour\s*\d{1,2}|final\s+season)\b",
    re.IGNORECASE,
)

_PUNCTUATION_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")

_CHARACTER_ALIASES = {
    "×": "x",
    "✕": "x",
    "＆": "&",
    "’": "'",
    "‘": "'",
    "“": '"',
    "”": '"',
    "–": "-",
    "—": "-",
    "～": "~",
    "・": " ",
    "　": " ",
}

# Gyakori, jelentés nélküli töltelékszavak a normalizált összevetéshez
_STOP_TOKENS = frozenset({"the", "a", "an"})


def normalize_title(text: str) -> str:
    """Kisbetűs, írásjel nélküli alak az összevetéshez."""
    if not text:
        return ""

    normalized = unicodedata.normalize("NFKC", text)
    for source, target in _CHARACTER_ALIASES.items():
        normalized = normalized.replace(source, target)

    normalized = normalized.lower()
    normalized = _PUNCTUATION_RE.sub(" ", normalized)
    normalized = _WHITESPACE_RE.sub(" ", normalized)
    return normalized.strip()


def normalize_for_matching(text: str) -> str:
    """Normalizálás az évad-jelölések eltávolításával."""
    return normalize_title(_SEASON_NOISE_RE.sub(" ", text or ""))


def has_season_marker(text: str) -> bool:
    """Igaz, ha a cím évadjelölést visel ("2nd Season", "Part 2", "S2")."""
    return bool(_SEASON_NOISE_RE.search(text or ""))


def title_tokens(text: str) -> tuple[str, ...]:
    return tuple(
        token
        for token in normalize_for_matching(text).split()
        if token and token not in _STOP_TOKENS
    )


def _squash(text: str) -> str:
    """Szóközök nélküli alak: 'dan da dan' -> 'dandadan'."""
    return normalize_for_matching(text).replace(" ", "")


def similarity(left: str, right: str) -> float:
    """0.0 - 1.0 közötti hasonlóság két cím között."""
    left_normalized = normalize_for_matching(left)
    right_normalized = normalize_for_matching(right)

    if not left_normalized or not right_normalized:
        return 0.0

    if left_normalized == right_normalized:
        return 1.0

    left_squashed, right_squashed = _squash(left), _squash(right)
    if left_squashed == right_squashed:
        return 0.98

    # A kiadás címét gyakran az epizód címe követi, a szóhasználat pedig
    # eltérhet ("DAN DA DAN ..." vs "Dandadan"), ezért a szóközök nélküli
    # alakon előtag-egyezést is nézünk.
    shorter_squashed, longer_squashed = sorted((left_squashed, right_squashed), key=len)
    if len(shorter_squashed) >= 6 and longer_squashed.startswith(shorter_squashed):
        return 0.93

    left_tokens = title_tokens(left)
    right_tokens = title_tokens(right)

    if left_tokens and right_tokens:
        shorter, longer = sorted((left_tokens, right_tokens), key=len)
        # A rövidebb cím a hosszabb elejét adja (a kiadás címe után gyakran
        # az epizód címe következik)
        if longer[: len(shorter)] == shorter:
            return 0.95

        overlap = len(set(shorter) & set(longer))
        containment = overlap / len(shorter)
        if containment >= 0.999:
            return 0.9
        if containment > 0:
            return max(0.5 * containment, _ratio(left_squashed, right_squashed))

    return _ratio(left_squashed, right_squashed)


def _ratio(left: str, right: str) -> float:
    return SequenceMatcher(None, left, right).ratio()


def best_similarity(candidates: tuple[str, ...], known: tuple[str, ...]) -> float:
    """A legjobb egyezés a kiadás címei és az ismert címek között."""
    best = 0.0
    for candidate in candidates:
        for reference in known:
            score = similarity(candidate, reference)
            if score > best:
                best = score
                if best >= 1.0:
                    return best
    return best


def matches_any(
    candidates: tuple[str, ...],
    known: tuple[str, ...],
    threshold: float = 0.85,
) -> bool:
    if not known:
        return False
    return best_similarity(candidates, known) >= threshold


# Egytokenes rövidítés ("TenSura") nem elég horgony: a spin-off neve
# ("Tensura Nikki") ugyanezzel a szóval kezdődik.
_MIN_ANCHOR_TOKENS = 2


# Évszám csak akkor azonosít sorozatot, ha szó-határok fogják közre: a
# "[2014ABCD]" ellenőrzőösszeg nem évszám.
_YEAR_RE = re.compile(r"(?<!\w)(19|20)\d{2}(?!\w)")


def sole_release_year(name: str) -> int | None:
    """
    A kiadás nevében szereplő egyetlen évszám.

    A kiadók évszámmal is jelölik, melyik sorozatról van szó
    ("[Judas] Fairy Tail (2014) - 001"). Évszám-tartomány ("2009-2014") vagy
    több évszám nem azonosít egyetlen sorozatot, ezért ott nem döntünk.
    """
    years = {int(match.group()) for match in _YEAR_RE.finditer(name or "")}

    if len(years) != 1:
        return None

    return years.pop()


def _token_span(haystack: tuple[str, ...], needle: tuple[str, ...]) -> int | None:
    """A `needle` első összefüggő előfordulásának kezdete a `haystack`-ben."""
    if not needle or len(needle) > len(haystack):
        return None

    for start in range(len(haystack) - len(needle) + 1):
        if haystack[start : start + len(needle)] == needle:
            return start

    return None


def names_another_work(name: str, foreign_titles: tuple[str, ...]) -> bool:
    """
    Igaz, ha a név egy másik mű teljes címét tartalmazza összefüggően.

    Hasonlóság itt nem elég: a parser a "100"-at epizódszámnak veszi, és a
    maradék "Fairy Tail Years Quest" a sorozat címéhez hasonlít jobban
    (0,930), mint a spin-offéhoz (0,900). A teljes cím összefüggő
    előfordulása viszont egyértelmű.

    A vegyes csomagban ("Fairy Tail Complete Series + 100 Years Quest") a
    másik cím nem áll össze egybefüggően, ezért az ilyen csomag megmarad - és
    ez a helyes: a kért epizód tényleg benne van.
    """
    tokens = title_tokens(name)
    if not tokens:
        return False

    return any(
        _token_span(tokens, title_tokens(foreign)) is not None
        for foreign in foreign_titles
        if foreign
    )


def leads_with_foreign_title(title: str, known: tuple[str, ...]) -> bool:
    """
    Igaz, ha a kiadás címét egy másik mű címe vezeti be.

    A spin-off kiadások a szülősorozat címét is kiírják
    ("Tensura Nikki - Tensei Shitara Slime Datta Ken"), ezért a puszta
    hasonlóság elfogadja őket. A Slime Diaries epizódjai viszont 01-től
    számozódnak, így a core az első részt a rossz sorozatból szolgálná ki.

    A sorrend dönt. Ha az ismert cím vezet, a mögötte álló rész évad- vagy
    ívcím ("Kimetsu no Yaiba: Katanakaji no Sato-hen"), tehát ugyanaz a mű. Ha
    viszont az ismert cím mögé kerül, előtte egy másik mű címe áll.

    Ismert cím nélkül (eltérő átírás) nem döntünk: a találat marad.
    """
    tokens = title_tokens(title)
    if not tokens:
        return False

    earliest: int | None = None

    for reference in known:
        reference_tokens = title_tokens(reference)
        if len(reference_tokens) < _MIN_ANCHOR_TOKENS:
            continue

        span = _token_span(tokens, reference_tokens)
        if span is None:
            continue

        if earliest is None or span < earliest:
            earliest = span

    return earliest is not None and earliest > 0


_QUERY_NOISE_RE = re.compile(r"['’]", re.UNICODE)
_MAX_QUERIES = 4
_SHORT_QUERY_TOKENS = 3

# A kettőspontot csak akkor tekintjük alcím-határnak, ha szóköz követi - így a
# "Re:Zero kara Hajimeru Isekai Seikatsu" egyben marad.
_SUBTITLE_RE = re.compile(r"[:：]\s")
_MAIN_TITLE_TOKENS = 3
_LONG_TITLE_TOKENS = 6


def main_title(title: str) -> str:
    """
    A cím alcím nélküli eleje - vagy a teljes cím, ha a vágás nem biztonságos.

    A light novel adaptációk teljes címét ("Saijo no Osewa: Takane no
    Hanadarake na Meimonkou de, Gakuin Ichi no Ojousama ...") egyetlen Nyaa
    kiadás sem írja ki, a kiadók a főcímet használják ("Saijo no Osewa - 09").
    A Nyaa keresője minden szóra egyszerre illeszt, ezért a teljes címre
    keresve nulla találatot kapunk.

    Csak akkor vágunk, ha a főcím önmagában is elég beszédes (legalább három
    szó) és a teljes cím érdemben hosszabb nála. Így a "Frieren: Beyond
    Journey's End" és a "That Time I Got Reincarnated as a Slime" érintetlen
    marad; a címegyeztetés amúgy is végig a teljes címekkel dolgozik, a vágás
    csak a keresőkifejezést tágítja.
    """
    parts = _SUBTITLE_RE.split(title, maxsplit=1)
    if len(parts) < 2:
        return title

    head = parts[0].strip()
    if len(head.split()) < _MAIN_TITLE_TOKENS:
        return title
    if len(title.split()) <= _LONG_TITLE_TOKENS:
        return title

    return head


def _query_form(title: str) -> str:
    """A címből a Nyaa keresőjének adható, normalizált alak."""
    return normalize_title(_QUERY_NOISE_RE.sub("", main_title(title)))


def build_search_queries(titles: tuple[str, ...]) -> tuple[str, ...]:
    """
    Keresőkifejezések összeállítása a feloldott címekből.

    A Nyaa kereső az összes szóra egyszerre illeszt, ezért a hosszú címekből
    egy rövidített változatot is felveszünk - így a "Sousou no Frieren" és a
    "Frieren: Beyond Journey's End" alakot is megtaláljuk.
    """
    queries: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        cleaned = value.strip()
        if not cleaned or cleaned.lower() in seen:
            return
        seen.add(cleaned.lower())
        queries.append(cleaned)

    for title in titles:
        normalized = _query_form(title)
        if not normalized:
            continue

        add(normalized)

        tokens = normalized.split()
        if len(tokens) > _SHORT_QUERY_TOKENS:
            add(" ".join(tokens[:_SHORT_QUERY_TOKENS]))

        if len(queries) >= _MAX_QUERIES:
            break

    return tuple(queries[:_MAX_QUERIES])


_MAX_EPISODE_QUERIES = 6
_TARGETED_TITLE_COUNT = 2


def _targeted_titles(titles: tuple[str, ...], limit: int) -> list[str]:
    """
    Címenként egy keresőkifejezés, a megadott darabszámig.

    A `build_search_queries` egy hosszú címből két lekérdezést is készít (teljes
    és rövidített), ezért a lista elejére nyúlva ugyanannak a címnek a két
    változatát kapnánk. A kiadók viszont vagy a romaji, vagy az angol címet
    használják, így az epizódra szűkített lekérdezéseket különböző címek között
    osztjuk el.
    """
    result: list[str] = []

    for title in titles:
        normalized = _query_form(title)
        if not normalized or normalized in result:
            continue

        result.append(normalized)
        if len(result) >= limit:
            break

    return result


def build_episode_queries(
    titles: tuple[str, ...],
    season: int,
    episode: int,
    absolute: int | None = None,
) -> tuple[str, ...]:
    """
    Egy konkrét epizódra szűkített keresőkifejezések.

    Hosszú sorozatoknál (One Piece) a puszta címre keresve csak a legfrissebb
    részek jönnek vissza, ezért a sorszámot is beletesszük a lekérdezésbe.
    A kiadók két írásmódot használnak - folytatólagos sorszámot ("- 1174") és
    évad/epizód alakot ("S23E20") -, ezért mindkettőre keresünk.

    A lista végén marad egy tág lekérdezés is, mert a csomagok (batch, évad
    pack) nevében nincs benne az epizódszám.
    """
    base = build_search_queries(titles)
    if not base:
        return ()

    queries: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        cleaned = value.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            queries.append(cleaned)

    for title in _targeted_titles(titles, _TARGETED_TITLE_COUNT):
        if absolute:
            add(f"{title} {absolute:02d}")
        add(f"{title} s{season:02d}e{episode:02d}")

    # Tág lekérdezés a csomagokhoz. A régebbi részek jellemzően csak batch
    # csomagban érhetők el, amit a puszta címre keresve nem találnánk meg, mert
    # a Nyaa a legfrissebb találatokat adja vissza elsőként.
    add(base[0])
    add(f"{base[0]} batch")

    # Ha maradt hely, a legvalószínűbb cím rövidített alakjával is próbálkozunk:
    # a hosszú címeket a kiadók gyakran csonkolják.
    for title in base[1:2]:
        if absolute:
            add(f"{title} {absolute:02d}")
        add(f"{title} s{season:02d}e{episode:02d}")

    return tuple(queries[:_MAX_EPISODE_QUERIES])
