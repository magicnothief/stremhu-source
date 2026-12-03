"""
Kiadó (release group) kezelés: szűrés és badge.

Két, egymástól független dolgot csinál:

1. `PublisherPolicy` - eldönti, hogy egy kiadás megfelel-e a felhasználó által
   beállított kiadólistának, és megadja a rendezési sorrendet.

2. `register_publisher_attributes()` - a beállított kiadókat felveszi a core
   attribútum-nyilvántartásába egy külön "Kiadó" kategória alatt. Ettől a
   kiadó megjelenik a stream attribútumai között (badge), és a meglévő
   preferencia-kezelővel szűrhető/rendezhető lesz - anélkül, hogy bármelyik
   core fájlt módosítanánk.

   A regisztráció kizárólag *hozzáad* meglévő, egyszerű adatszerkezetekhez.
   Ha az upstream átalakítja ezeket, a regisztráció csendben kimarad
   (a provider és a szűrés attól még működik).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.modules.media_attributes.models import MediaAttributeModel

logger = logging.getLogger("NyaaPublishers")

PUBLISHER_PREFERENCE_ID = "nyaa-publisher"
PUBLISHER_ATTRIBUTE_PREFIX = "nyaa-pub-"

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def normalize_publisher(name: str | None) -> str:
    """'Erai-raws' / 'erai raws' / '[Erai-Raws]' -> 'erairaws'."""
    if not name:
        return ""
    return _NON_ALNUM_RE.sub("", name.strip().lower())


def publisher_badge(name: str | None) -> str | None:
    """A kliensnek küldött badge szöveg: '[ToonsHub]'."""
    cleaned = (name or "").strip().strip("[]()")
    return f"[{cleaned}]" if cleaned else None


def publisher_attribute_id(name: str) -> str:
    return f"{PUBLISHER_ATTRIBUTE_PREFIX}{normalize_publisher(name)}"


def publisher_pattern(name: str) -> str:
    """
    Reguláris kifejezés, amivel a core parser felismeri a kiadót a
    torrent névben. Két alakot kezel:
      - szögletes zárójeles előtag:  [ToonsHub]
      - scene stílusú aláírás:       ...H.264-VARYG
    """
    escaped = re.escape(name.strip())
    # A szóközök és elválasztók helyett rugalmas illesztés
    flexible = re.sub(r"(?:\\[ _.\-])+", r"[\\s._-]*", escaped)
    return rf"(?:\[\s*{flexible}\s*\]|-{flexible}(?:\b|$))"


@dataclass(frozen=True)
class PublisherPolicy:
    """A beállított kiadólista alapján szűr és rangsorol."""

    publishers: tuple[str, ...] = ()
    mode: str = "only"

    @property
    def enabled(self) -> bool:
        return bool(self.publishers)

    @property
    def is_strict(self) -> bool:
        return self.enabled and self.mode == "only"

    @property
    def _normalized(self) -> tuple[str, ...]:
        return tuple(normalize_publisher(name) for name in self.publishers)

    def matches(self, release_group: str | None) -> bool:
        """Igaz, ha a kiadó szerepel a beállított listán."""
        if not self.enabled:
            return True
        normalized = normalize_publisher(release_group)
        return bool(normalized) and normalized in self._normalized

    def allows(self, release_group: str | None) -> bool:
        """Szigorú módban csak a listán szereplő kiadókat engedjük át."""
        if not self.is_strict:
            return True
        return self.matches(release_group)

    def rank(self, release_group: str | None) -> int:
        """Rendezési súly: a listán előrébb szereplő kiadó kisebb értéket kap."""
        normalized = normalize_publisher(release_group)
        try:
            return self._normalized.index(normalized)
        except ValueError:
            return len(self.publishers) + 1

    def canonical_name(self, release_group: str | None) -> str | None:
        """A beállításban megadott írásmód visszaadása (badge-hez)."""
        normalized = normalize_publisher(release_group)
        for configured in self.publishers:
            if normalize_publisher(configured) == normalized:
                return configured
        return release_group


# ──────────────────────────────────────────────
# Badge regisztráció a core attribútum-nyilvántartásba
# ──────────────────────────────────────────────

_registered_ids: set[str] = set()


def _build_attributes(publishers: tuple[str, ...]) -> list[MediaAttributeModel]:
    from app.modules.media_attributes.models import MediaAttributeModel

    attributes: list[MediaAttributeModel] = []
    for index, publisher in enumerate(publishers):
        if not normalize_publisher(publisher):
            continue
        attribute_id = publisher_attribute_id(publisher)
        attributes.append(
            MediaAttributeModel(
                id=attribute_id,
                name=publisher,
                short_name=publisher_badge(publisher),
                preference_id=PUBLISHER_PREFERENCE_ID,
                pattern=publisher_pattern(publisher),
                description=f"A(z) {publisher} kiadó által készített anime kiadás.",
                order=index,
            )
        )
    return attributes


def _register_preference() -> bool:
    from app.modules.preferences.models import PreferenceModel
    from app.modules.preferences.seeds import DEFAULT_PREFERENCES

    if any(
        preference.id == PUBLISHER_PREFERENCE_ID for preference in DEFAULT_PREFERENCES
    ):
        return True

    DEFAULT_PREFERENCES.append(
        PreferenceModel(
            id=PUBLISHER_PREFERENCE_ID,
            name="Kiadó (anime)",
            description="Az anime kiadás készítője (release group).",
            emoji="✍️",
            allow_best_torrent_grouping=True,
        )
    )
    return True


def _refresh_derived_caches() -> None:
    """
    A core néhány modulja importáláskor épít gyorsítótárat a seed listákból.
    Ha ezek már betöltődtek, frissítjük őket, különben a most regisztrált
    attribútumok csak újraindítás után látszanának.
    """
    import re as _re
    import sys

    utils = sys.modules.get("app.modules.media_attributes.utils")
    if utils is not None:
        from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES

        # Helyben módosítjuk, nem újrakötjük: így az esetleges közvetlen
        # (`from ... import ATTRIBUTES_MAP`) hivatkozások is a friss adatot látják.
        attributes_map = getattr(utils, "ATTRIBUTES_MAP", None)
        if isinstance(attributes_map, dict):
            attributes_map.clear()
            attributes_map.update(
                {attribute.id: attribute for attribute in DEFAULT_ATTRIBUTES}
            )

    parser = sys.modules.get("app.modules.media_attributes.parser")
    if parser is not None:
        from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES
        from app.modules.preferences.seeds import DEFAULT_PREFERENCES

        parser._PREFERENCE_MULTIPLE_MAP.update(
            {preference.id: preference.multiple for preference in DEFAULT_PREFERENCES}
        )

        grouped = parser._GROUPED_ATTRIBUTES
        grouped[PUBLISHER_PREFERENCE_ID] = [
            (_re.compile(attribute.pattern, _re.IGNORECASE), attribute)
            for attribute in DEFAULT_ATTRIBUTES
            if attribute.preference_id == PUBLISHER_PREFERENCE_ID
            and isinstance(attribute.pattern, str)
        ]


def register_publisher_attributes(publishers: tuple[str, ...]) -> tuple[str, ...]:
    """
    A megadott kiadókat felveszi a core attribútumlistába.

    Idempotens: ismételt hívásnál a korábban felvett bejegyzéseket lecseréli.
    Visszaadja a ténylegesen regisztrált attribútum azonosítókat.
    """
    global _registered_ids

    try:
        from app.modules.media_attributes.seeds import DEFAULT_ATTRIBUTES
    except Exception:
        logger.warning(
            "A core attribútum seedek nem érhetők el, "
            "a Nyaa kiadói badge-ek kimaradnak."
        )
        return ()

    try:
        # Korábbi regisztráció eltávolítása (pl. módosított kiadólista esetén)
        if _registered_ids:
            DEFAULT_ATTRIBUTES[:] = [
                attribute
                for attribute in DEFAULT_ATTRIBUTES
                if attribute.id not in _registered_ids
            ]
            _registered_ids = set()

        if not publishers:
            _refresh_derived_caches()
            return ()

        _register_preference()

        attributes = _build_attributes(publishers)
        existing = {attribute.id for attribute in DEFAULT_ATTRIBUTES}
        added = [attribute for attribute in attributes if attribute.id not in existing]

        DEFAULT_ATTRIBUTES.extend(added)
        _registered_ids = {attribute.id for attribute in added}

        _refresh_derived_caches()

        logger.info(
            "✅ %d Nyaa kiadói badge regisztrálva: %s",
            len(_registered_ids),
            ", ".join(publishers),
        )
        return tuple(sorted(_registered_ids))
    except Exception:
        logger.exception(
            "Nem sikerült regisztrálni a Nyaa kiadói attribútumokat, "
            "a badge-ek kimaradnak."
        )
        return ()
