import re

from app.modules.media_attributes.parser import clean_torrent_name


class SeriesParser:
    # 1. FILE-LEVEL PATTERNS (Looking for exact SxxExx or Episodes)
    PATTERN_STANDARD = re.compile(
        r"s(\d{1,2})[ ._-]?e(\d{1,4})(?:(?:[ ._-]?-?[ ._-]?e)(\d{1,4}))?\b",
        re.IGNORECASE,
    )
    PATTERN_X_FORMAT = re.compile(
        r"\b(\d{1,2})x(\d{1,4})(?:-x?(\d{1,4}))?\b",
        re.IGNORECASE,
    )
    PATTERN_EXPLICIT = re.compile(
        r"\bseason[ ._-]?(\d{1,2})[ ._-]?(?:episode|ep)[ ._-]?(\d{1,4})(?:-(?:episode|ep)?[ ._-]?(\d{1,4}))?\b",
        re.IGNORECASE,
    )
    PATTERN_HUNGARIAN = re.compile(
        r"\b(\d{1,2})\.?\s*(?:évad|evad).*?(\d{1,4})\.?\s*(?:rész|resz)?(?:[ ._-]?(?:-|to)[ ._-]?(\d{1,4})\.?\s*(?:rész|resz)?)?",
        re.IGNORECASE,
    )
    # Batch kiadások epizód-tartománya: "01 ~ 12", "001-366", "(01-24)".
    # Legfeljebb 3 jegyű számokra illesztünk, így az évszámok kimaradnak, a
    # bevezető (?<![\d-]) pedig a dátumokat zárja ki: a "2024-05-13" második
    # fele különben 5-13. epizódnak látszana.
    PATTERN_EPISODE_RANGE = re.compile(r"(?<![\d-])\b(\d{1,3})\s*[-~]\s*(\d{1,3})\b")
    PATTERN_FALLBACK_EPISODE = re.compile(
        r"\b(?:e|ep|episode[ ._-]?)(\d{1,4})(?:(?:[ ._-]?-?[ ._-]?e)(\d{1,4}))?\b|\b(\d{1,4})\.?\s*(?:rész|resz)(?:[ ._-]?-[ ._-]?(\d{1,4})\.?\s*(?:rész|resz)?)?\b",
        re.IGNORECASE,
    )

    # Csomag-jelölők: az utánuk álló szám a kiadvány sorszáma, nem epizódszám.
    # A "Bleach: Set 1" magányos "1"-e enélkül az 1. epizódnak látszik, és a
    # StreamFileResolver a teljes dobozos kiadásból a legnagyobb fájlt adja
    # vissza - miközben a csomag fájljai között ott van a tényleges epizód.
    PATTERN_PACK_LABEL = re.compile(
        r"\b(?:box[ ._-]?set|set|vol|volume|disc|disk|cd|collection)[ ._-]*\d{1,3}\b",
        re.IGNORECASE,
    )

    # A "Part 2" csak akkor a kiadvány sorszáma, ha az évadot már ismerjük
    # ("Show S01 Part 2" = az évad második fele). Évad nélkül viszont epizód:
    # a "Band of Brothers Part 5" az 5. rész, és nem dobhatjuk el a számot.
    PATTERN_SEASON_PART_LABEL = re.compile(
        r"\bpart[ ._-]*\d{1,3}\b",
        re.IGNORECASE,
    )

    # Cleaners for standalone episode extraction
    PATTERN_CLEAN_RESOLUTIONS = re.compile(
        r"\b\d{3,4}\s*[xX]\s*\d{3,4}\b|(1080|720|2160|480|576|540|20\d{2}|19\d{2})",
        re.IGNORECASE,
    )
    PATTERN_ALONE_EPISODE = re.compile(r"\b(\d{1,4})\b")

    # Anime-stílusú évad + epizód ("[SubsPlease] Show S2 - 10", "Show 4th Season - 17").
    # A clean_torrent_name() a " - " elválasztót szóközre cseréli, ezért itt már
    # csak "s2 10" / "4th season 17" alakban látjuk őket.
    #
    # A lezáró (?![\d-]) őrszem kötelező: enélkül az évadcsomagok epizód-
    # tartománya ("Show S01 001-100") egyetlen epizódnak látszana, és a
    # StreamFileResolver a csomag legnagyobb fájlját adná vissza minden
    # epizód-kérésre. Az epizódszám ezért is maximum 3 jegyű.
    PATTERN_ORDINAL_SEASON_EPISODE = re.compile(
        r"\b(\d{1,2})(?:st|nd|rd|th)\s+seasons?\s+(\d{1,3})(?:v\d+)?(?![\w-])",
        re.IGNORECASE,
    )
    # A lezáró (?![\w-]) miatt az epizódszámot csak akkor fogadjuk el, ha nem
    # tapad hozzá további szöveg: a "S01 10bit" évadcsomagból különben 10. rész
    # lenne, és a resolver a csomag legnagyobb fájlját adná vissza.
    # A "v2" a javított újrakiadás jelölése ("S2 - 01v2"), ezért az epizódszám
    # után megengedett - minden más rátapadó szöveg viszont kizáró ok.
    PATTERN_SEASON_EPISODE_PAIR = re.compile(
        r"\bs(?:eason)?\s*(\d{1,2})\s+(\d{1,3})(?:v\d+)?(?![\w-])",
        re.IGNORECASE,
    )

    # 2. FOLDER-LEVEL PATTERNS (Looking only for Seasons)
    # Sorszámozott évad epizód nélkül ("Show 4th Season [Batch]"). Az általános
    # PATTERN_SEASON_LIST előtt kell futnia, mert az a "4th Season 17" szövegből
    # a "season 17" részt illesztené, azaz a 17. epizódot 17. évadnak olvasná.
    PATTERN_ORDINAL_SEASON = re.compile(
        r"\b(\d{1,2})(?:st|nd|rd|th)\s+seasons?\b",
        re.IGNORECASE,
    )
    PATTERN_MULTI_SEASON = re.compile(
        r"\b(?:s\d{1,2}[ ._+]+)+s\d{1,2}\b", re.IGNORECASE
    )
    PATTERN_SEASON_LIST = re.compile(
        r"\b(?:seasons?|s|évad|evad)[ ._-]?(\d{1,2}(?:\s*(?:-|to|,|&|and|\+)\s*(?:seasons?|s)?\s*\d{1,2})*)\b|"
        r"\b(\d{1,2}(?:\s*(?:-|to|,|&|and|\+)\s*\d{1,2})*)\.?\s*(?:évad|evad)\b",
        re.IGNORECASE,
    )

    # Az anime kiadások nevének végén CRC32 ellenőrzőösszeg áll, pl.
    # "[SubsPlease] Show - 04 (1080p) [E31E5652].mkv". Az "E31E5652" alakot az
    # epizód-minta "e31"-től "e5652"-ig tartó tartománynak olvassa, így a kiadás
    # a 4. rész helyett a 31-131. részekre illeszkedne - vagyis eltűnne a
    # listából. A nyolc hexadecimális jegy egyértelműen ellenőrzőösszeg.
    PATTERN_CRC_HASH = re.compile(r"\[[0-9a-f]{8}\]", re.IGNORECASE)

    def __init__(self, name: str):
        cleaned = self.PATTERN_CRC_HASH.sub(" ", name)
        self.name_lower = clean_torrent_name(cleaned).lower()

    @staticmethod
    def _expand_range(start: str, end: str | None) -> list[int]:
        start_int = int(start)
        if not end:
            return [start_int]
        end_int = int(end)
        if end_int < start_int:
            return [start_int]
        if end_int - start_int > 100:
            end_int = start_int + 100
        return list(range(start_int, end_int + 1))

    @staticmethod
    def _parse_season_list(s: str) -> list[int]:
        s_norm = re.sub(r"\s*(?:-|to)\s*", "-", s)
        tokens = re.split(r"[ ,&+]+|\band\b", s_norm)
        seasons = []
        for token in tokens:
            token = token.strip().lower()
            if not token:
                continue
            token = re.sub(r"(?:seasons?|s)", "", token)
            range_match = re.match(r"^(\d{1,2})-(\d{1,2})$", token)
            if range_match:
                seasons.extend(
                    SeriesParser._expand_range(
                        range_match.group(1), range_match.group(2)
                    )
                )
            else:
                num_match = re.match(r"^(\d{1,2})$", token)
                if num_match:
                    seasons.append(int(num_match.group(1)))
        return sorted(list(set(seasons)))

    def parse(
        self,
        context_seasons: list[int] | None = None,
        absolute_numbering: bool = False,
    ) -> tuple[list[int], list[int]]:
        """
        Univerzális parser mappákhoz és fájlokhoz.
        Megpróbálja feloldani az évadokat és az epizódokat.

        Az `absolute_numbering` akkor igaz, ha a torrent (vagy a mappa) neve
        folyamatos epizód-számozású csomagot jelöl ("Bleach - 001 ~ 366").
        Ilyenkor a benne lévő "101" a 101. epizód, nem S01E01.
        """
        # 1. Exact matches (S01E01)
        s, e = self._match_exact_sxx_exx()
        if s or e:
            return s, e

        # 2. Évadok keresése (pl. "Season 1", "S01-S03")
        s, without_seasons = self._extract_seasons(self.name_lower)

        # 3. Kifejezett epizódok keresése (pl. "E01", "Episode 5") - már az
        # évad nélküli szövegen, különben az évad-tartomány ("1-10. évad")
        # epizód-tartománynak látszana.
        e, cleaned = self._extract_episodes(without_seasons)

        # Ha bármelyik konkrét (évad vagy epizód) megvan, visszatérünk
        if s or e:
            return s, e

        # 4. Standalone fallback (tisztán számok, pl. "05")
        return self._extract_standalone_episode(
            cleaned, context_seasons, absolute_numbering, s
        )

    def _match_exact_sxx_exx(self) -> tuple[list[int], list[int]]:
        patterns = [
            self.PATTERN_STANDARD,
            self.PATTERN_X_FORMAT,
            self.PATTERN_EXPLICIT,
            self.PATTERN_HUNGARIAN,
        ]
        for pattern in patterns:
            match = pattern.search(self.name_lower)
            if match:
                season = int(match.group(1))
                episodes = self._expand_range(match.group(2), match.group(3))
                return [season], episodes

        # Anime-stílusú évad + epizód (tartomány nélkül, egyetlen epizód).
        for pattern in (
            self.PATTERN_ORDINAL_SEASON_EPISODE,
            self.PATTERN_SEASON_EPISODE_PAIR,
        ):
            match = pattern.search(self.name_lower)
            if match:
                return [int(match.group(1))], [int(match.group(2))]

        return [], []

    def _extract_seasons(self, text: str) -> tuple[list[int], str]:
        seasons: list[int] = []

        # A sorszámozott évadokat előre kiszedjük a szövegből, különben az
        # általános évad-minta a mögöttük álló számot évadként értelmezné.
        ordinal_matches = list(self.PATTERN_ORDINAL_SEASON.finditer(text))
        if ordinal_matches:
            seasons = sorted({int(match.group(1)) for match in ordinal_matches})
            text = self.PATTERN_ORDINAL_SEASON.sub(" ", text)

        multi_s_match = self.PATTERN_MULTI_SEASON.search(text)

        if multi_s_match:
            seasons = sorted(
                {
                    *seasons,
                    *(
                        int(s)
                        for s in re.findall(r"s(\d{1,2})", multi_s_match.group(0))
                    ),
                }
            )
            text = self.PATTERN_MULTI_SEASON.sub(" ", text)
        else:
            s_matches = list(self.PATTERN_SEASON_LIST.finditer(text))
            if s_matches:
                seasons_set = set(seasons)
                for s_match in s_matches:
                    val = s_match.group(1) or s_match.group(2)
                    if val:
                        seasons_set.update(self._parse_season_list(val))
                if seasons_set:
                    seasons = sorted(list(seasons_set))
                text = self.PATTERN_SEASON_LIST.sub(" ", text)

        return seasons, text

    def _extract_episodes(self, text: str) -> tuple[list[int], str]:
        episodes: list[int] = []

        # Az epizód-tartományt előbb nézzük: a "001 ~ 366" magányos számként
        # 1. epizódnak látszana, és a StreamFileResolver a teljes sorozat
        # csomagjából a legnagyobb fájlt adná vissza az 1. rész helyett.
        range_match = self.PATTERN_EPISODE_RANGE.search(text)
        if range_match:
            episodes = self._expand_range(range_match.group(1), range_match.group(2))
            if len(episodes) > 1:
                return episodes, self.PATTERN_EPISODE_RANGE.sub(" ", text)
            episodes = []

        e_match = self.PATTERN_FALLBACK_EPISODE.search(text)

        if e_match:
            if e_match.group(1):
                episodes = self._expand_range(e_match.group(1), e_match.group(2))
            elif e_match.group(3):
                episodes = self._expand_range(e_match.group(3), e_match.group(4))
            text = self.PATTERN_FALLBACK_EPISODE.sub(" ", text)

        return episodes, text

    def _extract_standalone_episode(
        self,
        text: str,
        current_seasons: list[int] | None,
        absolute_numbering: bool = False,
        detected_seasons: list[int] | None = None,
    ) -> tuple[list[int], list[int]]:
        episodes: list[int] = []
        seasons = list(current_seasons) if current_seasons is not None else []
        # A "Part N" értelmezéséhez az is számít, hogy a névben volt-e évad.
        seasons_known = bool(seasons) or bool(detected_seasons)

        file_part = text.split("/")[-1]
        file_name_only = re.sub(r"\.[^.]+$", "", file_part)

        cleaned_file_part = file_name_only
        if not absolute_numbering:
            # Folyamatos számozásnál a 480. vagy 720. rész valódi epizódszám,
            # nem felbontás - a csomag neve már elárulta, hogy melyikről van szó.
            cleaned_file_part = self.PATTERN_CLEAN_RESOLUTIONS.sub(
                "", cleaned_file_part
            )

        cleaned_file_part = self.PATTERN_PACK_LABEL.sub(" ", cleaned_file_part)

        if seasons_known:
            cleaned_file_part = self.PATTERN_SEASON_PART_LABEL.sub(
                " ", cleaned_file_part
            )
        alone_eps = self.PATTERN_ALONE_EPISODE.findall(cleaned_file_part)

        if alone_eps:
            # Heurisztika a legvalószínűbb epizód kiválasztására:
            # 1. Ha van 0-val kezdődő (pl. "01", "05"), az a legbiztosabb.
            # 2. Egyébként a legutolsó magányos szám (mert a címben lévő számok előrébb vannak).
            best_ep = alone_eps[-1]
            for ep_str in reversed(alone_eps):
                if ep_str.startswith("0") and len(ep_str) >= 2:
                    best_ep = ep_str
                    break

            ep_num = int(best_ep)
            if ep_num < 2000:
                episodes = [ep_num]

                # A három jegyű szám általában SxxExx-et takar (105 -> S01E05),
                # folyamatos számozású csomagban viszont valódi epizódszám:
                # ott a "101" a 101. rész, és a szétbontása ütközne az 1.
                # résszel - a resolver pedig a nagyobb fájlt választaná.
                if ep_num >= 100 and not absolute_numbering:
                    s_part = ep_num // 100
                    e_part = ep_num % 100
                    episodes = [e_part]

                    if s_part not in seasons:
                        seasons.append(s_part)

        return seasons, episodes
