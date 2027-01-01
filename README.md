# ytmpv

A small headless web app for browsing your personalized YouTube home, subscription, Watch Later, and Favorites feeds, downloading videos with `yt-dlp` on a server, and streaming finished files to a local player (`mpv` or VLC) over HTTP.

It is designed for a household server with a large media disk: ytmpv runs there with no display, audio device, browser, or local player installation, stores downloads per user, and exposes finished files through a Range-capable `/files/...` endpoint. On the desktop, the UI stays in the browser and a small registered `ytmpv://` protocol handler launches local `mpv` or VLC with a signed server stream URL. No `/media` or NFS mount is required on the client.

## Features

- Local household accounts with Argon2id passwords, database-backed sessions, CSRF protection, and login throttling.
- Per-user YouTube cookie sessions, feeds, comments, subscriptions, search, download queues, and files.
- Personalized YouTube **Home**, **Subscriptions**, **Watch Later**, and **Favorites** feeds, plus channel uploads, channel playlists, playlist pages, search, and comments.
- Download quality from best available down to 360p, or extract MP3 audio. Playlists download into their own folders.
- Live download progress with speed, ETA, cancellation, and a downloads drawer.
- Download management page at `/downloads` lists the current user's finished files (including playlist folders) with **Open**, **Play in mpv/VLC**, and **Delete** actions.
- Settings page at `/settings` for playback player preference (`mpv` or VLC), uploading or removing the current user's YouTube cookies, and signing out.
- Mobile VLC support: on iOS/Android the preferred player defaults to VLC; Play uses the VLC x-callback URL on iOS and an Android `intent://` URL for VLC. Mobile devices must be connected to the tailnet.
- Admin user management page at `/admin/users` for admins to create users, reset passwords, and disable or enable accounts.
- Finished downloads get stable stream paths based on their filename, not an ephemeral job ID, so links remain valid across server restarts.
- Settings for sessions, feeds and caches are scoped per user. Signed stream URLs let external players (`mpv` or VLC) fetch files without exposing the browser session.
- File streaming at `/files/<url-encoded relative path>` with `GET` and `HEAD`, `Accept-Ranges: bytes`, `206 Partial Content`, `416 Range Not Satisfiable`, chunked transfer, and MIME types suitable for `mpv`.
- Path confinement: only regular files inside the current user's download directory are served; traversal and symlink escapes are rejected.
- No Node.js, no build step, and no frontend framework.

## Requirements

Server:

