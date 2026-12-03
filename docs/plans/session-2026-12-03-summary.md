# Session summary — 2026-12-03 (playback speed, preload, notifications)

Hand-off for the next session. Plan for the open feature:
[`ncore-same-torrent-preload.md`](ncore-same-torrent-preload.md).

## 1. Starting questions and answers

**"The upgrade loop hasn't run or notified since the first test."**
It was fine. Cron `17 4 * * *` ran every night (`~/.local/share/stremhu-upgrade/upgrade.log`).
Upstream (`s4pp1/stremhu-source`) tagged nothing after **v0.25.5**. The script only
notifies when there is something to review. Upstream main had 2 unreleased commits:
`99e76e6` #292 (encryption/uTP toggles, defaults unchanged) and `f3ffff3`, a dependency
bump. `PENDING_REVIEW` still points at the already-merged Oct 24 branch; it's harmless,
and the weekly summary now checks git instead of this file.

**"Sources are slow to load."** The user meant **playback start**, not the source
list. The list takes 3–6 s and is fine.

## 2. Root cause of slow or failing playback

- The player reads the **start of the file**, then the **end** (MKV index). Each read
  waits for **one whole piece**, and lone seeders upload it slowly: **4–15 s per
  piece**, even on a 122-seeder release. The two reads happen one after the other, so
  10–20 s pass before the first frame. The server waits forever; players give up
  after about 8–10 s, which is why some sources "never load".
- It is not bandwidth: once data flows, reads run at 9–108 MB/s.
- It is not a local timer: a 100 ms timeline showed peers connected and blocks
  requested within about 1 s, then slow delivery of that one piece.
- **DHT was off** in the relay (`enable_dht: False`). All 255 cached Nyaa torrents are
  public. In an A/B test on 8 E20 torrents, DHT saved about 1 s typically, and in one
  case cut 18.7 s to 4.2 s. All 114 nCore torrents carry the private flag, so
  libtorrent never uses DHT for them.
- **No inbound peer connections.** The libtorrent port (6881 in relay settings) isn't
  published from the container. The host is behind a home router (no global IPv6).
  Tailscale doesn't help BitTorrent peers. A low-seeder batch with
  3 listed peers connected to none.
- The user's idea of picking fast seeders and dropping slow ones was **tested and
  rejected**. Median time to playable was 7.1 s with 20 connections, 10 s with 50, and
  10.6 s with 80 plus `peer_turnover`. Most torrents list only 8–17 peers, so there is
  little to choose from.

## 3. What was built and deployed

Commits on `nyaa-provider` (**not pushed**):
- `31b82ea` **DHT on** (`relay/service.py`), with 4 bootstrap routers.
- `fdc517a` **Nyaa preload**. New `app/modules/stream/preload.py`, small hooks in
  `relay/entities.py` (`warm_pieces`, `warm_file`, `WARM_PIECE_DEADLINE_MS = 5000`),
  `relay/service.py` (`warm_file`, `has_active_streams`), `stremio/service.py`
  (`schedule_preload(torrent_streams)` after `find_by_imdb`) and `scheduler.py`
  (`run_preload_cleanup` every 5 min), plus `tests/test_relay_preload.py`.
  - On every stream-list request, the first 4 MB and last 2 MB of the episode file are
    preloaded for the **top 2 Nyaa sources** in final list order. Starred (⭐ = already
    in the relay) sources sort first, so they're preloaded first.
  - Nyaa only. Skipped if the account has full download on. Never-played preloads are
    deleted after 20 min (DB-based, survives restarts); torrents with playback history
    are never touched.
  - Env settings: `STREMHU_PRELOAD_COUNT` (2; 0 turns it off),
    `STREMHU_PRELOAD_TTL_MINUTES` (20).
- These are **core changes**. The user approved them as an exception to the
  `nyaa/`-only rule (see memory). Expect merge conflicts in those files during upstream
  upgrades.

Measured on the same torrents: start plus end of file took **0.1–0.2 s** preloaded vs.
**8.8 s / 13.1 s** without. Live check on E21 after deploy: 0.0–0.1 s.

Deploy: image `stremhu-source:2026-12-03-preload-dht`, set in
`docker-compose.override.yaml`. Rollback: point `image:` back to
`stremhu-source:2026-10-24-v0.25.5` and run `docker compose up -d`.

Side effects: my live test reads saved E21 playback history on the two EMBER torrents.
Preloaded torrents show ⭐ for up to 20 min.

## 4. Notifications (outside the repo)

`~/.local/share/stremhu-notify/stremhu-watch.py`, run by cron; README in the same folder.
- `health` every 5 min: alert after 2 consecutive failures, another push on recovery.
- `episodes` at :07 and :37: the episode after the last one watched, if it aired within
  14 days (Cinemeta date, 2 days of slack) and has Nyaa sources. Once per episode.
- `weekly` on Mondays at 09:00: loop days out of 7, upstream release, pending branch
  (from git), outages, new episodes.
- `~/.local/share/stremhu-upgrade/notify.py` now honours `NTFY_PRIORITY` and
  `NTFY_TAGS`; backup in `notify.py.bak-20261203`. Crontab backup:
  `crontab.bak-20261203`.
- The user chose these three and **declined the "continue watching" nudge**. All three
  work: the user received the pushes.
- Testing: `STREMHU_WATCH_DRY_RUN=1 STREMHU_WATCH_STATE_DIR=<scratch>`. Never dry-run
  against the real state, or episodes get marked as already notified.

## 5. Open items

1. **nCore same-torrent preload**: planned, not built. See the plan file.
2. **Port forwarding**, deferred by the user. Port 25565 is free on the host and can be
   used. Check for CGNAT first (router WAN IP vs. public IP; `100.64–127.x` means
   CGNAT). Then set the relay port to 25565 in the UI, publish
   `25565:25565/tcp+udp` in the override, and forward TCP+UDP to this server's LAN address on the
   router. Use the same number inside and out. Helps low-seeder sources most.
3. Upstream #292 arrives with the next upstream release. It's a settings UI only, but
   it touches `relay/service.py`, which now has local changes.
4. The untracked `docs/plans/` folder (this file and the plan) isn't committed yet. The
   user said "fine for now".

## 6. Reusable test harnesses (rebuild from these notes; scratchpad is gone)

- **Live timing:** inside the container, httpx to
  `https://127.0.0.1:7070/api/{key}/stremio/stream/series/{imdb}:{s}:{e}.json`. Read the
  API key from sqlite (`users.api_key`, read-only URI) and never print it. Then range
  GETs on `stream.url` (host rewritten to 127.0.0.1:7070): 2 MB at offset 0, 2 MB at the
  end, 30 MB of buffer. Writes playback history.
- **libtorrent A/B:** throwaway container from the live image (`--entrypoint /bin/sh`),
  fresh `lt.session()` per config, all pieces at priority 0, first and last piece of the
  target file at priority 7 with deadline 0; time `have_piece`. `peer_turnover*`
  settings are ints in percent. Use `ti.map_file`, not `fs.map_file`.
- **Server E2E without touching live:** run the live image with
  `-v server/app:/app/app:ro` and a **sqlite `.backup()` copy** of `/app/data/system` as
  `/app/data`. Keep each run under 5 min (the DDNS job fires at 5 min). Delete the copy
  afterwards: it holds the API key and the TLS private key.
- Gates: `stremhu-test:upgrade` with `server/` at `/w`, running
  `ruff format . && ruff check . && basedpyright app tests && pytest -q` (552 passed at
  the end of this session).
