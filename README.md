# ytmpv

A small headless web app for browsing your personalized YouTube home, subscription, Watch Later, and Favorites feeds, downloading videos with `yt-dlp` on a server, and streaming finished files to a local `mpv` player over HTTP.

It is designed for a home server with a large media disk: ytmpv runs there with no display, audio device, browser, or MPV installation, stores downloads under `/media/Youtube`, and exposes finished files through a Range-capable `/files/...` endpoint. On the desktop, the UI stays in the browser and a small registered `ytmpv://` protocol handler launches local `mpv` with the server stream URL. No `/media` or NFS mount is required on the client.

Everything is Python stdlib-only on the server; there is no account system, database, cloud service, or Python package dependency.

## Features

- Personalized YouTube **Home**, **Subscriptions**, **Watch Later**, and **Favorites** feeds, plus channel uploads, channel playlists, playlist pages, search, and comments.
- Cookie-file authentication only: a Netscape `cookies.txt` exported from a signed-in browser session.
- Thumbnail cards with title, channel, duration, live indicators, sorting, grouping, filtering, and pagination.
- Comments pages with nested, collapsible reply threads fetched through `yt-dlp`.
- Download quality from best available down to 360p, or extract MP3 audio. Playlists download into their own folders.
- Live download progress with speed, ETA, cancellation, and a downloads drawer.
- Download management page at `/downloads` lists finished files on disk (including playlist folders) with **Open**, **Play in mpv**, and **Delete** actions.
- Finished downloads get stable stream paths based on their filename, not an ephemeral job ID, so links remain valid across server restarts.
- File streaming at `/files/<url-encoded relative path>` with `GET` and `HEAD`, `Accept-Ranges: bytes`, `206 Partial Content`, `416 Range Not Satisfiable`, chunked transfer, and MIME types suitable for `mpv`.
- Path confinement: only regular files inside the configured download directory are served; traversal and symlink escapes are rejected.
- Main UI **Watch** opens YouTube's embedded player in the browser. Finished downloads have **Play in mpv** (launches local `mpv` through the `ytmpv://` handler) and **Copy URL** controls.
- No Node.js, no build step, and no Python third-party packages.

## Requirements

Server:

