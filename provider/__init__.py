"""NewPipe sources support for MusicAssistant.

Streams music from the sources of the NewPipe project (YouTube, SoundCloud,
Bandcamp, PeerTube and media.ccc.de) without requiring an account, using
yt-dlp for extraction.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import aiohttp
from aiohttp import ClientError
from music_assistant_models.config_entries import (
    ConfigEntry,
    ConfigEntryType,
    ConfigValueOption,
)
from music_assistant_models.enums import (
    AlbumType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import (
    InvalidDataError,
    MediaNotFoundError,
    SetupFailedError,
    UnplayableMediaError,
)
from music_assistant_models.media_items import (
    Album,
    Artist,
    BrowseFolder,
    ItemMapping,
    MediaItemType,
    Playlist,
    ProviderMapping,
    RecommendationFolder,
    SearchResults,
    Track,
    UniqueList,
)
from music_assistant_models.streamdetails import StreamDetails
from yt_dlp.utils import DownloadError

from music_assistant.constants import CONF_ENTRY_UNOFFICIAL_PROVIDER
from music_assistant.controllers.cache import use_cache
from music_assistant.helpers.throttle_retry import ThrottlerManager
from music_assistant.helpers.util import (
    get_package_version,
    import_module_in_thread,
    install_package,
)
from music_assistant.models.music_provider import MusicProvider

from . import helpers
from .constants import (
    CONF_DEFAULT_SERVICE,
    CONF_PEERTUBE_INSTANCES,
    CONF_SEARCH_SERVICES,
    DEFAULT_PEERTUBE_INSTANCES,
    LISTING_LIMIT,
    PACKAGES_TO_INSTALL,
    SEARCH_DEADLINE_SECONDS,
    SEARCHABLE_SERVICES,
    SERVICE_BANDCAMP,
    SERVICE_CCC,
    SERVICE_PEERTUBE,
    SERVICE_SOUNDCLOUD,
    SERVICE_YOUTUBE,
    CONF_DOWNLOAD_FORMAT,
    CONF_DOWNLOAD_PATH,
    DEFAULT_DOWNLOAD_PATH,
    DOWNLOAD_FORMATS,
    MAX_DOWNLOAD_TRACKS,
    STREAM_EXPIRATION_SECONDS,
    YOUTUBE_CLIENT_ATTEMPTS,
    YT_SEARCH_FILTER_CHANNELS,
    YT_SEARCH_FILTER_PLAYLISTS,
    YTDLP_FLAT_OPTS,
    YTDLP_FULL_OPTS,
    YTDLP_STREAM_OPTS,
    ALL_SERVICES,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES = {
    ProviderFeature.SEARCH,
    ProviderFeature.BROWSE,
    ProviderFeature.ARTIST_TOPTRACKS,
    ProviderFeature.ARTIST_ALBUMS,
    ProviderFeature.SIMILAR_TRACKS,
    ProviderFeature.RECOMMENDATIONS,
    # MA only calls library_add() for providers declaring *_EDIT; it's our download hook.
    ProviderFeature.LIBRARY_TRACKS_EDIT,
    ProviderFeature.LIBRARY_ALBUMS_EDIT,
    ProviderFeature.LIBRARY_PLAYLISTS_EDIT,
}


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return NewPipeProvider(mass, manifest, config, SUPPORTED_FEATURES)


class NewPipeProvider(MusicProvider):
    """Provider for the sources of the NewPipe project."""

    # yt-dlp issues several http requests per extraction: cap the rate at
    # which extractions start, playback still goes first through the
    # throttler's priority handling
    throttler: ThrottlerManager = ThrottlerManager(
        rate_limit=5,
        period=1,
        retry_attempts=3,
        initial_backoff=2,
    )

    ytdlp_sem: asyncio.Semaphore

    async def handle_async_init(self) -> None:
        """Set up the provider."""
        self.ytdlp_sem = asyncio.Semaphore(4)
        self._search_tasks: set[asyncio.Task[SearchResults]] = set()
        await self._install_packages()

    async def _install_packages(self) -> None:
        """
        Install frequently changing packages dynamically.

        yt-dlp is updated very frequently to keep up with YouTube and
        SoundCloud changes. Installing it dynamically on provider init
        ensures the provider always uses the latest version without
        requiring a Music Assistant server update.
        """
        for package_name in PACKAGES_TO_INSTALL:
            old_version = await get_package_version("yt-dlp")
            await install_package(package_name)
            new_version = await get_package_version("yt-dlp")
            if old_version != new_version:
                self.logger.info(
                    "Updated yt-dlp from %s to %s", old_version, new_version
                )
        # verify the yt-dlp package is usable
        try:
            await import_module_in_thread("yt_dlp")
        except ImportError as error:
            raise SetupFailedError(
                f"Package yt-dlp failed to install: {error}"
            ) from error

    @property
    def is_streaming_provider(self) -> bool:
        """Return True if the provider is a streaming provider."""
        return True

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return Config entries to configure this provider."""
        return (
            CONF_ENTRY_UNOFFICIAL_PROVIDER,
            ConfigEntry(
                key=CONF_DEFAULT_SERVICE,
                type=ConfigEntryType.STRING,
                default_value=SERVICE_YOUTUBE,
                options=[ConfigValueOption(value=service) for service in ALL_SERVICES],
            ),
            ConfigEntry(
                key=CONF_SEARCH_SERVICES,
                type=ConfigEntryType.STRING,
                multi_value=True,
                default_value=list(SEARCHABLE_SERVICES),
                options=[
                    ConfigValueOption(value=service) for service in SEARCHABLE_SERVICES
                ],
            ),
            ConfigEntry(
                key=CONF_PEERTUBE_INSTANCES,
                type=ConfigEntryType.STRING,
                multi_value=True,
                default_value=list(DEFAULT_PEERTUBE_INSTANCES),
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_DOWNLOAD_PATH,
                type=ConfigEntryType.STRING,
                default_value=DEFAULT_DOWNLOAD_PATH,
                description=(
                    "Folder to save downloads into when a track, album or "
                    "playlist is added to your library (a per-artist "
                    "subfolder is created under it). Point this at, or "
                    "inside, the folder your local filesystem provider "
                    "scans, so downloads join your library on its next "
                    "scan."
                ),
            ),
            ConfigEntry(
                key=CONF_DOWNLOAD_FORMAT,
                type=ConfigEntryType.STRING,
                default_value="best",
                options=[ConfigValueOption(value=fmt) for fmt in DOWNLOAD_FORMATS],
                description=(
                    "Audio format for downloads. 'best' keeps the source "
                    "codec (no re-encode); the others transcode to that "
                    "format."
                ),
                advanced=True,
            ),
        )

    async def search(
        self, search_query: str, media_types: list[MediaType], limit: int = 5
    ) -> SearchResults:
        """
        Perform search on the enabled sources.

        :param search_query: Search query.
        :param media_types: A list of media_types to include.
        :param limit: Number of items to return in the search (per type).
        """
        types = sorted({media_type.value for media_type in media_types})
        # YouTube needs one request per media type, so each one is a part of its own
        parts = [
            (service, part)
            for service in self._search_services()
            for part in ([[t] for t in types] if service == SERVICE_YOUTUBE else [types])
        ]
        if not parts:
            return SearchResults()
        # Music Assistant drops a search that takes too long: answer with the parts that are
        # ready. The others finish in the background, and their cache serves the next search.
        tasks = [
            asyncio.create_task(self._search_part_or_empty(service, search_query, part, limit))
            for service, part in parts
        ]
        self._search_tasks.update(tasks)
        for task in tasks:
            task.add_done_callback(self._search_tasks.discard)
        done, pending = await asyncio.wait(tasks, timeout=SEARCH_DEADLINE_SECONDS)
        if pending:
            self.logger.info(
                "Search %r: %d of %d parts were not ready in time",
                search_query,
                len(pending),
                len(tasks),
            )
        return _interleave_results([task.result() for task in tasks if task in done], limit)

    async def _search_part_or_empty(
        self, service: str, search_query: str, types: list[str], limit: int
    ) -> SearchResults:
        """Search one part; a failing one returns empty results, which are not cached."""
        try:
            return await self._search_part(service, search_query, types, limit)
        except (DownloadError, ClientError, InvalidDataError, TimeoutError) as error:
            self.logger.warning("Search on %s failed: %s", service, error)
            return SearchResults()

    @use_cache(600)
    async def _search_part(
        self, service: str, search_query: str, types: list[str], limit: int
    ) -> SearchResults:
        """Search one source for the given media types."""
        result = SearchResults()
        media_types = {MediaType(value) for value in types}
        if service == SERVICE_YOUTUBE:
            await self._search_youtube(result, search_query, media_types, limit)
        elif service == SERVICE_SOUNDCLOUD:
            await self._search_soundcloud(result, search_query, media_types, limit)
        elif service == SERVICE_PEERTUBE:
            await self._search_peertube(result, search_query, media_types, limit)
        return result

    async def browse(
        self, path: str
    ) -> Sequence[MediaItemType | ItemMapping | BrowseFolder]:
        """
        Browse this provider's items.

        :param path: The path to browse, (e.g. provider_id://artists).
        """
        path_parts = [] if "://" not in path else path.split("://")[1].split("/")
        subpath = path_parts[0] if path_parts else ""
        subsubpath = path_parts[1] if len(path_parts) > 1 else ""

        if not subpath:
            folders: list[MediaItemType | ItemMapping | BrowseFolder] = []
            for instance in self._peertube_instances():
                host = urlparse(instance).hostname or instance
                folders.append(
                    BrowseFolder(
                        item_id=f"peertube/{host}",
                        provider=self.domain,
                        path=f"{path}peertube/{host}",
                        name=f"PeerTube ({host})",
                    )
                )
            folders.append(
                BrowseFolder(
                    item_id=SERVICE_CCC,
                    provider=self.domain,
                    path=f"{path}{SERVICE_CCC}",
                    name="media.ccc.de",
                    translation_key="ccc_conferences",
                )
            )
            return folders

        if subpath == SERVICE_PEERTUBE and subsubpath:
            return await self._peertube_trending(f"https://{subsubpath}")

        if subpath == SERVICE_CCC:
            return await self._get_ccc_conferences()

        return []

    @use_cache(24 * 3600)
    async def get_track(self, prov_track_id: str) -> Track:
        """Get full track details by id."""
        service, raw_id = helpers.split_item_id(prov_track_id)
        try:
            raw = await helpers.extract(
                self, helpers.item_url(service, raw_id), YTDLP_FULL_OPTS
            )
        except DownloadError as error:
            raise helpers.translate_ytdlp_error(error, prov_track_id) from error
        if not raw or raw.get("_type") in ("playlist", "multi_video"):
            msg = f"{prov_track_id} is a listing, not a track"
            raise MediaNotFoundError(msg)
        return helpers.build_track(self.domain, self.instance_id, service, raw)

    @use_cache(24 * 3600)
    async def get_artist(self, prov_artist_id: str) -> Artist:
        """Get full artist details by id."""
        service, raw_id = helpers.split_item_id(prov_artist_id)
        if service == SERVICE_PEERTUBE:
            return await self._get_peertube_artist(service, raw_id)
        if service == SERVICE_CCC:
            # media.ccc.de recordings carry a creator credit, not an artist page
            return helpers.build_artist(
                self.domain, self.instance_id, service, raw_id, raw_id
            )
        try:
            raw = await helpers.extract(
                self, helpers.item_url(service, raw_id), YTDLP_FLAT_OPTS
            )
        except DownloadError as error:
            raise helpers.translate_ytdlp_error(error, prov_artist_id) from error
        name = str(raw.get("title") or raw.get("uploader") or raw.get("channel") or raw_id)
        if service == SERVICE_BANDCAMP:
            # the artist page is titled "Discography of <band>"
            name = name.removeprefix("Discography of ").strip() or raw_id
        if service == SERVICE_SOUNDCLOUD:
            # user pages are titled "<user> (<tab>)"
            name = _strip_soundcloud_tab_suffix(name) or raw_id
        return helpers.build_artist(
            self.domain,
            self.instance_id,
            service,
            raw_id,
            name,
            url=raw.get("webpage_url") or helpers.item_url(service, raw_id),
            thumbnails=raw.get("thumbnails"),
            description=raw.get("description"),
        )

    @use_cache(24 * 3600, allow_expired_cache=True)
    async def get_artist_toptracks(self, prov_artist_id: str) -> list[Track]:
        """Get a list of tracks for the given artist."""
        service, raw_id = helpers.split_item_id(prov_artist_id)
        if service == SERVICE_PEERTUBE:
            return await self._get_peertube_channel_videos(service, raw_id)
        if service in (SERVICE_BANDCAMP, SERVICE_CCC):
            # these sources expose no per-artist listing
            return []
        url = f"{helpers.item_url(service, raw_id)}/videos"
        try:
            raw = await helpers.extract(self, url, YTDLP_FLAT_OPTS)
        except DownloadError:
            # a channel without a videos tab, or a renamed permalink
            return []
        return self._build_entry_tracks(service, raw)

    @use_cache(24 * 3600, allow_expired_cache=True)
    async def get_artist_albums(self, prov_artist_id: str) -> list[Album]:
        """
        Get a list of albums for the given artist.

        YouTube channels have no albums: their playlists are returned instead,
        they are the only per-artist grouping the source exposes.
        """
        service, raw_id = helpers.split_item_id(prov_artist_id)
        if service != SERVICE_YOUTUBE:
            return []
        artist = await self.get_artist(prov_artist_id)
        url = f"https://www.youtube.com/channel/{raw_id}/playlists"
        try:
            raw = await helpers.extract(self, url, YTDLP_FLAT_OPTS)
        except DownloadError:
            return []
        albums: list[Album] = []
        for entry in (raw or {}).get("entries") or []:
            if not entry.get("id") or not entry.get("title"):
                continue
            item_id = helpers.make_item_id(SERVICE_YOUTUBE, str(entry["id"]))
            albums.append(
                Album(
                    item_id=item_id,
                    provider=self.domain,
                    name=str(entry["title"]),
                    artists=UniqueList([artist]),
                    album_type=AlbumType.ALBUM,
                    provider_mappings={
                        ProviderMapping(
                            item_id=item_id,
                            provider_domain=self.domain,
                            provider_instance=self.instance_id,
                            url=entry.get("url")
                            or f"https://www.youtube.com/playlist?list={entry['id']}",
                        )
                    },
                )
            )
        return albums

    @use_cache(24 * 3600)
    async def get_album(self, prov_album_id: str) -> Album:
        """Get full album details by id."""
        service, raw_id = helpers.split_item_id(prov_album_id)
        try:
            raw = await helpers.extract(
                self, helpers.item_url(service, raw_id), YTDLP_FLAT_OPTS
            )
        except DownloadError as error:
            raise helpers.translate_ytdlp_error(error, prov_album_id) from error
        name = str(raw.get("title") or raw_id)
        artist_name = str(raw.get("channel") or raw.get("uploader") or raw_id)
        artist = helpers.build_artist(
            self.domain,
            self.instance_id,
            service,
            str(raw.get("channel_id") or raw_id),
            artist_name,
            url=raw.get("channel_url") or raw.get("uploader_url"),
        )
        album = Album(
            item_id=prov_album_id,
            provider=self.domain,
            name=name,
            artists=UniqueList([artist]),
            album_type=AlbumType.ALBUM,
            provider_mappings={
                ProviderMapping(
                    item_id=prov_album_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    url=helpers.item_url(service, raw_id),
                )
            },
        )
        if images := helpers.build_images(
            self.instance_id, raw.get("thumbnails") or raw.get("thumbnail")
        ):
            album.metadata.images = images
        return album

    @use_cache(3600 * 3, allow_expired_cache=True)
    async def get_album_tracks(self, prov_album_id: str) -> list[Track]:
        """
        Get the tracks of an album.

        Albums here are YouTube channel playlists, so the tracks are the
        playlist's videos, numbered by their position.
        """
        service, raw_id = helpers.split_item_id(prov_album_id)
        try:
            raw = await helpers.extract(
                self, helpers.item_url(service, raw_id), YTDLP_FLAT_OPTS
            )
        except DownloadError as error:
            raise helpers.translate_ytdlp_error(error, prov_album_id) from error
        tracks = self._build_entry_tracks(service, raw)
        for number, track in enumerate(tracks, 1):
            track.track_number = number
        return tracks

    @use_cache(24 * 3600)
    async def get_playlist(self, prov_playlist_id: str) -> Playlist:
        """Get full playlist details by id."""
        service, raw_id = helpers.split_item_id(prov_playlist_id)
        if service == SERVICE_PEERTUBE:
            # PeerTube playlists are not discoverable through this provider
            raise MediaNotFoundError(f"PeerTube playlists are not supported")
        opts = (
            YTDLP_FULL_OPTS
            if service in (SERVICE_BANDCAMP, SERVICE_CCC)
            else YTDLP_FLAT_OPTS
        )
        url = helpers.item_url(service, raw_id)
        try:
            raw = await helpers.extract(self, url, opts)
        except DownloadError as error:
            raise helpers.translate_ytdlp_error(error, prov_playlist_id) from error
        playlist = Playlist(
            item_id=prov_playlist_id,
            provider=self.domain,
            name=str(raw.get("title") or raw_id),
            provider_mappings={
                ProviderMapping(
                    item_id=prov_playlist_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    url=url,
                )
            },
        )
        playlist.is_editable = False
        if description := raw.get("description"):
            playlist.metadata.description = description
        if images := helpers.build_images(
            self.instance_id, raw.get("thumbnails") or raw.get("thumbnail")
        ):
            playlist.metadata.images = images
        return playlist

    @use_cache(3600 * 3, allow_expired_cache=True)
    async def get_playlist_tracks(
        self, prov_playlist_id: str, page: int = 0
    ) -> list[Track]:
        """Get playlist tracks."""
        if page > 0:
            # these sources offer no paging for playlist listings
            return []
        service, raw_id = helpers.split_item_id(prov_playlist_id)
        if service == SERVICE_PEERTUBE:
            return []
        opts = (
            YTDLP_FULL_OPTS
            if service in (SERVICE_BANDCAMP, SERVICE_CCC)
            else YTDLP_FLAT_OPTS
        )
        try:
            raw = await helpers.extract(
                self, helpers.item_url(service, raw_id), opts
            )
        except DownloadError as error:
            raise helpers.translate_ytdlp_error(error, prov_playlist_id) from error
        return self._build_entry_tracks(service, raw)

    @use_cache(3600)
    async def get_similar_tracks(
        self, prov_track_id: str, limit: int = 25
    ) -> list[Track]:
        """Retrieve a dynamic list of tracks based on the provided item."""
        service, raw_id = helpers.split_item_id(prov_track_id)
        if service == SERVICE_YOUTUBE:
            return await self._get_yt_related_tracks(raw_id, limit)
        if service == SERVICE_SOUNDCLOUD:
            return await self._get_soundcloud_station(raw_id, limit)
        # the remaining sources expose no related-content endpoint
        return []

    async def get_recommendations(self) -> list[RecommendationFolder]:
        """Get this provider's available recommendation rows, without items."""
        folders: list[RecommendationFolder] = []
        for instance in self._peertube_instances():
            host = urlparse(instance).hostname or instance
            folders.append(
                RecommendationFolder(
                    name=f"Trending on {host}",
                    item_id=f"peertube_trending/{host}",
                    provider=self.instance_id,
                    icon="mdi-trending-up",
                )
            )
        return folders

    async def get_recommendation_items(
        self, item_id: str
    ) -> UniqueList[MediaItemType | ItemMapping | BrowseFolder]:
        """
        Get the items for a single recommendation row.

        :param item_id: The item_id of the row, as returned by get_recommendations.
        """
        if item_id.startswith("peertube_trending/"):
            host = item_id.split("/", 1)[1]
            return UniqueList(await self._peertube_trending(f"https://{host}"))
        return UniqueList()

    async def get_stream_details(
        self, item_id: str, media_type: MediaType
    ) -> StreamDetails:
        """Return the content details for the given track when it will be streamed."""
        if media_type != MediaType.TRACK:
            msg = f"Unsupported media type: {media_type}"
            raise UnplayableMediaError(msg)
        service, raw_id = helpers.split_item_id(item_id)
        info = await self._extract_stream(service, raw_id, item_id)
        url = (info or {}).get("url")
        if not url:
            msg = f"No stream URL available for {item_id}"
            raise UnplayableMediaError(msg)
        protocol = str(info.get("protocol") or "").lower()
        return StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            media_type=MediaType.TRACK,
            audio_format=helpers.build_audio_format(info),
            stream_type=(
                StreamType.HLS
                if "m3u8" in protocol or "hls" in protocol
                else StreamType.HTTP
            ),
            path=str(url),
            can_seek=True,
            allow_seek=True,
            expiration=(
                STREAM_EXPIRATION_SECONDS
                if service in (SERVICE_YOUTUBE, SERVICE_SOUNDCLOUD)
                else None
            ),
            size=info.get("filesize"),
        )

    async def _extract_stream(
        self, service: str, raw_id: str, item_id: str
    ) -> dict[str, Any] | None:
        """Extract the stream of an item, for YouTube one that it does not refuse."""
        url = helpers.item_url(service, raw_id)
        clients = YOUTUBE_CLIENT_ATTEMPTS if service == SERVICE_YOUTUBE else (None,)
        attempt = 0
        while attempt < len(clients):
            client = clients[attempt]
            attempt += 1
            try:
                info = await helpers.extract(
                    self, url, helpers.youtube_client_opts(YTDLP_STREAM_OPTS, client)
                )
            except DownloadError as error:
                if client is None:
                    raise helpers.translate_ytdlp_error(error, item_id) from error
                # this client does not offer the video: go on with the defaults
                attempt = len(clients) - 1
                continue
            if service != SERVICE_YOUTUBE or not (info or {}).get("url"):
                return info
            if not await helpers.is_refused(self, str(info["url"])):
                return info
            self.logger.info(
                "YouTube refused the stream of %s (attempt %d of %d)",
                item_id,
                attempt,
                len(clients),
            )
        msg = f"YouTube refused every stream address of {item_id}"
        raise UnplayableMediaError(msg)

    async def library_add(self, item: MediaItemType) -> bool:
        """
        Add item to the provider's library.

        Music Assistant calls this on "add to library" only because the
        provider declares the LIBRARY_*_EDIT features. It downloads the
        track's audio (or every track of an album or playlist) into the
        configured download folder, tagged with its metadata. A download
        failure is logged but never blocks adding the item to Music
        Assistant's own library (this always returns True).
        Artists are not downloaded: a channel can mean hundreds of videos.
        """
        if item.media_type == MediaType.TRACK:
            await self._download_tracks([item])  # type: ignore[list-item]
        elif item.media_type == MediaType.ALBUM:
            tracks = await self.get_album_tracks(item.item_id)
            await self._download_tracks(tracks, album_name=item.name)
        elif item.media_type == MediaType.PLAYLIST:
            tracks = await self.get_playlist_tracks(item.item_id)
            await self._download_tracks(tracks)
        return True

    async def library_remove(self, prov_item_id: str, media_type: MediaType) -> bool:
        """Remove item from the provider's library; downloaded files are kept."""
        return True

    async def _download_tracks(
        self, tracks: list[Track], album_name: str | None = None
    ) -> None:
        """Download each of the given tracks, logging failures as it goes."""
        if len(tracks) > MAX_DOWNLOAD_TRACKS:
            self.logger.warning(
                "Only downloading the first %d of %d tracks (safety cap)",
                MAX_DOWNLOAD_TRACKS,
                len(tracks),
            )
            tracks = tracks[:MAX_DOWNLOAD_TRACKS]
        download_path = (
            str(self.config.get_value(CONF_DOWNLOAD_PATH, DEFAULT_DOWNLOAD_PATH)).rstrip("/")
            or DEFAULT_DOWNLOAD_PATH
        )
        audio_format = str(self.config.get_value(CONF_DOWNLOAD_FORMAT, "best"))
        failed = 0
        for track in tracks:
            service, raw_id = helpers.split_item_id(track.item_id)
            try:
                path = await helpers.download_track(
                    self,
                    helpers.item_url(service, raw_id),
                    download_path,
                    audio_format,
                    track.name,
                    track.artist_str or "Unknown Artist",
                    album_name,
                    track.track_number or None,
                )
            except DownloadError as error:
                failed += 1
                self.logger.warning("Failed to download %s: %s", track.item_id, error)
                continue
            except OSError as error:
                self.logger.error(
                    "Cannot save downloads to %s, choose a writable folder in the settings "
                    "of this provider or mount it writable: %s",
                    download_path,
                    error,
                )
                return
            if path is None:
                failed += 1
                self.logger.warning("Download of %s produced no file", track.item_id)
        if failed:
            self.logger.warning(
                "%d of %d downloads failed, see above for details", failed, len(tracks)
            )

    def _search_services(self) -> list[str]:
        """Return the services the user enabled for search."""
        value = self.config.get_value(CONF_SEARCH_SERVICES, list(SEARCHABLE_SERVICES))
        if isinstance(value, list) and value:
            return [service for service in value if service in SEARCHABLE_SERVICES]
        return list(SEARCHABLE_SERVICES)

    def _peertube_instances(self) -> list[str]:
        """Return the configured PeerTube instances."""
        value = self.config.get_value(
            CONF_PEERTUBE_INSTANCES, list(DEFAULT_PEERTUBE_INSTANCES)
        )
        if isinstance(value, list) and value:
            return [str(instance).rstrip("/") for instance in value if str(instance).strip()]
        return list(DEFAULT_PEERTUBE_INSTANCES)

    def _limits_reached(
        self, result: SearchResults, media_types: set[MediaType], limit: int
    ) -> bool:
        """Return if every requested media type reached its result limit."""
        counts = {
            MediaType.TRACK: len(result.tracks),
            MediaType.ARTIST: len(result.artists),
            MediaType.PLAYLIST: len(result.playlists),
        }
        return all(counts[media_type] >= limit for media_type in media_types if media_type in counts)

    async def _search_youtube(
        self,
        result: SearchResults,
        search_query: str,
        media_types: set[MediaType],
        limit: int,
    ) -> None:
        """Search YouTube for matching items."""
        # ytsearch only ever returns videos, so playlists and channels come
        # from YouTube's own filtered search page, like in NewPipe
        if MediaType.PLAYLIST in media_types:
            await self._search_youtube_filtered(
                result, search_query, YT_SEARCH_FILTER_PLAYLISTS, limit
            )
        if MediaType.ARTIST in media_types:
            await self._search_youtube_filtered(
                result, search_query, YT_SEARCH_FILTER_CHANNELS, limit
            )
        if MediaType.TRACK not in media_types:
            return
        raw = await helpers.extract(
            self, f"ytsearch{limit * 3}:{search_query}", YTDLP_FLAT_OPTS
        )
        for entry in (raw or {}).get("entries") or []:
            if not entry.get("id") or not entry.get("title"):
                continue
            media_type = helpers.classify_youtube_entry(entry)
            if media_type == MediaType.TRACK and MediaType.TRACK in media_types:
                if len(result.tracks) < limit:
                    result.tracks.append(
                        helpers.build_track(
                            self.domain, self.instance_id, SERVICE_YOUTUBE, entry
                        )
                    )
            elif media_type == MediaType.ARTIST and MediaType.ARTIST in media_types:
                if len(result.artists) < limit:
                    result.artists.append(self._build_youtube_artist(entry))
            elif media_type == MediaType.PLAYLIST and MediaType.PLAYLIST in media_types:
                if len(result.playlists) < limit:
                    result.playlists.append(self._build_playlist_from_entry(SERVICE_YOUTUBE, entry))
            if self._limits_reached(result, media_types, limit):
                break

    async def _search_youtube_filtered(
        self,
        result: SearchResults,
        search_query: str,
        search_filter: str,
        limit: int,
    ) -> None:
        """Search YouTube's results page filtered to playlists or channels."""
        raw = await helpers.extract(
            self,
            helpers.youtube_search_url(search_query, search_filter),
            {**YTDLP_FLAT_OPTS, "playlistend": limit * 2},
        )
        self.logger.info(
            "YouTube filtered search %r (%s): %d raw entries",
            search_query,
            search_filter,
            len((raw or {}).get("entries") or []),
        )
        known = {playlist.item_id for playlist in result.playlists}
        known |= {artist.item_id for artist in result.artists}
        for entry in (raw or {}).get("entries") or []:
            if not entry.get("id") or not entry.get("title"):
                continue
            item_id = helpers.make_item_id(SERVICE_YOUTUBE, str(entry["id"]))
            if item_id in known:
                continue
            if search_filter == YT_SEARCH_FILTER_CHANNELS:
                if str(entry["id"]).startswith("UC") and len(result.artists) < limit:
                    result.artists.append(self._build_youtube_artist(entry))
                    known.add(item_id)
            elif len(result.playlists) < limit:
                result.playlists.append(
                    self._build_playlist_from_entry(SERVICE_YOUTUBE, entry)
                )
                known.add(item_id)

    async def _search_soundcloud(
        self,
        result: SearchResults,
        search_query: str,
        media_types: set[MediaType],
        limit: int,
    ) -> None:
        """Search SoundCloud for matching items."""
        raw = await helpers.extract(
            self, f"scsearch{limit * 2}:{search_query}", YTDLP_FLAT_OPTS
        )
        for entry in (raw or {}).get("entries") or []:
            if not entry.get("id") or not entry.get("title"):
                continue
            media_type = helpers.classify_soundcloud_entry(entry)
            if media_type == MediaType.TRACK and MediaType.TRACK in media_types:
                if len(result.tracks) < limit:
                    result.tracks.append(self._build_soundcloud_track(entry))
            elif media_type == MediaType.PLAYLIST and MediaType.PLAYLIST in media_types:
                if len(result.playlists) < limit:
                    result.playlists.append(self._build_playlist_from_entry(SERVICE_SOUNDCLOUD, entry))
            if self._limits_reached(result, media_types, limit):
                break

    async def _search_peertube(
        self,
        result: SearchResults,
        search_query: str,
        media_types: set[MediaType],
        limit: int,
    ) -> None:
        """Search PeerTube for matching videos."""
        if MediaType.TRACK not in media_types:
            return
        for instance in self._peertube_instances():
            host = urlparse(instance).hostname or ""
            try:
                data = await helpers.peertube_get(
                    self, instance, "search/videos", {"search": search_query, "limit": limit}
                )
            except ClientError as error:
                self.logger.debug("PeerTube search on %s failed: %s", instance, error)
                continue
            for video in data.get("data") or []:
                if len(result.tracks) >= limit:
                    break
                result.tracks.append(
                    helpers.build_track(
                        self.domain,
                        self.instance_id,
                        SERVICE_PEERTUBE,
                        helpers.peertube_video_info(host, video),
                    )
                )
            if len(result.tracks) >= limit:
                break

    def _build_youtube_artist(self, entry: dict[str, Any]) -> Artist:
        """Build an Artist from a flat YouTube search entry."""
        return helpers.build_artist(
            self.domain,
            self.instance_id,
            SERVICE_YOUTUBE,
            str(entry["id"]),
            str(entry["title"]),
            url=entry.get("url") or entry.get("channel_url"),
            thumbnails=entry.get("thumbnails"),
        )

    def _build_soundcloud_track(self, entry: dict[str, Any]) -> Track:
        """Build a Track from a flat SoundCloud search entry (keyed by permalink, else api id)."""
        return helpers.build_track(self.domain, self.instance_id, SERVICE_SOUNDCLOUD, entry)

    def _build_playlist_from_entry(self, service: str, entry: dict[str, Any]) -> Playlist:
        """Build a Playlist from a flat search entry."""
        raw_id = self._entry_raw_id(service, entry)
        item_id = helpers.make_item_id(service, raw_id)
        playlist = Playlist(
            item_id=item_id,
            provider=self.domain,
            name=str(entry["title"]),
            provider_mappings={
                ProviderMapping(
                    item_id=item_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    url=entry.get("url") or entry.get("webpage_url"),
                )
            },
        )
        playlist.is_editable = False
        playlist.owner = str(entry.get("channel") or entry.get("uploader") or "")
        if images := helpers.build_images(
            self.instance_id, entry.get("thumbnails") or entry.get("thumbnail")
        ):
            playlist.metadata.images = images
        return playlist

    def _entry_raw_id(self, service: str, entry: dict[str, Any]) -> str:
        """Return the raw id of a flat search entry on the given service."""
        if service == SERVICE_SOUNDCLOUD:
            path = helpers.soundcloud_path(entry)
            if not path:
                msg = "SoundCloud entry has no permalink"
                raise InvalidDataError(msg)
            return path
        return str(entry["id"])

    def _build_entry_tracks(self, service: str, raw: dict[str, Any] | None) -> list[Track]:
        """Build the tracks of a playlist listing from a yt-dlp extraction."""
        tracks: list[Track] = []
        for position, entry in enumerate((raw or {}).get("entries") or [], 1):
            if not entry.get("id") or not entry.get("title"):
                continue
            try:
                tracks.append(self._build_entry_track(service, entry, position))
            except InvalidDataError as error:
                self.logger.debug("Skipping unparseable listing entry: %s", error)
        return tracks

    def _build_entry_track(
        self, service: str, entry: dict[str, Any], position: int = 0
    ) -> Track:
        """Build a Track from a listing entry of the given service."""
        if service == SERVICE_SOUNDCLOUD:
            return self._build_soundcloud_track(entry)
        if service == SERVICE_BANDCAMP:
            # the entry's url is the audio stream, the track
            # page is in webpage_url
            path = helpers.bandcamp_path(
                str(entry.get("webpage_url") or entry.get("url") or "")
            )
            if not path:
                msg = "Bandcamp entry has no item url"
                raise InvalidDataError(msg)
            return helpers.build_track(
                self.domain, self.instance_id, service, entry, raw_id=path, position=position
            )
        if service == SERVICE_CCC:
            slug = str(entry.get("display_id") or "")
            if not slug:
                msg = "media.ccc.de entry has no recording slug"
                raise InvalidDataError(msg)
            return helpers.build_track(
                self.domain, self.instance_id, service, entry, raw_id=slug, position=position
            )
        return helpers.build_track(
            self.domain, self.instance_id, service, entry, position=position
        )

    async def _get_peertube_artist(self, service: str, raw_id: str) -> Artist:
        """Fetch a PeerTube video channel."""
        host, _, channel_name = raw_id.partition("/")
        if not host or not channel_name:
            msg = f"Invalid PeerTube channel id: {raw_id}"
            raise InvalidDataError(msg)
        data = await helpers.peertube_get(
            self, f"https://{host}", f"video-channels/{channel_name}", {"withAccount": "true"}
        )
        return helpers.build_artist(
            self.domain,
            self.instance_id,
            service,
            raw_id,
            str(data.get("displayName") or channel_name),
            url=f"https://{host}/video-channels/{channel_name}",
        )

    async def _get_peertube_channel_videos(
        self, service: str, raw_id: str
    ) -> list[Track]:
        """Fetch the videos of a PeerTube video channel."""
        host, _, channel_name = raw_id.partition("/")
        if not host or not channel_name:
            return []
        data = await helpers.peertube_get(
            self, f"https://{host}", f"video-channels/{channel_name}/videos", {"limit": LISTING_LIMIT}
        )
        return [
            helpers.build_track(
                self.domain,
                self.instance_id,
                service,
                helpers.peertube_video_info(host, video),
            )
            for video in data.get("data") or []
        ]

    async def _get_yt_related_tracks(self, video_id: str, limit: int) -> list[Track]:
        """Fetch the videos YouTube relates to the given video."""
        url = f"https://www.youtube.com/watch?v={video_id}"
        html = await self._fetch_html(url)
        tracks: list[Track] = []
        for item in helpers.parse_yt_related(html)[:limit]:
            entry = {
                "id": item["id"],
                "title": item["title"],
                "channel": item.get("channel"),
                "channel_url": item.get("channel_url"),
                "channel_id": _channel_id_from_url(item.get("channel_url")),
            }
            tracks.append(
                helpers.build_track(
                    self.domain, self.instance_id, SERVICE_YOUTUBE, entry
                )
            )
        return tracks

    async def _get_soundcloud_station(self, permalink_path: str, limit: int) -> list[Track]:
        """Fetch the SoundCloud track station of the given track."""
        url = f"https://soundcloud.com/stations/track/{permalink_path}"
        raw = await helpers.extract(self, url, YTDLP_FLAT_OPTS)
        return self._build_entry_tracks(SERVICE_SOUNDCLOUD, raw)[:limit]

    async def _peertube_trending(self, instance: str) -> list[ItemMapping]:
        """Fetch the trending videos of a PeerTube instance."""
        host = urlparse(instance).hostname or ""
        try:
            data = await helpers.peertube_get(
                self, instance, "videos/trending", {"limit": LISTING_LIMIT}
            )
        except ClientError as error:
            self.logger.debug("PeerTube trending on %s failed: %s", instance, error)
            return []
        items: list[ItemMapping] = []
        for video in data.get("data") or []:
            info = helpers.peertube_video_info(host, video)
            item_id = helpers.make_item_id(
                SERVICE_PEERTUBE, f"{host}/{video.get('uuid')}"
            )
            items.append(
                ItemMapping(
                    item_id=item_id,
                    name=str(info.get("title") or ""),
                    provider=self.domain,
                    media_type=MediaType.TRACK,
                    provider_mappings={
                        ProviderMapping(
                            item_id=item_id,
                            provider_domain=self.domain,
                            provider_instance=self.instance_id,
                            url=info.get("webpage_url"),
                        )
                    },
                )
            )
        return items

    async def _get_ccc_conferences(self) -> list[ItemMapping]:
        """Fetch the media.ccc.de conference archive."""
        html = await self._fetch_html("https://media.ccc.de/public/conferences/")
        items: list[ItemMapping] = []
        for acronym, title in helpers.parse_ccc_conferences(html):
            item_id = helpers.make_item_id(SERVICE_CCC, acronym)
            items.append(
                ItemMapping(
                    item_id=item_id,
                    name=title,
                    provider=self.domain,
                    media_type=MediaType.PLAYLIST,
                    provider_mappings={
                        ProviderMapping(
                            item_id=item_id,
                            provider_domain=self.domain,
                            provider_instance=self.instance_id,
                            url=f"https://media.ccc.de/c/{acronym}",
                        )
                    },
                )
            )
        return items

    async def _fetch_html(self, url: str) -> str:
        """Fetch a web page with the server's shared HTTP session."""
        async with self.throttler.acquire():
            async with self.mass.http_session.get(
                url, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                resp.raise_for_status()
                return await resp.text()


def _channel_id_from_url(channel_url: str | None) -> str | None:
    """Extract the channel id from a YouTube channel URL."""
    if not channel_url:
        return None
    parsed = urlparse(channel_url)
    if parsed.path.startswith("/channel/"):
        return parsed.path.removeprefix("/channel/").strip("/") or None
    return None


def _interleave_results(partials: list[SearchResults], limit: int) -> SearchResults:
    """Merge per-source results round-robin, keeping at most limit items per type."""
    merged = SearchResults()
    for attr in ("tracks", "artists", "playlists"):
        lists = [getattr(partial, attr) for partial in partials]
        out = getattr(merged, attr)
        for index in range(max((len(items) for items in lists), default=0)):
            for items in lists:
                if index < len(items) and len(out) < limit:
                    out.append(items[index])
    return merged


def _strip_soundcloud_tab_suffix(name: str) -> str:
    """Strip the tab suffix SoundCloud appends to user page titles."""
    for tab in ("All", "Tracks", "Sets", "Albums"):
        if name.endswith(f" ({tab})"):
            return name[: -len(f" ({tab})")]
    return name
