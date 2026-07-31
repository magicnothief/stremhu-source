from app.common.schemas.internal import SeriesInfo
from app.modules.torrent_streams.utils.stream_file_resolver import StreamFileResolver
from tests.helpers import create_torrent_file_info, create_torrent_info

BOX_SET_NAMES = [
    "Bleach.Set.1.2016.1080p.BluRay.x264.HUN.ENG-GROUP",
    "Bleach - BluRay Box Set 10 [Episodes 252-279] [1080p]",
    "Some.Show.Box.Set.2.DVDRip.XviD-GROUP",
]

KEPT_NAMES = [
    # Évadcsomag: ebből ki tudjuk választani a kért epizódot
    "Some.Show.S01.1080p.WEB-DL.x264-GROUP",
    # Egyedi epizód
    "Some.Show.S01E05.1080p.WEB-DL.x264-GROUP",
    # Magyar kiadások
    "Sorozat.Cime.S01.1080p.10bit.WEB-DL.HUN-GROUP",
    "Katicabogar.es.Fekete.Macska.1.evad.720p.WEB-DL.HUN",
    # A jelölő csak szó belsejében szerepel, vagy nincs utána szám
    "Sunset.on.My.Street.S01E05.1080p.WEB-DL",
    "Volleyball.Girls.S01E05.1080p.WEB-DL",
    "Discovery.of.Witches.S01E05.1080p.WEB-DL",
    "Massive.Volume.S01E05.720p.HDTV",
    "Toy.Story.Collection.2019.1080p.BluRay",
    # Epizódonkénti fájlokat tartalmazó, tisztán feloldható kiadások: a
    # "Vol"/"Disc"/"Complete Collection" önmagában nem dobozos kiadvány
    "Stranger.Things.S01.Vol.1.1080p.NF.WEB-DL.DDP5.1.H.264",
    "Love.Death.and.Robots.Vol.3.1080p.NF.WEB-DL.DDP5.1.x264.HUN",
    "Buffy.the.Vampire.Slayer.S01.Disc.2.DVDRip.XviD-GROUP",
    "Friends.Complete.Collection.S01.1080p.BluRay.x264-GROUP",
    "[Coalgirls]_Steins;Gate_Vol.1-9_(1920x1080_Blu-ray_FLAC)",
    # "Set" fizikai kiadvány jelölése nélkül nem dobozos kiadvány
    "Some.Show.S01.Set.2.1080p.WEB-DL",
]


def create_series_torrent(name: str):
    files = [
        create_torrent_file_info(
            path=f"{name}/Some.Show.S01E05.1080p.mkv", size=1000, index=0
        ),
        create_torrent_file_info(
            path=f"{name}/Some.Show.S01E06.1080p.mkv", size=1000, index=1
        ),
    ]
    return create_torrent_info(name=name, files=files)


def test_box_sets_are_not_offered_for_an_episode():
    """
    A dobozos Blu-ray kiadványokat nem kínáljuk fel epizód-kérésre.

    A lemezenkénti felosztás nem az epizódokat követi, és a tartalom sokszor
    lemezkép, amiből egy rész nem választható ki.
    """
    for name in BOX_SET_NAMES:
        torrent_info = create_series_torrent(name)
        resolved = StreamFileResolver(
            torrent_info, SeriesInfo(season=1, episode=5)
        ).resolve()

        assert resolved is None, name


def test_season_packs_and_episodes_are_still_offered():
    for name in KEPT_NAMES:
        torrent_info = create_series_torrent(name)
        resolved = StreamFileResolver(
            torrent_info, SeriesInfo(season=1, episode=5)
        ).resolve()

        assert resolved is not None, name


def test_anime_season_batch_is_still_offered():
    """A "(01-10) [Batch]" évadcsomag nem dobozos kiadvány."""
    name = "[SubsPlease] Sousou no Frieren S2 (01-10) (1080p) [Batch]"
    files = [
        create_torrent_file_info(
            path=f"{name}/[SubsPlease] Sousou no Frieren S2 - 05 (1080p) [A].mkv",
            size=1000,
            index=0,
        )
    ]

    resolved = StreamFileResolver(
        create_torrent_info(name=name, files=files),
        SeriesInfo(season=2, episode=5),
    ).resolve()

    assert resolved is not None


def test_box_set_is_still_usable_as_a_movie():
    """Film kérésnél nincs epizód, amit el lehetne véteni."""
    torrent_info = create_series_torrent(BOX_SET_NAMES[0])
    resolved = StreamFileResolver(torrent_info, None).resolve()

    assert resolved is not None
