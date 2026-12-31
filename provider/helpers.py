"""Helpers for the NewPipe sources provider: yt-dlp extraction and model parsing."""

from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote_plus, urlparse

import aiohttp
import yt_dlp
from yt_dlp.utils import DownloadError

from music_assistant_models.enums import ContentType, ImageType, MediaType
from music_assistant_models.errors import (
    InvalidDataError,
    MediaNotFoundError,
    UnplayableMediaError,
)
from music_assistant_models.media_items import (
    Artist,
    AudioFormat,
    MediaItemImage,
    ProviderMapping,
    Track,
    UniqueList,
)

from music_assistant.helpers.util import parse_title_and_version

from .constants import (
    CONTENT_TYPE_MAP,
    SERVICE_BANDCAMP,
    SERVICE_CCC,
    SERVICE_PEERTUBE,
    SERVICE_SOUNDCLOUD,
    YOUTUBE_CLIENT_ATTEMPTS,
    SERVICE_YOUTUBE,
)

if TYPE_CHECKING:
    from music_assistant.models.music_provider import MusicProvider

# YouTube video ids that belong to a playlist rather than a single video
PLAYLIST_ID_PREFIXES = (
    "PL",
    "LL",
    "FL",
    "SL",
    "AL",
    "TL",
    "NL",
    "RL",
    "UL",
    "OL",
    "UU",
    "EU",
    "RU",
)

# matches the ytInitialData payload of a YouTube watch page
YT_INITIAL_DATA_RE = re.compile(r"var ytInitialData = (\{.+?\});</script>", re.S)

# matches the embedded conferences payload of the media.ccc.de index page
CCC_CONFERENCES_RE = re.compile(r"\{\"conferences\":\[")

# characters illegal (or awkward) in file/folder names on common filesystems
ILLEGAL_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

LOGGER = logging.getLogger(__name__)


async def extract(
    provider: MusicProvider, url: str, opts: dict[str, Any]
) -> dict[str, Any] | None:
    """
    Run a yt-dlp extraction off the event loop.

    :param provider: The provider instance, used for throttling.
    :param url: The URL (or yt-dlp search query) to extract.
    :param opts: The yt-dlp options to use.
    """
    async with provider.throttler.acquire(), provider.ytdlp_sem:
        return await asyncio.to_thread(_extract_sync, url, opts)


def youtube_client_opts(opts: dict[str, Any], client: str | None) -> dict[str, Any]:
    """Return the options with the given YouTube client, None for yt-dlp's defaults."""
    if client is None:
        return dict(opts)
    return {**opts, "extractor_args": {"youtube": {"player_client": [client]}}}


