"""Constants for the NewPipe sources provider."""

from music_assistant_models.enums import ContentType

CONF_DEFAULT_SERVICE = "default_service"
CONF_SEARCH_SERVICES = "search_services"
CONF_PEERTUBE_INSTANCES = "peertube_instances"
CONF_DOWNLOAD_PATH = "download_path"
CONF_DOWNLOAD_FORMAT = "download_format"

SERVICE_YOUTUBE = "youtube"
SERVICE_SOUNDCLOUD = "soundcloud"
SERVICE_BANDCAMP = "bandcamp"
SERVICE_PEERTUBE = "peertube"
SERVICE_CCC = "ccc"

ALL_SERVICES = (
    SERVICE_YOUTUBE,
    SERVICE_SOUNDCLOUD,
    SERVICE_BANDCAMP,
    SERVICE_PEERTUBE,
    SERVICE_CCC,
)

# Bandcamp's pages are JS-driven and bot-protected, yt-dlp can not search them
SEARCHABLE_SERVICES = (SERVICE_YOUTUBE, SERVICE_SOUNDCLOUD, SERVICE_PEERTUBE)

# well-known PeerTube instances, user configurable
DEFAULT_PEERTUBE_INSTANCES = (
    "https://peertube.cpy.re",
    "https://video.plom.fr",
    "https://peertube.tube",
    "https://tilvids.com",
)

# yt-dlp is updated very frequently to keep up with YouTube/SoundCloud changes.
# Installing it dynamically on provider init ensures the provider always uses
# the latest version without requiring a Music Assistant server update.
PACKAGES_TO_INSTALL = ("yt-dlp[default]",)

# YouTube signs its stream URLs for ~6 hours, SoundCloud CDN urls carry their
# own expiry: renew well before either can lapse
STREAM_EXPIRATION_SECONDS = 6 * 3600 - 600

# YouTube's search result filters (the `sp` query parameter), as used by NewPipe
YT_SEARCH_FILTER_CHANNELS = "EgIQAg%3D%3D"
YT_SEARCH_FILTER_PLAYLISTS = "EgIQAw%3D%3D"

# caps for listings that yt-dlp extracts in a single request
LISTING_LIMIT = 200

# default download location when a track/album/playlist is added to the
# library: expected to be mounted inside (or as) the folder the server's
# local filesystem provider scans, so downloads join the library on its
# next scan
DEFAULT_DOWNLOAD_PATH = "/media/_newpipe_downloads"

# yt-dlp --audio-format values offered for downloads; "best" keeps the
# source codec/container (remux only), the others force a transcode
DOWNLOAD_FORMATS = ("best", "m4a", "mp3", "opus", "flac")

# safety cap on how many tracks one "add to library" call downloads in one
# go, so a large channel playlist can't fill the disk unattended
MAX_DOWNLOAD_TRACKS = 100

# yt-dlp option presets: flat for listings, full for single items
YTDLP_FLAT_OPTS: dict[str, object] = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": True,
    "skip_download": True,
}
YTDLP_FULL_OPTS: dict[str, object] = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
}
YTDLP_STREAM_OPTS: dict[str, object] = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "format": "bestaudio/best",
}

# YouTube refuses about one in four stream addresses with 403, at random, and a refused address
# stays refused: fetch another one. The visionos client is several times faster than yt-dlp's
# default clients; those come last, for videos it does not offer.
YOUTUBE_CLIENT_ATTEMPTS: tuple[str | None, ...] = ("visionos", "visionos", "visionos", None)

# Music Assistant waits 8 seconds for a provider's search: answer before that with what is there
SEARCH_DEADLINE_SECONDS = 6.5

# map yt-dlp container extensions to Music Assistant content types,
# webm is resolved by codec in map_content_type
CONTENT_TYPE_MAP: dict[str, ContentType] = {
    "mp3": ContentType.MPEG,
    "m4a": ContentType.M4A,
    "mp4": ContentType.MP4,
    "ogg": ContentType.OGG,
    "opus": ContentType.OPUS,
    "vorbis": ContentType.VORBIS,
    "wav": ContentType.WAV,
    "flac": ContentType.FLAC,
    "aac": ContentType.AAC,
}
