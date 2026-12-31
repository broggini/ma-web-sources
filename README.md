# Web Sources for Music Assistant (unofficial)

A music provider for [Music Assistant](https://music-assistant.io) that streams audio from YouTube,
SoundCloud, Bandcamp, PeerTube and media.ccc.de **without an account**. Search, playlists and
"add to library" (which downloads the track into a folder) are supported.

> Unofficial. Not affiliated with Music Assistant, NewPipe or yt-dlp. Written with the help of AI
> (Claude) and tested only on the author's own server.

## How it works
- YouTube, SoundCloud, Bandcamp: [yt-dlp](https://github.com/yt-dlp/yt-dlp), run in worker threads.
- PeerTube: the instance's REST API. media.ccc.de: its public index plus yt-dlp.
- It follows the *idea* of the NewPipe app (account-free access to these sources) but contains no
  NewPipe or NewPipe Extractor code.

## Install
You need Docker with Compose.

**New server:** download [`compose.yaml`](compose.yaml) into an empty folder and run
`docker compose up -d --build`.

**Existing Compose setup:** replace the `image:` line of your Music Assistant service with the line
below, keep your volumes, and run `docker compose up -d --build`. Back up `/data` first, and use the
server version you already run (an older server may not read a newer server's data):

```yaml
    build:
      context: https://github.com/broggini/ma-web-sources.git#main
      args:
        MA_VERSION: "2.10.5" # your current version
```

Then open Music Assistant: Settings → Providers → Add → **NewPipe Sources**.

**Downloads** need a writable folder. If your music is mounted read-only at `/media`, create the
folder `_newpipe_downloads` in it and mount only that one writable:
`- /path/to/music/_newpipe_downloads:/media/_newpipe_downloads`.

**Update:** `docker compose build --pull --no-cache && docker compose up -d`.

The Home Assistant add-on (app) version of Music Assistant is not supported: its image cannot be
changed.

## Not in the Music Assistant community catalog
Playing YouTube without ads or an account, and keeping downloads, are against the
[catalog rules](https://github.com/music-assistant/.github/blob/main/COMMUNITY_CATALOG_RULES.md).
Please don't ask the Music Assistant project or its community for help with this provider; use the
issues of this repository. Whether your use is allowed by a service's terms and your local law is
your own responsibility.

## Tests
Every push builds the image and runs the tests inside it (`.github/workflows/test.yml`).

## License
Apache-2.0, like the Music Assistant server it plugs into. yt-dlp is in the public domain (Unlicense).
