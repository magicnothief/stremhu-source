# Plan: preload for nCore, limited to the torrent already in use

Status: **planned, not implemented** (written 2026-12-03). Builds on commit
`fdc517a` ("Nyaa források előtöltése…"), which added `app/modules/stream/preload.py`.

## Goal

When the source being watched is an nCore torrent, give it the same instant start
as the Nyaa sources — but **never add a new nCore torrent** to the relay. Only
pieces of a torrent that is already in the relay (shown with ⭐ in the list) may
be preloaded.

Why the restriction: nCore is private. Adding a torrent creates a tracker
registration, ratio accounting and a Hit'n'Run obligation (system setting
`hit_and_run: true`). Warming ~6 MB of a torrent that is already active creates
none of those.

## Background (how the Nyaa preload works today)

- `schedule_preload(torrent_streams)` is called from
  `stremio/service.py:get_streams` with the final sorted list. It takes the first
  `PRELOAD_COUNT` (2) streams whose indexer is in `PRELOAD_INDEXER_IDS = {"nyaa"}`.
- `_ensure_torrent` returns the existing relay torrent or **creates** one
  (`torrents_service.create_from_torrent_file`).
- `RelayService.warm_file` → `Torrent.warm_file` marks the first 4 MB / last 2 MB
  pieces of the file; `get_deadlines` keeps them as deadline pieces
  (`WARM_PIECE_DEADLINE_MS = 5000`, behind real stream pieces).
- `run_preload_cleanup` (every 5 min) deletes never-played Nyaa torrents after
  20 min. It filters on `PRELOAD_INDEXER_IDS`, so nCore rows are never touched.
- ⭐ = `TorrentStream.is_persisted_torrent` = info hash is in the relay
  (`torrent_streams/service.py:_sort_torrent_streams`); starred streams sort first.

## Phase 1 — warm starred nCore streams from the stream list (small)

When Nuvio fetches the list for the next episode, a season pack already being
watched shows up starred on top. Warm that file; never create.

1. In `preload.py`, split the indexer sets:
   - `PRELOAD_CREATE_INDEXER_IDS = frozenset({"nyaa"})` — may add new torrents.
   - Any other indexer: warm-only, and only if `stream.is_persisted_torrent`.
2. `schedule_preload`: keep the Nyaa top-N selection unchanged; additionally take
   up to `PRELOAD_EXISTING_COUNT` (default 1) starred streams from other indexers,
   in list order.
3. `_ensure_torrent(..., allow_create: bool)`: when `allow_create` is false, return
   the existing info hash or `None` — never call `create_from_torrent_file`.
4. `run_preload_cleanup`: switch the filter to `PRELOAD_CREATE_INDEXER_IDS` (it
   must keep ignoring nCore — preload never creates nCore rows, and nCore rows are
   governed by the H&R / keep-seed cleanup in `indexers/service.py`).
5. Tests (extend `tests/test_relay_preload.py`):
   - starred nCore stream is scheduled with `allow_create=False`;
   - unstarred nCore stream is never scheduled;
   - `_ensure_torrent(allow_create=False)` with no existing row returns `None` and
     creates nothing (monkeypatch `create_torrents_service`).

## Phase 2 — warm the next episode inside the pack during playback

Phase 1 depends on Nuvio fetching the next list early. Phase 2 makes it independent:
when a stream starts on file X of a multi-file torrent, warm the **next episode's
file in the same torrent**. Works for nCore season packs and Nyaa batches alike.

1. Hook point: `stream/router.py`, right after `prepare_for_stream` — the
   `stream_token` there carries `imdb_id` and `series_info`.
2. If `series_info` is set and the torrent has more than one video file:
   build `SeriesInfo(season, episode + 1)` and resolve the file with
   `StreamFileResolver(torrent_info, series=next_series, imdb_id=imdb_id).resolve()`
   (`torrent_streams/utils/stream_file_resolver.py`; the Nyaa episode matcher is
   registered through its hook, so absolute numbering keeps working).
3. If it resolves to a file different from the current one, call
   `get_relay_service().warm_file(info_hash, next_index, ...)` in the background.
   Only once per (playback_id, next file): the router is hit for every range
   request, so dedupe with a small in-memory set (or reuse `_running`).
4. Never applies to torrents not in the relay — by construction, the torrent is
   the one being streamed.
5. Season boundary (last episode of a season): skip; don't guess S+1 E1.

## Edge cases to handle

- Download-full accounts (`download_full_torrent = 1`): the pack downloads anyway;
  warming still helps because deadlines put those pieces first. Allowed for
  existing torrents (the Nyaa create path keeps its skip).
- Single-episode nCore torrents: phase 2 is a no-op; phase 1 only helps when
  re-opening the same episode.
- Ratio: ~6 MB extra download per warmed file on an already-active torrent —
  negligible, and no new H&R entry.
- The test reads in the E2E harness go through the real stream endpoint and are
  saved as playback history — use a DB copy, never the live server.

## Verification (same method as the Nyaa preload)

- Gates: `stremhu-test:upgrade` image, `ruff format . && ruff check . &&
  basedpyright app tests && pytest -q` with `timeout -s KILL` inside the container.
- E2E: throwaway container from the live image with `server/app` mounted read-only
  over `/app/app` and a **sqlite-backup copy** of `/app/data/system` (delete the
  copy afterwards: it holds the API key and the TLS private key). Keep each run
  under 5 minutes (the DDNS sync job fires after 5 min).
- Measure head-2MB + tail-2MB times for a starred nCore pack's next episode with
  `STREMHU_PRELOAD_COUNT` / the new setting on vs. off. Baseline without preload
  was 8.8–13.1 s on Nyaa batches; preloaded 0.1–0.2 s.
- Needs an nCore pack in the relay first (play any episode of a season pack once).

## Rules that still apply

Core changes here are covered by the 2026-12-03 approval for the preload feature.
Stop at a verified, uncommitted tree; the user says "commit and deploy".
