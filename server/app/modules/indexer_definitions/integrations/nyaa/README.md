# Nyaa provider

Anime indexer a [Nyaa](https://nyaa.one) nyilvános trackerhez.

A provider **teljes egészében ebben a mappában él**, és a meglévő
`discover_indexer_definitions()` felderítésen keresztül regisztrálódik.
Egyetlen upstream fájl sem módosul, így a repó továbbra is konfliktusmentesen
mergelhető.

## Felépítés

| Fájl | Feladat |
| --- | --- |
| `__init__.py` | Regisztrációs belépési pont (a felderítés ezt az osztályt találja meg) |
| `definition.py` | `NyaaIndexerDefinitionBase` – a `BaseIndexerDefinition` megvalósítása |
| `settings.py` | Konfiguráció környezeti változóból és JSON fájlból |
| `metadata.py` | IMDb azonosító → kereshető címek + évadszerkezet (Cinemeta, AniList) |
| `rss.py` | Nyaa RSS kliens tükör-váltással |
| `parser.py` | Kiadás cím elemző (kiadó, felbontás, sorszámozás) |
| `numbering.py` | Folytatólagos ↔ évad/epizód átváltás, csomagok lefedettsége |
| `compat.py` | Egyezés-ellenőrzés a core `SeriesParser`-rel |
| `publishers.py` | Kiadói szűrés és badge regisztráció |
| `attributes.py` | Leképezés a core `MediaAttributeKey` azonosítókra |
| `episode_matcher.py` | Epizód-illesztő a core feloldóhoz (folytatólagos sorszámozás) |
| `anime_ids.py` | Anime katalógus azonosítók (Kitsu / MAL / AniList / AniDB) feloldása IMDb-re |
| `upstream_patches/` | A két core patch (mindkettő alkalmazva) |

A tesztek a `server/tests/nyaa/` mappában vannak (szintén új fájlok).

## Beállítás

A Nyaa nyilvános tracker, de a StremHU minden indexerhez fiókot vár. A
felületen vedd fel a **Nyaa** indexert tetszőleges felhasználónévvel és
jelszóval – ezeket a provider nem használja, a „bejelentkezés” csak azt
ellenőrzi, hogy elérhető-e valamelyik tükör.

A provider beállításai környezeti változóból (magasabb prioritás) vagy a
`data/system/nyaa.json` fájlból jönnek.

### Környezeti változók

| Változó | Alapérték | Leírás |
| --- | --- | --- |
| `NYAA_PUBLISHERS` | *(üres)* | Vesszővel elválasztott kiadólista, pl. `ToonsHub,SubsPlease,Erai-raws`. Üresen nincs kiadói szűrés. |
| `NYAA_PUBLISHER_MODE` | `only` | `only` = csak a listán szereplő kiadók; `prefer` = mindet visszaadjuk, de a listázottak kerülnek előre. |
| `NYAA_PUBLISHER_BADGES` | `true` | Kiadói badge hozzáfűzése a stream attribútumaihoz. |
| `NYAA_MIRRORS` | `nyaa.si, nyaa.one, nyaa.media` | Keresésre használt tükrök. Lásd: *Tükrök és letöltés*. |
| `NYAA_DOWNLOAD_MIRRORS` | `nyaa.si, nyaa.land` | A .torrent letöltésére használt tükrök. |
| `NYAA_MAX_CONCURRENT` | `6` | Egyidejű HTTP kérések a Nyaa felé. |
| `NYAA_REQUESTS_PER_SECOND` | `8.0` | Kérés/másodperc korlát (429 elkerülése). |
| `NYAA_CATEGORIES` | `1_2` | Nyaa kategóriák (`1_2` = Anime – English-translated, `1_0` = összes anime). |
| `NYAA_TIMEOUT` | `12.0` | HTTP időtúllépés másodpercben. |
| `NYAA_MAX_RETRIES` | `2` | Újrapróbálkozások száma tükrönként. |
| `NYAA_MIN_SEEDERS` | `1` | Ennél kevesebb seederrel rendelkező találatokat eldobjuk. |
| `NYAA_MAX_RESULTS` | `150` | Visszaadott torrentek maximuma. |
| `NYAA_TRUSTED_ONLY` | `false` | Csak „trusted” feltöltők találatai. |
| `NYAA_EPISODE_MATCHER` | `true` | Bejegyzés a core epizód-illesztő horogra (folytatólagos sorszámozás feloldása). |
| `NYAA_STRICT_EPISODE_MAPPING` | `true` | Tartalék szűrés, ha az illesztő nem aktív. Lásd lentebb. |
| `NYAA_ENABLE_ANILIST` | `true` | AniList lekérdezés a romaji címekért. |
| `NYAA_EXTRA_TITLES` | *(üres)* | Kézi cím-felülbírálás: `tt123=Sousou no Frieren\|Frieren,tt456=One Piece`. |

Példa `docker-compose.yaml` részlet:

```yaml
services:
  stremhu-source:
    environment:
      - NYAA_PUBLISHERS=ToonsHub,SubsPlease,Erai-raws,Yameii
      - NYAA_PUBLISHER_MODE=only
```

### JSON konfiguráció

Alternatívaként a `data/system/nyaa.json` (a `data` kötetben) is használható,
így a beállítás a konténer újralétrehozása nélkül módosítható:

```json
{
  "publishers": ["ToonsHub", "SubsPlease"],
  "publisher_mode": "only",
  "min_seeders": 2
}
```

## Tükrök és letöltés

A tükrök nem egyenrangúak:

| Tükör | RSS `<link>` | `/download/` |
| --- | --- | --- |
| `nyaa.si` | van | működik |
| `nyaa.one` → `nyaa.media` | **hiányzik** | **404** (a view oldal a nyaa.si-re mutat) |

A `nyaa.one` és a `nyaa.media` ugyanazokat a torrent azonosítókat használja,
mint a nyaa.si, de az RSS-ükből hiányzik a `<link>` elem, és a saját
`/download/` útvonaluk 404-et ad - a .torrent fájlokat a nyaa.si szolgálja ki.

Ezért két dolog kell:

1. **A `nyaa.si` az első tükör**, mert az RSS-e tartalmazza a tényleges
   letöltési linket.
2. **A letöltés is átvált tükrök között** (`download_torrent()`): ha a kapott
   URL 404-et vagy nem torrent tartalmat ad, ugyanazt az útvonalat végigpróbáljuk
   a többi tükrön is. A válasz tartalmát is ellenőrizzük (bencode `d` kezdet),
   mert egy tükör 200-as kóddal is kiszolgálhat hibaoldalt.

Enélkül a keresés találatot ad, de egyetlen stream sem jön létre: minden
`.torrent` letöltés elhasal, és a core csendben kihagyja a torrentet.

## Sebesség

A Nyaa hosztonként **sorosítja** a kéréseket (~0,5 s/kérés), és a rohamot
429-cel bünteti. A több párhuzamosság tehát nem segít - a kérések *elosztása*
igen. Ezért:

- **A keresés lekérdezései körbeforognak a kereső tükrökön.** Minden tükör
  külön sorosít, így hat lekérdezés két tükrön feleannyi idő. Mellékhatásként
  többet is találunk, mert a tükrök indexe nem teljesen azonos.
- **A letöltések kezdő tükre torrentenként forog.** A `nyaa.si` megbízható, de
  lassú; a `nyaa.land` gyors, de nincs meg nála minden torrent - a kettőt
  váltogatva, automatikus átváltással a teljesség megmarad.
- **429 esetén nem várunk, hanem másik tükröt próbálunk.** Csak akkor lépünk
  vissza (exponenciális várakozással), ha máshol sem jártunk sikerrel.
- **A csonka vagy nem torrent válaszokat kiszűrjük** (bencode `d`…`e`), és a
  következő tükrön próbáljuk újra.

Mért idők (12 stream, egy epizód, hideg cache):

| Szakasz | Előtte | Utána |
| --- | --- | --- |
| RSS keresés (6 lekérdezés) | 2 671 ms | ~1 300–2 000 ms |
| 12 db .torrent letöltése | 5 985 ms | ~3 600 ms |
| **Végponti válaszidő (hideg)** | **~9 s** | **~4–5 s** |
| Végponti válaszidő (meleg, DB cache) | – | **~1,7–1,9 s** |

Egyik lépés sem csökkenti a találatok számát: a keresés elosztása inkább
növelte (34 → 51 nyers találat).

## Kiadói badge

A beállított kiadók a `nyaa-publisher` preferencia-kategóriában
regisztrálódnak a core attribútum-nyilvántartásában. Ettől:

- a kiadó megjelenik a stream attribútumai között (`[ToonsHub]` rövid néven),
- a meglévő felületen szűrhető (kizárható) és rendezhető,
- a `behaviorHints.filename` mezőbe is bekerül.

A **Stremio stream nevében** a badge a `0001-stremio-publisher-badge.patch`
révén jelenik meg (alkalmazva):

```
[ToonsHub] | 📺 Full HD (1080p)
```

Ha a kiadólistát módosítod, a badge-ek a konténer újraindításakor frissülnek:
a `0004-provider-seed-registration.patch` révén a providerek felderítése
megelőzi a preferencia- és attribútum-szinkronizálást, így a beállított kiadók
még ugyanazon az induláson bekerülnek az adatbázisba. A listáról levett kiadók
sorai automatikusan törlődnek.

## Sorszámozás (folytatólagos / absolute)

Az anime kiadások nagy része folytatólagos sorszámot használ
(`One Piece - 1174`), a Stremio viszont évad/epizód alapon kér tartalmat.
A provider a Cinemeta évadszerkezetéből számolja ki az átváltást.

A tényleges fájlkiválasztást a core `StreamFileResolver` végzi, ami önmagában
nem ismeri ezt az átváltást. Néhány valós példa arra, hogy patch nélkül mi
történne:

| Kiadás | Valós tartalom | Amit a core kiolvasna |
| --- | --- | --- |
| `[SubsPlease] Sousou no Frieren - 33` | 2. évad 5. rész | 1. évad 33. rész |
| `[ToonsHub] One Piece EP1174` | 23. évad 20. rész | 1. évad 1174. rész |
| `[SubsPlease] One Piece - 1174` | 23. évad 20. rész | **11. évad 74. rész** |
| `[Erai-raws] Sousou no Frieren 2nd Season - 10` | 2. évad 10. rész | 10. évad, epizód nélkül |

### A megoldás: epizód-illesztő horog

A `0002-absolute-episode-matching.patch` egy opcionális horgot ad a core
feloldóhoz. A `StreamFileResolver` minden torrent-, mappa- és fájlnévnél
megkérdezi a regisztrált illesztőket:

```
matcher(imdb_id, name, series) -> True | False | None
```

- `True`  – ez a név a kért epizódot fedi
- `False` – biztosan más epizód
- `None`  – nem illetékes, döntsön a core beépített logikája

A Nyaa provider (`episode_matcher.py`) ezt a saját, tesztelt elemzőjével
válaszolja meg, a Cinemeta évadszerkezete alapján. Az illesztő **csak azokra
az IMDb azonosítókra válaszol, amelyekhez a provider már feloldotta az
évadszerkezetet** – minden más tartalomnál `None`-t ad, így a többi indexer
(nCore, BitHUmen, iNSANE, Majomparádé…) működése változatlan marad.

Amit ez megold:

- folytatólagos sorszámú epizódok a 2. évadtól (`- 33`, `EP1174`),
- évadcsomagok évadon belüli sorszámmal (`S2 (01-10) [Batch]`) – ezek korábban
  **egyáltalán nem** oldódtak fel,
- folytatólagos sorszámú csomagok (`(29-38) [Batch]`),
- és megakadályozza, hogy rossz epizód induljon el.

Mérhető hatás élesben (One Piece, `NYAA_PUBLISHERS=ToonsHub,SubsPlease,Erai-raws,Yameii`):
**0 → 29** visszaadott torrent.

### Ha a patch nincs alkalmazva

A provider észreveszi, hogy a horog hiányzik, és visszaesik a szigorú
szűrésre: minden találatnál összeveti a saját feloldását azzal, amit a core
ki fog olvasni (`compat.py`), és eltérés esetén eldobja a találatot – inkább
ne legyen stream, mint rossz epizód. Ilyenkor a több évados, folytatólagos
sorszámozású sorozatoknál csak a `SxxExx` alakú kiadások jönnek át.

A viselkedés kikapcsolható:

- `NYAA_EPISODE_MATCHER=false` – nem regisztrálunk a core horogra,
- `NYAA_STRICT_EPISODE_MAPPING=false` – nem dobunk el eltérő feloldású
  találatokat (ilyenkor előfordulhat rossz epizód).

## Epizódra célzott keresés

A `0003-series-context.patch` a kért évadot/epizódot is eljuttatja a
providerekhez - **anélkül, hogy a `BaseIndexerDefinition` szignatúrája vagy
bármelyik meglévő integráció változna**.

A megoldás egy `contextvars` alapú kérésszintű kontextus
(`app/common/series_context.py`). A `TorrentStreamsService` beállítja, és mivel
az `asyncio.create_task()` és az `asyncio.gather()` másolja az aktuális
kontextust, a keresési lánc végén a provider egyszerűen kiolvassa:

```python
from app.common.series_context import get_series_context

series = get_series_context()  # SeriesInfo | None
```

Aki nem olvassa (nCore, BitHUmen, iNSANE, Majomparádé, FileList, HunTorrent),
annak a működése bitre változatlan.

Mit ad ez a Nyaa providernek:

- **Célzott lekérdezések.** A puszta címre keresve a Nyaa a legfrissebb
  találatokat adja vissza, így a régebbi részek elérhetetlenek. A kért epizód
  ismeretében mindkét írásmódra keresünk (`one piece 1174`, `one piece s23e20`),
  plusz egy tág és egy batch lekérdezésre a csomagok miatt.
- **Pontos szűrés.** Csak azt adjuk vissza, ami a kért epizódot (vagy az azt
  tartalmazó csomagot) fedi. Ez jelentősen csökkenti a letöltött `.torrent`
  fájlok számát is, mert a core minden visszaadott torrentet leszed.

Mérhető hatás élesben (One Piece):

| Kérés | Kontextus nélkül | Kontextussal |
| --- | --- | --- |
| S01E05 (5. rész) | elérhetetlen (csak a legfrissebbek jönnek) | 10 találat |
| S23E20 (1174. rész) | 29 találat a sorozat egészére | 14 találat, mind a kért részre |

A patch a párhuzamos kérések összevonásának kulcsát is kiegészíti az
évaddal/epizóddal (`torrent_source_provider/service.py`), különben két
egyszerre kért epizód egyetlen taszkba vonódna össze, és a második rossz
találatlistát kapna.

## Core patch-ek

A `upstream_patches/` mappa tartalmazza a két, kézzel alkalmazható core
módosítást. Mindkettő alkalmazva van ebben a munkapéldányban:

| Patch | Érintett fájl | Mit ad hozzá |
| --- | --- | --- |
| `0001-stremio-publisher-badge.patch` | `stremio/schemas.py` | kiadói badge a stream nevében |
| `0002-absolute-episode-matching.patch` | `torrent_streams/utils/stream_file_resolver.py`, `torrent_streams/schemas.py` | epizód-illesztő horog |
| `0003-series-context.patch` | `common/series_context.py` (új), `torrent_streams/service.py`, `torrent_source_provider/service.py` | kért évad/epizód eljuttatása a providerekhez |
| `0004-provider-seed-registration.patch` | `sync.py` | a providerek felderítése a seed szinkronizálás elé kerül, hogy saját preferenciát/attribútumot regisztrálhassanak |
| `0005-anime-catalog-ids.patch` | `common/external_ids.py` (új), `stremio/enums.py`, `stremio/schemas.py`, `stremio/utils.py`, `stremio/service.py` | anime katalógusok (`anime` típus + `kitsu:`/`mal:`/`anilist:`/`anidb:`/`simkl:` azonosítók) támogatása |

Visszavonás:

A patch-ek sorozatot alkotnak, sorrendben alkalmazandók (a visszavonás
fordított sorrendben történik):

```bash
cd <repo gyökér>
git apply --reverse server/app/modules/indexer_definitions/integrations/nyaa/upstream_patches/0005-anime-catalog-ids.patch
git apply --reverse server/app/modules/indexer_definitions/integrations/nyaa/upstream_patches/0004-provider-seed-registration.patch
git apply --reverse server/app/modules/indexer_definitions/integrations/nyaa/upstream_patches/0003-series-context.patch
git apply --reverse server/app/modules/indexer_definitions/integrations/nyaa/upstream_patches/0002-absolute-episode-matching.patch
git apply --reverse server/app/modules/indexer_definitions/integrations/nyaa/upstream_patches/0001-stremio-publisher-badge.patch
```

Mind a négy patch additív és opcionális: illesztő nélkül a horog pontosan a
korábbi viselkedést adja, a sorozat-kontextust pedig csak az olvassa, aki kéri,
a `sync.py` sorrendcseréje pedig önmagában semmit nem változtat. A többi
indexer és a meglévő tesztek érintetlenek maradnak.

## Anime katalógusok (Kitsu / MAL / AniList / AniDB)

A Stremio és a Nuvio anime katalógusai - például az **Anime Kitsu** - nem
IMDb azonosítót használnak:

```
types:      ["anime", "movie", "series"]
idPrefixes: ["kitsu", "mal", "anilist", "anidb", "simkl"]
```

A StremHU addon eredetileg csak a `movie` / `series` típust és a `tt` előtagot
hirdette meg, ezért a kliens **meg sem kérdezte** anime tartalomnál - így az
addon nem jelent meg a listában.

A `0005-anime-catalog-ids.patch` ezt oldja meg:

1. A manifest meghirdeti az `anime` típust és az anime azonosító-előtagokat
   (csak akkor, ha van hozzájuk regisztrált feloldó).
2. A `parse_stream_id()` felismeri a `kitsu:50048:8` alakot.
3. A `get_streams()` a feloldó regiszteren keresztül IMDb azonosítóra és
   évad/epizód párra fordítja, majd a szokásos keresési lánc fut le.

A feloldást a provider `anime_ids.py` modulja végzi a
[Fribb/anime-lists](https://github.com/Fribb/anime-lists) adathalmaz alapján,
ami a kitsu / mal / anilist / anidb / simkl azonosítók mellett tartalmazza az IMDb
azonosítót, az évadot és az epizód-eltolást. Az adathalmaz a data könyvtárba
kerül (`nyaa-anime-ids.json`, ~6 MB), és hetente frissül.

Fontos részlet: az évadot és az eltolást **mindig ugyanabból a forrásból**
kell venni. A Frieren 2. évada például `season: {tvdb: 2, tmdb: 1}` és
`episode_offset: {tmdb: 28}` - a TVDB szerinti 2. évad eltolás nélkül, a TMDB
szerinti 1. évad 28-as eltolással. A kettőt keverve nem létező epizódot
kapnánk.

Mivel a feloldás IMDb azonosítót ad vissza, a **többi indexer is megkapja a
kérést** - egy anime magyar szinkronos nCore kiadása is megjelenik a Kitsu
katalógusból indítva.

Ha egy animéhez nincs IMDb leképezés (az adathalmaz ~8 000 bejegyzésnél
tartalmaz IMDb azonosítót), a kérés üres találattal tér vissza.

## Kliensek

A provider a meglévő Stremio addon végponton keresztül szolgál ki, amit
mindhárom támogatott kliens ugyanúgy használ:

| Kliens | Végpont |
| --- | --- |
| Stremio | `stremio://<host>/api/<apiKey>/stremio/manifest.json` |
| Nuvio | `https://<host>/api/<apiKey>/stremio/manifest.json` |
| Kodi | a StremHU Kodi addon (`/api/<apiKey>/kodi/...`) |

A manifest által meghirdetett típusok és azonosító-előtagok:

```
types:      ["movie", "series", "anime"]
idPrefixes: ["tt", "stremhu-source:", "kitsu", "mal", "anilist", "anidb", "simkl"]
```

A Nuvio nem külön kódútvonal: ugyanazokat a `StremioStream` objektumokat kapja,
így a kiadói badge, a folytatólagos sorszámozás feloldása és az epizódra
célzott keresés ott is változtatás nélkül működik.

## Tesztek

```bash
cd server
pytest tests/nyaa          # csak a provider tesztjei
pytest                     # a teljes szvit (regresszió-ellenőrzés)
```

Debian 13 (trixie) hoszton, ahol nincs rendszerszintű `pip`/`venv`, a
tesztek konténerben futtathatók:

```bash
docker run --rm -v "$PWD:/app" -w /app stremhu-test:trixie python -m pytest -q
```
