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
Tested with Music Assistant server **2.10.5** (see `VERSIONS.env`).
1. Make the `provider/` folder appear inside the server container as
   `.../site-packages/music_assistant/providers/newpipe/` (for example with a bind mount).
2. Restart the Music Assistant container (providers are imported once per process).
3. Settings → Providers → Add → "NewPipe Sources". Downloads go to `/media/_newpipe_downloads` by
   default; change it in the provider settings.

## Tests
Install `music-assistant==$MA_SERVER_VERSION`, `yt-dlp`, `pytest` and `pytest-asyncio`, put
`provider/` and `tests/*.py` at `music_assistant/providers/newpipe` in that install, then run pytest
there. `.github/workflows/update-deps.yml` does exactly this.

## License
Apache-2.0, like the Music Assistant server it plugs into. yt-dlp is in the public domain (Unlicense).