- Python 3.10 or newer
- [`Flask`](https://flask.palletsprojects.com/) and [`Waitress`](https://docs.pylonsproject.org/projects/waitress/)
- [`argon2-cffi`](https://argon2-cffi.readthedocs.io/)
- [`yt-dlp`](https://github.com/yt-dlp/yt-dlp)
- `ffmpeg` for merging high-quality video/audio streams and MP3 extraction
- A writable media download directory, e.g. `/media/Youtube`
- A writable app data directory, e.g. `/var/lib/ytmpv`, containing SQLite state and per-user cookie files

In the Nix flake these Python dependencies, `yt-dlp`, `ffmpeg`, and `deno` are packaged and wrapped on the `ytmpv` executable's `PATH`.

Desktop client for **Play in mpv/VLC**:

- `mpv` or `vlc` (select the preferred player in Settings)
- The `ytmpv-player` protocol handler registered for `x-scheme-handler/ytmpv` (packaged by the flake as `ytmpv-player` and installed by `nixosModules.ytmpvClient`)
- Optional: `ytmpv_sync` to read the local Zen/Firefox session and upload cookies (packaged by the flake as `ytmpv-sync` and installed by `nixosModules.ytmpvClient`)

## Run locally

On a brand-new data directory the server seeds a default admin account with username `admin` and password `admin`. Change that password immediately after first login (Settings or `user set-password`). The default is only created when the `users` table is empty; it never overwrites or recreates existing accounts.

Additional accounts can be created from the admin UI or with the CLI. Passwords must be at least 8 characters; the CLI reads the password from the terminal or from stdin with `--password-stdin`:

```sh
python3 -m ytmpv user add alice --data-dir ./data --download-dir ./media
```

Start the web server and the download worker as separate processes:

```sh
export YTMPV_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"

python3 -m ytmpv serve \
  --host 127.0.0.1 \
  --port 8765 \
  --download-dir ./media \
  --data-dir ./data

python3 -m ytmpv worker \
  --download-dir ./media \
  --data-dir ./data \
  --max-workers 2
```

Open `http://127.0.0.1:8765/`, sign in as `admin`, then upload a Netscape `cookies.txt` under **Settings**. For local plain-HTTP development add `--no-secure-cookies` to `serve`; production behind Tailscale Serve should keep secure cookies enabled.

The web server creates a random `secret_key` file in the data directory if `YTMPV_SECRET_KEY` is not set.

## Accounts and cookie files

User management commands:

```sh
python3 -m ytmpv user add USERNAME [--admin] [--password-stdin]
python3 -m ytmpv user set-password USERNAME [--password-stdin]
python3 -m ytmpv user list
python3 -m ytmpv user disable USERNAME
python3 -m ytmpv user enable USERNAME
python3 -m ytmpv user import-cookies USERNAME FILE
```

Admins can also open `/admin/users` in the web UI to create user accounts, reset passwords, and disable or enable accounts. The UI does not allow disabling your own account, and it prevents disabling the last enabled admin.

Each user's YouTube cookies are stored under:

```text
<data-dir>/users/<user-id>/cookies.txt   # mode 0600, directory 0700
```

### Syncing cookies from the local browser

The easiest path is the desktop helper (`ytmpv_sync` on the NixOS client), which reads the current Zen/Firefox browser profile directly and uploads the cookies to ytmpv. It runs on the machine where the browser is signed in, because a web page cannot read `youtube.com` cookies from another origin.

```sh
ytmpv_sync --username admin
```

It:
1. Auto-detects the Zen profile (or accepts `--profile DIR`).
2. Runs `yt-dlp --cookies-from-browser firefox:<profile>` to read the current YouTube session.
3. Prompts for the ytmpv password, logs in, and uploads to `/api/me/cookies`.
4. Deletes the temporary cookie file immediately.

Use `--url https://...` to override the default runtime base URL and `--password-stdin` for non-interactive auth. It never prints or saves cookie contents locally.

### Manual export

If you prefer to export manually on any browser:

```sh
yt-dlp \
  --cookies-from-browser 'firefox:/path/to/browser/profile' \
  --cookies /tmp/cookies.txt \
  --simulate --flat-playlist \
  'https://www.youtube.com/feed/subscriptions'
```

Upload the resulting `cookies.txt` through **Settings** in the web UI, or import it on the server with `user import-cookies`. Never commit cookie files to Git or put them in the Nix store.

If a user has no cookies configured, personalized feeds will be empty with a warning. Cookie files are per-user; one user's login is never used for another user's feeds or downloads.

## Options

`serve`:

```text
--host HOST                     Bind address (default: 127.0.0.1)
--port PORT                     HTTP port (default: 8765)
--download-dir DIR              Base media directory (default: ~/Downloads/ytmpv)
--data-dir DIR                  Database/cookie directory (default: ~/.local/share/ytmpv)
--yt-dlp PATH                   yt-dlp executable
--feed-limit N                  Maximum videos per feed (default: 50, max: 100)
--no-secure-cookies             Allow session cookies over plain HTTP (local development)
--version                       Print the version
```

`worker`:

```text
--download-dir DIR              Base media directory
--data-dir DIR                  Database/cookie directory
--yt-dlp PATH                   yt-dlp executable
--max-workers N                 Maximum concurrent downloads (default: 2)
--poll-interval SECONDS         Queue poll interval (default: 0.5)
```

Environment equivalents: `YTMPV_HOST`, `YTMPV_PORT`, `YTMPV_DOWNLOAD_DIR`, `YTMPV_DATA_DIR`, `YTMPV_YTDLP`, `YTMPV_FEED_LIMIT`, `YTMPV_WORKERS`, `YTMPV_SECRET_KEY`.

## Storage layout

```text
<data-dir>/
├── ytmpv.sqlite                 # users, sessions, download jobs
├── secret_key                   # fallback session/signing secret if env unset
└── users/<user-id>/cookies.txt  # per-user YouTube cookie file, mode 0600

<download-dir>/
└── users/<user-id>/
    ├── Some Video [abc123].mkv
    └── Playlist Name/
        └── 001 - Track [abc123].mp3
```

`/api/jobs`, `/api/files`, `/api/download`, `/api/download_playlist`, `/api/jobs/*/cancel`, and `/api/files/delete` are all scoped to the signed-in user. A user cannot read, cancel, or delete another user's jobs or files.

## Streaming and playback

Finished single-video downloads are exposed at:

```text
/files/<url-encoded relative path under the user's download directory>
```

Examples:

```text
/files/My%20Video%20%5Babc123%5D.mkv
/files/A%20Playlist/001%20-%20Track%20%5Babc123%5D.mp3
```

`GET` without a range returns `200 OK`. `HEAD` returns headers only. A valid single `Range` request returns `206 Partial Content`, `Content-Range`, and the requested bytes; unsatisfiable or malformed ranges return `416` with `Content-Range: bytes */<size>`.

File requests require either:

- a valid browser session cookie, or
- a short-lived signed token (`?token=...`) generated by the server for that user and path.

### Protocol handler

Clicking **Play in mpv** or **Play in VLC** in the downloads drawer or downloads page opens a custom URL like:

```text
ytmpv://play?path=%2Ffiles%2FMy%20Video%20%5Babc123%5D.mkv&token=...&title=My%20Video&player=vlc
```

The desktop handler is intentionally strict:

- Only the `ytmpv` scheme and `play` host/action are accepted.
- The `path` must be a relative path beginning with `/files/`, with no `..`, `.`, control characters, backslashes, or query/fragment injection.
- The path segments are normalized and percent-encoded before building the stream URL.
- The `token` is optional and allowed only as a base64url token.
- The origin is fixed to the server base URL configured in the handler (in the NixOS deployment, rendered at runtime to `/run/secrets/rendered/ytmpv-base-url`); the handler never accepts arbitrary hosts, `file://` URLs, or local filesystem paths.
- The handler launches the selected player (`mpv` by default, or VLC when chosen in Settings) detached with the validated HTTPS stream URL and title.
- On mobile browsers, the Play button bypasses the desktop `ytmpv://` handler: iOS uses `vlc-x-callback://x-callback-url/stream?url=...` and Android uses `intent://...package=org.videolan.vlc;...`. VLC must be installed on the phone, and the phone must be on the tailnet; Android includes a browser fallback for when VLC is unavailable.

Both desktop helpers in `client/` read the server origin from the file named by `YTMPV_BASE_URL_FILE` (default `/run/secrets/rendered/ytmpv-base-url`). `services.ytmpvClient.baseUrlFile` wraps the installed binaries to set that default while still allowing an environment override.

**Copy URL** copies an absolute signed stream URL using the current origin.

## How it works

- The web process handles authentication, feeds/search/comments requests, file listing/deletion/streaming, and API calls.
- A separate worker process polls the SQLite job table, runs `yt-dlp`, updates progress, and stores the output path when a download finishes.
- Feed, comment, and subscription caches live in the web process and are keyed by user ID. They are cleared on restart.
- Jobs survive web restarts; a worker restart requeues interrupted jobs and downloads continue with `yt-dlp --continue`.
- Downloads run two workers at a time by default, with cancellation delivered to the whole `yt-dlp` process group.
- Single-video jobs record the final file path emitted after merging; playlist downloads land in per-playlist folders.
- The browser player uses YouTube's embedded player; **Watch** opens it. **Download** queues the video on the server.
- There is no server-side player mode; the desktop protocol handler launches local `mpv` or VLC with a signed HTTPS URL.

## Flake usage

This repository is a flake, so it can be consumed as an input without copying
the packaging derivation into the consuming configuration:

```nix
{
  inputs.ytmpv = {
    url = "github:YOUR_ACCOUNT/ytmpv"; # or git+ssh for a private repository
    inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { self, nixpkgs, ytmpv, ... }: {
    nixosConfigurations.example = nixpkgs.lib.nixosSystem {
      modules = [
        ytmpv.nixosModules.default
        ytmpv.nixosModules.ytmpvClient
        ({ config, ... }: {
          services.ytmpv = {
            enable = true;
            dataDir = "/var/lib/ytmpv";
            downloadDir = "/media/Youtube";
            environmentFile = config.sops.templates."ytmpv.env".path;
          };
          services.ytmpvClient = {
            enable = true;
            baseUrlFile = "/run/secrets/rendered/ytmpv-base-url";
          };
        })
      ];
    };
  };
}
```

Outputs:

- `packages.<system>.default` / `packages.<system>.ytmpv`: the Python
  application, wrapped with `Flask`, `waitress`, `argon2-cffi`, `yt-dlp`,
  `ffmpeg`, and `deno` on its `PATH`.
- `packages.<system>.ytmpv-player`: the `ytmpv://` protocol handler wrapper
  (`mpv` and `vlc` included).
- `packages.<system>.ytmpv-sync`: the `ytmpv_sync` cookie-sync wrapper
  (`yt-dlp` included).
- `nixosModules.default` (aliases `ytmpv` and `ytmpvServer`): the
  `services.ytmpv` NixOS module. It creates the service user/group and
  directories, and runs `ytmpv.service` plus `ytmpv-worker.service` with a
  hardened systemd sandbox. Options include `package`, `user`, `group`,
  `dataDir`, `downloadDir`, `tmpfilesRules`, `host`, `port`, `feedLimit`,
  `maxWorkers`, `pollInterval`, `secureCookies`, `environmentFile`,
  `extraEnvironment`, `extraPackages`, and `openFirewall`. Override
  `tmpfilesRules` to change directory ownership/modes or to avoid touching the
  base `downloadDir` when it is an externally managed mountpoint.
- `nixosModules.ytmpvClient`: installs `ytmpv-player`, `ytmpv_sync`, the
  desktop entry, and the `x-scheme-handler/ytmpv` MIME association via
  `services.ytmpvClient`. Options are `playerPackage`, `syncPackage`, and
  `baseUrlFile` (default `/run/secrets/rendered/ytmpv-base-url`).
- `overlays.default`: adds `pkgs.ytmpv`, `pkgs.ytmpv-player`, and
  `pkgs.ytmpv-sync`.
- `checks.<system>.ytmpv` / `ytmpv-player` / `ytmpv-sync`: build the packages
  and run the unit tests.

`environmentFile` must point to a runtime-rendered file (for example a sops
template), not a Nix store path, so `YTMPV_SECRET_KEY` stays out of the store.
The module does not manage Tailscale Serve; keep that in the deployment
configuration.

## NixOS deployment in `~/nixconf`

- `modules/features/services/ytmpv-server.nix` imports the flake's
  `nixosModules.default`, enables `services.ytmpv` with the Asa paths, renders
  `ytmpv.env` from sops, and runs `tailscale-serve-ytmpv` to publish the UI on
  port `8443`.
- The service runs as the dedicated `ytmpv` system user. State lives in
  `/var/lib/ytmpv`; user files live under `/media/Youtube/users/<id>`.
- `ytmpv_secret_key` is stored in `secrets/asa.yaml` and rendered to
  `/run/secrets/rendered/ytmpv.env`; it is never in the Nix store.
- Tailscale Serve publishes the web UI over HTTPS on port `8443`.
- `modules/features/desktop/ytmpv-client.nix` imports the flake's
  `nixosModules.ytmpvClient` and enables `services.ytmpvClient`; the scripts
  themselves live in this repository under `client/`.

### Migrating the old single-user deployment

After the new services have started once on an empty database, the default `admin` / `admin` account exists as user ID 1. Migrate old downloads into that admin user's directory and import the existing cookie file. Run these as root on Asa, or adapt paths as needed:

```sh
sudo install -d -o ytmpv -g ytmpv -m 0700 /var/lib/ytmpv /media/Youtube/users/1
# First start creates admin (id 1) with default password admin; optionally change it now:
sudo -u ytmpv ytmpv user set-password admin --data-dir /var/lib/ytmpv
# Move existing downloads (everything except the new users/ directory):
sudo find /media/Youtube -mindepth 1 -maxdepth 1 ! -name users -exec mv {} /media/Youtube/users/1/ \;
sudo chown -R ytmpv:ytmpv /media/Youtube/users/1
# Import the old cookie file, or upload it in Settings after signing in:
sudo -u ytmpv ytmpv user import-cookies admin /path/to/cookies.txt --data-dir /var/lib/ytmpv
```

If the database already has users, no default admin is created. Run `sudo -u ytmpv ytmpv user add USERNAME --admin --data-dir /var/lib/ytmpv` to create one explicitly.

Account management is available at `/admin/users` after signing in as an admin. `admin` / `admin` is a first-boot default only; change it immediately.

The legacy `ytmpv_sync.sh` SSH copy into the shared `ozhang` home directory has been removed. Its replacement is the per-user `ytmpv_sync` helper described above, which authenticates as the selected ytmpv user and uploads to that user's account.

## Notes and limitations

- ytmpv remains intended for a tailnet/household deployment. Tailscale provides network access control, and local accounts separate users and their YouTube credentials.
- There is no public signup, password reset email, or MFA. Bootstrap an admin via the CLI, then use `/admin/users` for day-to-day account management.
- Personalized feeds depend on each user's cookie file. If a feed is empty, re-export and upload fresh cookies.
- Download directory quotas and an admin UI for monitoring all users are not implemented yet.
- Comments load on demand and can take several seconds for popular videos; reply threads are collapsed until expanded and capped at 1000 comments.
- The embedded browser player depends on the video allowing embedding.
- Playlist job entries do not have a single file to stream; open the playlist folder files directly or download individual videos for one-click playback.
- YouTube changes frequently; keep `yt-dlp` up to date if feeds or downloads break.
