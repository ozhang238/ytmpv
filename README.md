# ytmpv

A small local web app for browsing your personalized YouTube home, subscription, Watch Later, and Favorites feeds, then streaming or downloading videos with `yt-dlp` and watching them in `mpv`.

The interface is a thumbnail grid with titles, channels, durations, feed sorting, channel grouping, filtering, comment pages, download progress, and one-click MPV playback. Everything runs locally; there is no account setup, cloud service, or Python package dependency.

## Features

- Personalized YouTube **Home**, **Subscriptions**, **Watch Later**, and **Favorites** feeds, using your existing browser login.
- Automatic cookie discovery for Firefox, Zen, LibreWolf, Waterfox, Chromium, Chrome, Brave, Edge, and Vivaldi profiles.
- Thumbnail cards with title, channel, duration, and live indicators.
- Sort by feed order, last added, title, channel, or duration.
- Group by channel and filter by title or channel name.
- Pick a subscription from the channel picker to load that channel's recent uploads instead of only filtering the current feed.
- Load more results beyond the first page for feeds, channel uploads, and searches.
- Watch any feed video in MPV or the embedded browser player, download it, or open its comments page with nested, collapsible reply threads fetched locally through `yt-dlp`.
- Choose download quality from best available down to 360p, or extract MP3 audio.
- Live download progress with speed, ETA, cancellation, and recent-download playback.
- Play directly in MPV at the selected resolution, streamed through yt-dlp without waiting for the full download.
- Optional automatic MPV playback after a download completes.
- No Node.js, no build step, and no Python third-party packages.

## Requirements

- Python 3.10 or newer
- [`yt-dlp`](https://github.com/yt-dlp/yt-dlp)
- [`mpv`](https://mpv.io/)
- `ffmpeg` for merging high-quality video/audio streams and MP3 extraction
- A Chromium- or Firefox-family browser signed in to YouTube for personalized feeds

## Run

```sh
cd ~/Projects/ytmpv
python3 -m ytmpv
```

Or use the launcher:

```sh
./bin/ytmpv
```

Open `http://127.0.0.1:8765/`. The browser opens automatically when a graphical session is available.

The app auto-detects the most recently used browser profile that contains YouTube cookies. In this environment it selects:

```text
Zen · vd6sfp5t.Default Profile
```

## Cookie options

Use an explicit profile:

```sh
python3 -m ytmpv --cookies-from-browser 'firefox:/path/to/profile'
```

`--cookies-from-browser` accepts the same browser/profile syntax as yt-dlp. For example:

```sh
python3 -m ytmpv --cookies-from-browser firefox
python3 -m ytmpv --cookies-from-browser 'chromium:/home/me/.config/chromium/Default'
```

Use a Netscape-format cookie file:

```sh
python3 -m ytmpv --cookies ~/cookies.txt
```

The app also looks for `~/.config/ytmpv/cookies.txt`, `~/.local/share/ytmpv/cookies.txt`, and these environment variables:

```sh
YTMPV_COOKIES_FROM_BROWSER='firefox:/path/to/profile' python3 -m ytmpv
YTMPV_COOKIES=~/cookies.txt python3 -m ytmpv
```

If the feed is empty, make sure the selected browser profile is signed in to YouTube and refresh the page.

## Options

```text
--host HOST                     Bind address (default: 127.0.0.1)
--port PORT                     HTTP port (default: 8765)
--download-dir DIR              Download directory (default: ~/Downloads/ytmpv)
--cookies FILE                  Netscape cookies.txt file
--cookies-from-browser SPEC     yt-dlp browser cookie source
--yt-dlp PATH                   yt-dlp executable
--mpv PATH                      mpv executable
--feed-limit N                  Maximum videos per feed (default: 50, max: 100)
--no-open                       Do not open a browser automatically
--version                       Print the version
```

Environment equivalents: `YTMPV_HOST`, `YTMPV_PORT`, `YTMPV_DOWNLOAD_DIR`, `YTMPV_YTDLP`, `YTMPV_MPV`, `YTMPV_FEED_LIMIT`.

## How it works

- The home feed comes from YouTube's recommended feed endpoint through `yt-dlp`.
- The subscriptions feed comes from YouTube's subscription feed endpoint through `yt-dlp`.
- The Watch Later feed comes from your `list=WL` playlist through `yt-dlp`, so it needs a signed-in session. Playlist order is last added first.
- The Favorites feed comes from your Liked videos playlist (`list=LL`) through `yt-dlp`, so it also needs a signed-in session.
- Channel uploads come from `youtube.com/channel/<id>/videos` through `yt-dlp`, using the same flat extraction as feeds.
- Comments pages fetch up to 300 comments (top comments plus nested replies) through `yt-dlp`, with **Load more comments** expanding the request to 600 and then 1000 comments.
- yt-dlp reads cookies from your browser for personalization and video access.
- Playback runs yt-dlp as a detached process, pipes its merged output into a detached MPV process, and reports launch failures immediately.
- Downloads run in background workers, two at a time, with progress parsed from yt-dlp's JSON progress output. MPV starts on the finished file when requested.
- Feed results are cached for five minutes per feed/page; the refresh button forces a new request.
- Pagination uses `offset` and `--playlist-start`, so each Load more click fetches the next page instead of re-fetching from the beginning.

## Notes and limitations

- The grid loads one page at a time with a Load more button rather than infinite scroll.
- The channel picker lists channels present in the currently loaded feed. Subscriptions without a video in that feed won't appear until you load more or they upload.
- Watch Later entries do not expose per-video added timestamps, so last-added ordering relies on the playlist order from YouTube.
- Comments are loaded on demand and can take several seconds for popular videos. Reply threads are collapsed until expanded, and the page is capped at 1000 comments.
- The browser player uses YouTube's embedded player, so playback depends on the video allowing embedding.
- Feed metadata from yt-dlp's flat extraction does not include view counts or exact publish dates, so those sorts are not offered.
- Personalized feeds depend on yt-dlp being able to read a signed-in browser session. Some Chromium setups require an explicit keyring suffix.
- YouTube changes frequently; keep `yt-dlp` up to date if feeds or downloads break.
- The server has no authentication. It binds to loopback by default. Do not expose it to untrusted networks.
- Downloading may be subject to YouTube's terms of service and the rights of content owners. Use it for content you are permitted to download.

## Similar projects

Before building this, these related projects were reviewed:

- [yt-tui](https://github.com/EugeneShtoka/yt-tui) — a feature-rich terminal YouTube client with recommendations, subscriptions, downloads, and playback.
- [gtktube](https://github.com/keredson/gtktube) — a GTK4 YouTube player with a personalized home feed, subscriptions, and local history.
- [my-yt](https://github.com/christian-fei/my-yt) — a local web YouTube frontend focused on subscriptions and offline playback.
- [BorgorTube](https://github.com/BorgorNinja/BorgorTube) — a self-hosted web client with in-browser HLS streaming, MPV pop-out, and downloads.
- [yt-downloader-webui](https://github.com/mason-larobina/yt-downloader-webui) — a single-binary yt-dlp web UI with browser cookies and download queues.
- [MeTube](https://github.com/alexta69/metube) — a widely used self-hosted yt-dlp download manager.

`ytmpv` is intentionally smaller: no framework, no database, no Docker, no account system. It concentrates on the personalized Home/Subscriptions grid and two local MPV workflows: stream now or download then play.

## Tests

```sh
python3 -m unittest discover -s tests -v
```