async def is_refused(provider: MusicProvider, url: str) -> bool:
    """
    Return if the server refuses to stream the given address.

    Asks for the whole file like ffmpeg does and hangs up after the headers: YouTube
    answers small ranges even for addresses it refuses to stream.
    """
    try:
        async with provider.mass.http_session.get(
            url,
            headers={"Range": "bytes=0-"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            return response.status in (403, 410)
    except (aiohttp.ClientError, TimeoutError):
        # not a refusal: leave the verdict to the player
        return False


def _extract_sync(url: str, opts: dict[str, Any]) -> dict[str, Any] | None:
    """Run yt-dlp in this thread."""
    with yt_dlp.YoutubeDL(dict(opts)) as ytdl:
        return ytdl.extract_info(url, download=False)


def safe_filename(name: str) -> str:
    """
    Replace characters illegal (or awkward) in file/folder names.

    :param name: The name to sanitize.
    """
    name = ILLEGAL_PATH_CHARS_RE.sub("_", name).strip(" .")
    return name or "untitled"


async def download_track(
    provider: MusicProvider,
    url: str,
    dest_dir: str,
    audio_format: str,
    title: str,
    artist: str,
    album: str | None,
    track_number: int | None,
) -> pathlib.Path | None:
    """
    Download a track's audio off the event loop, tagged with its metadata.

    :param provider: The provider instance, used for throttling.
    :param url: The URL to download.
    :param dest_dir: The directory to download into; a per-artist subfolder
        is created under it.
    :param audio_format: yt-dlp's ``--audio-format`` value (``"best"`` keeps
        the source codec, remuxing only).
    :param title: The track title, used for the filename and the title tag.
    :param artist: The artist name, used for the artist subfolder and tag.
    :param album: The album name, when known, used for the album tag.
    :param track_number: The track number, when known, used for the
        filename and tag.
    """
    async with provider.throttler.acquire(), provider.ytdlp_sem:
        return await asyncio.to_thread(
            _download_track_sync,
            url,
            dest_dir,
            audio_format,
            title,
            artist,
            album,
            track_number,
        )


def _download_track_sync(
    url: str,
    dest_dir: str,
    audio_format: str,
    title: str,
    artist: str,
    album: str | None,
    track_number: int | None,
) -> pathlib.Path | None:
    """Download one track's audio to dest_dir and tag it. Runs in a thread."""
    out_dir = pathlib.Path(dest_dir) / safe_filename(artist or "Unknown Artist")
    out_dir.mkdir(parents=True, exist_ok=True)
    name = safe_filename(f"{track_number:02d} - {title}" if track_number else title)
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "format": "bestaudio/best",
        "outtmpl": str(out_dir / f"{name}.%(ext)s"),
        # always run the extractor, even for "best": it strips the muxed
        # video track so only the audio is kept, without forcing a re-encode
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": audio_format}],
    }
    clients = YOUTUBE_CLIENT_ATTEMPTS if "youtube.com/" in url else (None,)
    for attempt, client in enumerate(clients, 1):
        try:
            with yt_dlp.YoutubeDL(youtube_client_opts(opts, client)) as ydl:
                info = ydl.extract_info(url, download=True)
            break
        except DownloadError:
            if attempt == len(clients):
                raise
    downloads = (info or {}).get("requested_downloads") or []
    filepath = downloads[0].get("filepath") if downloads else ydl.prepare_filename(info or {})
    if not filepath:
        return None
    path = pathlib.Path(filepath)
    if not path.exists():
        return None
    _tag_file(path, title, artist, album, track_number)
    return path


def _tag_file(
    path: pathlib.Path,
    title: str,
    artist: str,
    album: str | None,
    track_number: int | None,
) -> None:
    """
    Write basic text tags with mutagen's format-agnostic "easy" interface.

    Best-effort: tagging must never fail the download itself, so any error
    (including mutagen not being installed) is logged and swallowed. Cover
    art is not embedded; mutagen's easy interface does not support it, and
    the per-format APIs that do were left out rather than shipped unverified.
    """
    try:
        import mutagen
    except ImportError:
        LOGGER.warning(
            "mutagen is not installed, downloaded file was not tagged: %s", path
        )
        return
    try:
        tags = mutagen.File(path, easy=True)
        if tags is None:
            LOGGER.warning("Unrecognized audio format, could not tag: %s", path)
            return
        tags["title"] = title
        tags["artist"] = artist
        if album:
            tags["album"] = album
        if track_number:
            tags["tracknumber"] = str(track_number)
        tags.save()
    except Exception as error:  # noqa: BLE001 - tagging must never fail the download
        LOGGER.warning("Failed to tag %s: %s", path, error)


async def peertube_get(
    provider: MusicProvider,
    instance: str,
    path: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Query the REST API of a PeerTube instance.

    :param provider: The provider instance, used for throttling.
    :param instance: The base URL of the PeerTube instance to query.
    :param path: The API path to query, relative to ``/api/v1``.
    :param params: The query string parameters to send.
    """
    url = f"{instance.rstrip('/')}/api/v1/{path}"
    async with provider.throttler.acquire():
        async with provider.mass.http_session.get(
            url, params=params, timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            resp.raise_for_status()
            return await resp.json()


def split_item_id(item_id: str) -> tuple[str, str]:
    """
    Split a provider item id into its service and raw id.

    :param item_id: The provider item id, e.g. ``youtube:dQw4w9WgXcQ``.
    :raises InvalidDataError: When the item id carries no service prefix.
    """
    service, _, raw_id = item_id.partition(":")
    if not service or not raw_id:
        raise InvalidDataError(f"Invalid item id: {item_id}")
    return service, raw_id


def make_item_id(service: str, raw_id: str) -> str:
    """
    Build a provider item id from a service and its raw id.

    :param service: The service the item is on, e.g. ``youtube``.
    :param raw_id: The id of the item on that service.
    """
    return f"{service}:{raw_id}"


def item_url(service: str, raw_id: str) -> str:
    """
    Rebuild the canonical URL of a provider item from its raw id.

    :param service: The service the item is on.
    :param raw_id: The id of the item on that service.
    :raises InvalidDataError: When the service is unknown.
    """
    if service == SERVICE_YOUTUBE:
        # video ids are always 11 characters, channels are UC + 22, anything
        # else (PL, OLAK5uy_, RD, ...) is a playlist
        if len(raw_id) == 11:
            return f"https://www.youtube.com/watch?v={raw_id}"
        if raw_id.startswith("UC") and len(raw_id) == 24:
            return f"https://www.youtube.com/channel/{raw_id}"
        return f"https://www.youtube.com/playlist?list={raw_id}"
    if service == SERVICE_SOUNDCLOUD:
        if re.fullmatch(r"tracks/\d+", raw_id):
            return f"https://api.soundcloud.com/{raw_id}"
        return f"https://soundcloud.com/{raw_id}"
    if service == SERVICE_BANDCAMP:
        band, _, rest = raw_id.partition("/")
        return f"https://{band}.bandcamp.com/{rest}"
    if service == SERVICE_PEERTUBE:
        host, _, video_id = raw_id.partition("/")
        return f"https://{host}/videos/watch/{video_id}"
    if service == SERVICE_CCC:
        return f"https://media.ccc.de/v/{raw_id}"
    raise InvalidDataError(f"Unknown service: {service}")


def youtube_search_url(query: str, search_filter: str) -> str:
    """
    Build the URL of a filtered YouTube search results page.

    :param query: The search query.
    :param search_filter: The ``sp`` filter token, see ``constants``.
    """
    return (
        f"https://www.youtube.com/results?search_query={quote_plus(query)}"
        f"&sp={search_filter}"
    )


def classify_youtube_entry(entry: dict[str, Any]) -> MediaType:
    """
    Classify a flat YouTube search result.

    :param entry: The flat entry to classify.
    """
    if entry.get("duration") is not None or entry.get("live_status"):
        return MediaType.TRACK
    raw_id = str(entry.get("id") or "")
    if raw_id.startswith("UC"):
        return MediaType.ARTIST
    if raw_id.startswith(PLAYLIST_ID_PREFIXES):
        return MediaType.PLAYLIST
    return MediaType.TRACK


def classify_soundcloud_entry(entry: dict[str, Any]) -> MediaType:
    """
    Classify a flat SoundCloud search result.

    :param entry: The flat entry to classify.
    """
    if "/sets/" in str(entry.get("webpage_url") or ""):
        return MediaType.PLAYLIST
    return MediaType.TRACK


def soundcloud_path(entry: dict[str, Any]) -> str | None:
    """
    Return the permalink path of a SoundCloud item, e.g. ``user/track-slug``.

    :param entry: The yt-dlp entry to read the permalink from.
    """
    return _path_after_domain(
        str(entry.get("webpage_url") or ""), "soundcloud.com"
    )


def bandcamp_path(url: str) -> str | None:
    """
    Return the item path of a Bandcamp URL, e.g. ``band/track/slug``.

    :param url: The Bandcamp URL to read the item path from.
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if not host.endswith(".bandcamp.com") or not parsed.path.strip("/"):
        return None
    band = host.removesuffix(".bandcamp.com")
    return f"{band}{parsed.path.rstrip('/')}"


def _soundcloud_raw_id(info: dict[str, Any]) -> str | None:
    """Return a SoundCloud track's permalink path, else ``tracks/<numeric id>``."""
    for key in ("webpage_url", "url"):
        path = _path_after_domain(str(info.get(key) or ""), "soundcloud.com")
        if path and not path.startswith("tracks/"):
            return path
    track_id = str(info.get("id") or "")
    return f"tracks/{track_id}" if track_id.isdigit() else None


def _path_after_domain(url: str, domain: str) -> str | None:
    """Return the path of a URL on the given domain, without the leading slash."""
    parsed = urlparse(url)
    if parsed.hostname and parsed.hostname.endswith(domain) and parsed.path.strip("/"):
        return parsed.path.strip("/")
    return None


def map_content_type(ext: str | None, acodec: str | None = None) -> ContentType:
    """
    Map a yt-dlp container/codec combination to a Music Assistant content type.

    :param ext: The container extension reported by yt-dlp.
    :param acodec: The audio codec reported by yt-dlp.
    """
    ext = (ext or "").lower()
    if ext == "webm":
        return (
            ContentType.VORBIS
            if "vorbis" in (acodec or "").lower()
            else ContentType.OPUS
        )
    return CONTENT_TYPE_MAP.get(ext, ContentType.UNKNOWN)


def build_audio_format(info: dict[str, Any]) -> AudioFormat:
    """
    Build an audio format from yt-dlp stream info.

    :param info: The info dict of a single stream as returned by yt-dlp.
    """
    bit_rate = info.get("abr")
    # AudioFormat.sample_rate is a plain int with a default: leave it out when
    # yt-dlp does not report one instead of passing None
    sample_rate = {"sample_rate": int(info["asr"])} if info.get("asr") else {}
    return AudioFormat(
        content_type=map_content_type(info.get("ext"), info.get("acodec")),
        # yt-dlp reports the average bitrate in kbps, the model expects kbps
        bit_rate=int(bit_rate) if bit_rate else None,
        **sample_rate,
    )


def build_images(
    provider_instance: str, thumbnails: Any
) -> UniqueList[MediaItemImage]:
    """
    Build media item images from yt-dlp thumbnail data.

    :param provider_instance: The provider instance id to tag the images with.
    :param thumbnails: The thumbnails value of a yt-dlp info dict.
    """
    if isinstance(thumbnails, str):
        thumbnails = [{"url": thumbnails}]
    for thumb in thumbnails or []:
        url = thumb.get("url") if isinstance(thumb, dict) else None
        if url:
            return UniqueList(
                [
                    MediaItemImage(
                        type=ImageType.THUMB,
                        path=url,
                        provider=provider_instance,
                        remotely_accessible=True,
                    )
                ]
            )
    return UniqueList()


def resolve_artist(
    provider_domain: str,
    provider_instance: str,
    service: str,
    info: dict[str, Any],
) -> Artist | None:
    """
    Resolve the artist of a track from a yt-dlp info dict.

    :param provider_domain: The provider domain the artist belongs to.
    :param provider_instance: The provider instance id to tag the artist with.
    :param service: The service the item was extracted from.
    :param info: The (flat or full) info dict to resolve the artist from.
    """
    name = (
        info.get("artist")
        or info.get("uploader")
        or info.get("channel")
        or info.get("creator")
    )
    if not name:
        return None
    artist_id, url = _resolve_artist_id(service, info, str(name))
    return build_artist(
        provider_domain,
        provider_instance,
        service,
        artist_id,
        str(name),
        url=url,
        thumbnails=info.get("thumbnails"),
    )


def _resolve_artist_id(
    service: str, info: dict[str, Any], name: str
) -> tuple[str, str | None]:
    """Resolve the artist id and page URL from a yt-dlp info dict."""
    if service == SERVICE_YOUTUBE:
        artist_id = str(info.get("channel_id") or info.get("uploader_id") or name)
        url = info.get("channel_url") or info.get("uploader_url")
        if not url and info.get("channel_id"):
            url = f"https://www.youtube.com/channel/{info['channel_id']}"
        return artist_id, url
    if service == SERVICE_SOUNDCLOUD:
        # the artist page is keyed by permalink, which only the page URL carries
        url = info.get("uploader_url")
        permalink = _path_after_domain(str(url or ""), "soundcloud.com") if url else None
        return permalink or str(info.get("uploader_id") or name), url
    if service == SERVICE_BANDCAMP:
        # the band is identified by the subdomain of the item's page
        host = urlparse(str(info.get("webpage_url") or "")).hostname or ""
        band = host.removesuffix(".bandcamp.com")
        return band or name, f"https://{band}.bandcamp.com/" if band else None
    if service == SERVICE_PEERTUBE:
        return str(info.get("channel_id") or name), info.get("channel_url")
    # media.ccc.de recordings carry a creator credit, not an artist page
    return name, None


def build_artist(
    provider_domain: str,
    provider_instance: str,
    service: str,
    artist_id: str,
    name: str,
    url: str | None = None,
    thumbnails: Any = None,
    description: str | None = None,
) -> Artist:
    """
    Build an Artist from the fields of a yt-dlp info dict.

    :param provider_domain: The provider domain the artist belongs to.
    :param provider_instance: The provider instance id to tag the artist with.
    :param service: The service the artist is on.
    :param artist_id: The id of the artist on that service.
    :param name: The display name of the artist.
    :param url: The canonical URL of the artist's page, when known.
    :param thumbnails: Thumbnail data of the artist, when known.
    :param description: The biography of the artist, when known.
    """
    item_id = make_item_id(service, artist_id)
    artist = Artist(
        item_id=item_id,
        name=name,
        provider=provider_domain,
        provider_mappings={
            ProviderMapping(
                item_id=item_id,
                provider_domain=provider_domain,
                provider_instance=provider_instance,
                url=url,
            )
        },
    )
    if description:
        artist.metadata.description = description
    if images := build_images(provider_instance, thumbnails):
        artist.metadata.images = images
    return artist


def build_track(
    provider_domain: str,
    provider_instance: str,
    service: str,
    info: dict[str, Any],
    raw_id: str | None = None,
    position: int = 0,
    album: Any = None,
) -> Track:
    """
    Build a Track from a (flat or full) yt-dlp info dict.

    :param provider_domain: The provider domain the track belongs to.
    :param provider_instance: The provider instance id to tag the track with.
    :param service: The service the track is on.
    :param info: The (flat or full) info dict of the track as returned by yt-dlp.
    :param raw_id: The id of the track on the service,
        defaults to the info dict's id.
    :param position: The position of the track in a playlist, when part of one.
    :param album: A prebuilt Album for the track, when its page is known.
    """
    if raw_id is None and service == SERVICE_SOUNDCLOUD:
        # yt-dlp's numeric id is not a soundcloud.com path; item_url() must resolve it
        raw_id = _soundcloud_raw_id(info)
    raw_id = str(raw_id if raw_id is not None else info.get("id") or "")
    item_id = make_item_id(service, raw_id)
    name, version = parse_title_and_version(info.get("title") or raw_id)
    duration = info.get("duration")
    track = Track(
        item_id=item_id,
        provider=provider_domain,
        name=name,
        version=version,
        # Track.duration and Track.track_number are plain ints (default 0): None
        # passes construction but fails to deserialize, which breaks the cache,
        # the queue and play_media
        duration=int(duration) if duration else 0,
        track_number=int(info.get("track_number") or 0),
        provider_mappings={
            ProviderMapping(
                item_id=item_id,
                provider_domain=provider_domain,
                provider_instance=provider_instance,
                url=info.get("webpage_url") or info.get("url"),
            )
        },
        position=position,
    )
    if artist := resolve_artist(provider_domain, provider_instance, service, info):
        track.artists.append(artist)
    if album is not None:
        track.album = album
    if images := build_images(
        provider_instance, info.get("thumbnails") or info.get("thumbnail")
    ):
        track.metadata.images = images
    if description := info.get("description"):
        track.metadata.description = description
    if genres := _parse_genres(info):
        track.metadata.genres = genres
    return track


def _parse_genres(info: dict[str, Any]) -> set[str]:
    """Parse the genres of a yt-dlp info dict."""
    raw = info.get("genres")
    if isinstance(raw, str):
        # SoundCloud reports genres and tags as stringified Python lists
        raw = re.findall(r"'([^']*)'", raw) or [raw]
    elif not raw and info.get("genre"):
        raw = [info["genre"]]
    return {str(genre).strip() for genre in raw or [] if str(genre).strip()}


def parse_yt_related(html: str) -> list[dict[str, Any]]:
    """
    Parse the related videos of a YouTube watch page.

    :param html: The HTML of the watch page to parse.
    """
    match = YT_INITIAL_DATA_RE.search(html)
    if not match:
        return []
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []
    results = (
        data.get("contents", {})
        .get("twoColumnWatchNextResults", {})
        .get("secondaryResults", {})
        .get("secondaryResults", {})
        .get("results", [])
    )
    related: list[dict[str, Any]] = []
    for item in results:
        section = item.get("itemSectionRenderer") or {}
        for content in section.get("contents") or []:
            lockup = content.get("lockupViewModel") or {}
            metadata = lockup.get("metadata", {}).get("lockupMetadataViewModel", {})
            title = metadata.get("title", {}).get("content")
            if not lockup.get("contentId") or not title:
                continue
            channel_name, channel_url = _parse_lockup_channel(metadata)
            related.append(
                {
                    "id": lockup["contentId"],
                    "title": title,
                    "channel": channel_name,
                    "channel_url": channel_url,
                }
            )
    return related


def _parse_lockup_channel(
    metadata: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Extract the channel name and url from a lockup metadata view model."""
    rows = (
        metadata.get("metadata", {})
        .get("contentMetadataViewModel", {})
        .get("metadataRows", [])
    )
    name = None
    if rows:
        parts = rows[0].get("metadataParts") or []
        if parts:
            name = parts[0].get("text", {}).get("content")
    avatar = metadata.get("image", {}).get("decoratedAvatarViewModel", {})
    url = (
        avatar.get("rendererContext", {})
        .get("commandContext", {})
        .get("onTap", {})
        .get("innertubeCommand", {})
        .get("commandMetadata", {})
        .get("webCommandMetadata", {})
        .get("url")
    )
    return name, url or None


def peertube_video_info(
    instance_host: str, video: dict[str, Any]
) -> dict[str, Any]:
    """
    Normalize a PeerTube video object to the yt-dlp info dict shape.

    :param instance_host: The host of the PeerTube instance the video is on.
    :param video: The video object as returned by the PeerTube API.
    """
    channel = video.get("videoChannel") or {}
    account = video.get("account") or {}
    thumbnail = video.get("thumbnail") or {}
    thumb_url = thumbnail.get("path")
    channel_name = channel.get("name") or ""
    return {
        "id": video.get("uuid"),
        "title": video.get("name"),
        "duration": video.get("duration"),
        "description": video.get("description"),
        "thumbnail": f"https://{instance_host}{thumb_url}" if thumb_url else None,
        "channel": channel.get("displayName"),
        "channel_id": channel_name,
        "channel_url": (
            f"https://{instance_host}/video-channels/{channel_name}"
            if channel_name
            else None
        ),
        "uploader": account.get("name"),
        "webpage_url": f"https://{instance_host}/videos/watch/{video.get('uuid')}",
    }


def parse_ccc_conferences(html: str) -> list[tuple[str, str]]:
    """
    Parse the conference archive from the media.ccc.de conferences page.

    :param html: The HTML of the conferences index page.
    :return: Tuples of (conference acronym, conference title).
    """
    return [
        (str(conference.get("acronym") or ""), str(conference.get("title") or ""))
        for conference in _extract_ccc_conferences_json(html)
        if conference.get("acronym")
    ]


def _extract_ccc_conferences_json(html: str) -> list[dict[str, Any]]:
    """Extract the conferences JSON array from the page HTML."""
    payload_start = html.find('{"conferences":[')
    if payload_start == -1:
        return []
    array_start = html.find("[", payload_start)
    depth = 0
    in_string = False
    escaped = False
    for index in range(array_start, len(html)):
        char = html[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[array_start : index + 1])
                except json.JSONDecodeError:
                    return []
    return []


def translate_ytdlp_error(err: DownloadError, item_id: str) -> Exception:
    """
    Translate a yt-dlp extraction error to a Music Assistant error.

    :param err: The yt-dlp error to translate.
    :param item_id: The provider item id that failed to extract.
    """
    message = str(err).lower()
    if "drm" in message:
        return UnplayableMediaError(f"{item_id} is protected and can not be played")
    if any(
        word in message
        for word in ("does not exist", "not available", "unavailable", "404")
    ):
        return MediaNotFoundError(f"{item_id} is not available")
    return UnplayableMediaError(f"{item_id} can not be played: {err}")