- Python 3.10 or newer
- [`yt-dlp`](https://github.com/yt-dlp/yt-dlp)
- `ffmpeg` for merging high-quality video/audio streams and MP3 extraction
- A writable downloads directory, e.g. `/media/Youtube`
- A Netscape-format cookie file exported from a signed-in YouTube session

The server does **not** need a display, audio device, browser, `xdg-open`, or `mpv`.

Desktop client for **Play in mpv**:

- `mpv`
- The `ytmpv-player` protocol handler registered for `x-scheme-handler/ytmpv` (managed in `~/nixconf`)

## Cookies

Authentication is cookie-file only. Export cookies on a machine where you are signed in to YouTube (for example your Zen profile):

```sh
yt-dlp \
  --cookies-from-browser 'firefox:/home/ozhang/.config/zen/vd6sfp5t.Default Profile' \
  --cookies /tmp/opencode/cookies.txt \
  --simulate --flat-playlist \
  'https://www.youtube.com/feed/subscriptions'
install -m 0600 /tmp/opencode/cookies.txt /tmp/opencode/cookies.private.txt
rm -f /tmp/opencode/cookies.txt
```

Copy the resulting file to the server without adding it to Git or the Nix store, for example:

```sh
install -m 0600 /tmp/opencode/cookies.private.txt ~/.config/ytmpv/cookies.txt
```

On the NixOS server the systemd service runs as `ozhang` and reads `/home/ozhang/.config/ytmpv/cookies.txt`. Keep the file mode `0600`, and never commit it to `~/nixconf` or `~/Projects/ytmpv`.

The app resolves the cookie file in this order:

1. `--cookies FILE`
2. `YTMPV_COOKIES`
3. `~/.config/ytmpv/cookies.txt`
4. `~/.local/share/ytmpv/cookies.txt`

Refresh the file when feeds become empty or downloads start failing because the YouTube session expired.

## Run

From the repository:

```sh
python3 -m ytmpv \
  --host 127.0.0.1 \
  --port 8765 \
  --download-dir /media/Youtube
```

The bundled launcher works the same way:

```sh
./bin/ytmpv
```

The server binds to `127.0.0.1:8765` by default. It can be published privately through Tailscale Serve over HTTPS (for example at `https://<server>.<tailnet>.ts.net:8443`); the LAN/tailnet firewall does not expose the raw port.

## Options

```text
--host HOST                     Bind address (default: 127.0.0.1)
--port PORT                     HTTP port (default: 8765)
--download-dir DIR              Download directory (default: ~/Downloads/ytmpv)
--cookies FILE                  Netscape cookies.txt file
--yt-dlp PATH                   yt-dlp executable
--feed-limit N                  Maximum videos per feed (default: 50, max: 100)
--version                       Print the version
```

Environment equivalents: `YTMPV_HOST`, `YTMPV_PORT`, `YTMPV_DOWNLOAD_DIR`, `YTMPV_YTDLP`, `YTMPV_FEED_LIMIT`, `YTMPV_COOKIES`.

## Streaming and playback

Finished single-video downloads are exposed at:

```text
/files/<url-encoded relative path under the download directory>
```

Examples:

```text
/files/My%20Video%20%5Babc123%5D.mkv
/files/A%20Playlist/001%20-%20Track%20%5Babc123%5D.mp3
```

`GET` without a range returns `200 OK`. `HEAD` returns headers only. A valid single `Range` request returns `206 Partial Content`, `Content-Range`, and the requested bytes; unsatisfiable or malformed ranges return `416` with `Content-Range: bytes */<size>`. The endpoint validates the decoded path, resolves symlinks, and rejects anything outside the download directory.

### Protocol handler

Clicking **Play in mpv** in the downloads drawer opens a custom URL like:

```text
ytmpv://play?path=%2Ffiles%2FMy%20Video%20%5Babc123%5D.mkv&title=My%20Video
```

The desktop handler is intentionally strict:

- Only the `ytmpv` scheme and `play` host/action are accepted.
- The `path` must be a relative path beginning with `/files/`, with no `..`, `.`, control characters, backslashes, or query/fragment injection.
- The path segments are normalized and percent-encoded before building the stream URL.
- The origin is fixed to the server base URL configured in the handler (in the NixOS deployment, rendered at runtime to `/run/secrets/rendered/ytmpv-base-url`); the handler never accepts arbitrary hosts, `file://` URLs, or local filesystem paths.
- The handler launches `mpv` detached with the validated HTTPS stream URL and title.

**Copy URL** copies the absolute stream URL using `window.location.origin`, so it works whether the UI was opened through Tailscale HTTPS or another trusted origin.

## How it works

- Feeds come from YouTube's feed/playlist/channel endpoints through `yt-dlp` using the configured cookie file.
- yt-dlp receives `--cookies <file>` for feeds, subscriptions, comments, and downloads.
- Downloads run in background workers, two at a time, with progress parsed from yt-dlp's JSON progress output.
- Single-video jobs record the finished file path and derive `stream_path` from its path relative to the download directory. Playlist downloads land in per-playlist folders; their individual files are still reachable directly through `/files/...`.
- Feed results are cached for five minutes per feed/page; the refresh button forces a new request.
- Pagination uses `offset` and `--playlist-start`, so **Load more** fetches the next page instead of re-fetching from the beginning.
- The browser player uses YouTube's embedded player; **Watch** opens it. **Download** queues the video on the server.
- There is no `/api/stream`, `/api/downloads/open`, or server-side MPV mode. The server never needs to open files or spawn a player.

## NixOS deployment in `~/nixconf`

- `modules/features/media/ytmpv-server.nix` builds ytmpv from the local `~/Projects/ytmpv` path input and runs it on Asa as `ozhang` on `127.0.0.1:8765`, with `--download-dir /media/Youtube`, `RequiresMountsFor=/media/Youtube`, and a Tailscale Serve publisher on HTTPS port `8443`. Port `443` remains Vaultwarden.
- `modules/features/desktop/ytmpv-client.nix` installs the `ytmpv-player` handler script and Hjem desktop entry on the desktop client and registers `x-scheme-handler/ytmpv` via `xdg.mime`.
- The Asa service expects `/home/ozhang/.config/ytmpv/cookies.txt`; the directory is created by tmpfiles but the cookie file must be copied there manually with mode `0600`.

## Notes and limitations

- ytmpv has no authentication. Keep it bound to loopback and publish it only through Tailscale Serve; do not expose it to untrusted networks.
- Personalized feeds depend on a valid cookie file. If a feed is empty, re-export the cookies from a signed-in session and refresh.
- Feed metadata from yt-dlp's flat extraction does not include view counts or exact publish dates, so those sorts are not offered.
- Watch Later entries do not expose per-video added timestamps, so last-added ordering relies on YouTube's playlist order.
- Comments load on demand and can take several seconds for popular videos; reply threads are collapsed until expanded and capped at 1000 comments.
- The embedded browser player depends on the video allowing embedding.
- Playlist job entries do not have a single file to stream; open the playlist folder files directly or download individual videos for one-click playback.
- YouTube changes frequently; keep `yt-dlp` up to date if feeds or downloads break.
- Downloading may be subject to YouTube's terms of service and the rights of content owners. Use it for content you are permitted to download.

## Tests

```sh
python3 -m unittest discover -s tests -v
```
