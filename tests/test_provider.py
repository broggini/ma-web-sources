"""Tests for the NewPipe provider."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from music_assistant_models.enums import ContentType, MediaType, StreamType
from music_assistant_models.errors import (
    MediaNotFoundError,
    SetupFailedError,
    UnplayableMediaError,
)
from music_assistant_models.media_items import BrowseFolder
from yt_dlp.utils import DownloadError

from music_assistant.constants import CONF_ENTRY_UNOFFICIAL_PROVIDER
from music_assistant.providers.newpipe import (
    SUPPORTED_FEATURES,
    NewPipeProvider,
    setup,
)
from music_assistant.providers.newpipe.constants import (
    PACKAGES_TO_INSTALL,
    SERVICE_PEERTUBE,
    SERVICE_SOUNDCLOUD,
    SERVICE_YOUTUBE,
    YT_SEARCH_FILTER_PLAYLISTS,
)

if TYPE_CHECKING:
    from music_assistant.providers.newpipe import NewPipeProvider as NewPipeProviderType

ALL_MEDIA_TYPES = [MediaType.ARTIST, MediaType.TRACK, MediaType.PLAYLIST]

# a flat YouTube search response as yt-dlp returns it
YT_SEARCH_RESULT = {
    "entries": [
        {
            "id": "dQw4w9WgXcQ",
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "title": "Rick Astley - Never Gonna Give You Up",
            "duration": 213,
            "channel_id": "UCuAXFkgsw1L7xaCfnd5JJOw",
            "channel": "Rick Astley",
            "channel_url": "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
            "thumbnails": [{"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"}],
        },
        {
            "id": "UCuAXFkgsw1L7xaCfnd5JJOw",
            "url": "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
            "title": "Rick Astley",
        },
        {
            "id": "PLBCF2DAC6FF7A5A09",
            "url": "https://www.youtube.com/playlist?list=PLBCF2DAC6FF7A5A09",
            "title": "80s Hits",
        },
    ]
}

# a flat SoundCloud search response as yt-dlp returns it
SC_SEARCH_RESULT = {
    "entries": [
        {
            "id": "417474360",
            "webpage_url": "https://soundcloud.com/nigeldelviero/chill-study-beats",
            "title": "Chill Study Beats",
            "duration": 7200.255,
            "uploader": "nigeldelviero",
            "uploader_id": "154582242",
            "uploader_url": "https://soundcloud.com/nigeldelviero",
        },
        {
            "id": "1783585152",
            "webpage_url": "https://soundcloud.com/officialsundial/sets/rollercoaster",
            "title": "rollercoaster",
        },
    ]
}


async def _search(
    provider: NewPipeProvider, extract_result: dict[str, Any] | None, service: str
) -> Any:
    """Run a search on one service against the given extraction result."""

    async def _extract(_provider: Any, url: str, *_args: Any) -> dict[str, Any] | None:
        # like YouTube: ytsearch returns videos, the filtered pages only one kind
        if extract_result is None or service != SERVICE_YOUTUBE:
            return extract_result
        entries = extract_result["entries"]
        if "/results?" not in url:
            return {"entries": [e for e in entries if "duration" in e]}
        prefix = "PL" if YT_SEARCH_FILTER_PLAYLISTS in url else "UC"
        return {"entries": [e for e in entries if e["id"].startswith(prefix)]}

    provider.config.get_value.side_effect = lambda key, default=None: (
        [service]
        if key == "search_services"
        else default
    )
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        side_effect=_extract,
    ):
        search = NewPipeProvider.search  # type: ignore[attr-defined]
        return await search(provider, "query", ALL_MEDIA_TYPES, 10)


async def test_setup_returns_provider() -> None:
    """The setup function creates a NewPipeProvider instance."""
    mass = Mock()
    manifest = Mock()
    manifest.domain = "newpipe"
    config = Mock()
    config.get_value.return_value = "GLOBAL"
    instance = await setup(mass, manifest, config)
    assert isinstance(instance, NewPipeProvider)


async def test_supported_features(provider: NewPipeProvider) -> None:
    """The provider declares the features it implements."""
    assert provider.supported_features == SUPPORTED_FEATURES
    assert provider.is_streaming_provider


async def test_config_entries(provider: NewPipeProvider) -> None:
    """The provider warns about its unofficial nature and offers its options."""
    entries = await provider.get_config_entries()
    keys = [entry.key for entry in entries]
    assert CONF_ENTRY_UNOFFICIAL_PROVIDER.key in keys
    assert "default_service" in keys
    assert "search_services" in keys
    assert "peertube_instances" in keys


async def test_install_packages(provider: NewPipeProvider) -> None:
    """The provider dynamically installs yt-dlp on init."""
    with (
        patch(
            "music_assistant.providers.newpipe.install_package",
            new_callable=AsyncMock,
        ) as mock_install,
        patch(
            "music_assistant.providers.newpipe.get_package_version",
            new_callable=AsyncMock,
            return_value="2025.1.1",
        ),
        patch(
            "music_assistant.providers.newpipe.import_module_in_thread",
            new_callable=AsyncMock,
        ) as mock_import,
    ):
        await provider._install_packages()

    assert mock_install.call_count == len(PACKAGES_TO_INSTALL)
    mock_install.assert_called_with("yt-dlp[default]")
    mock_import.assert_called_once_with("yt_dlp")


async def test_install_packages_fails_hard(
    provider: NewPipeProvider,
) -> None:
    """A failed yt-dlp installation raises a setup error."""
    with (
        patch(
            "music_assistant.providers.newpipe.install_package",
            new_callable=AsyncMock,
        ),
        patch(
            "music_assistant.providers.newpipe.get_package_version",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "music_assistant.providers.newpipe.import_module_in_thread",
            new_callable=AsyncMock,
            side_effect=ImportError("no module named yt_dlp"),
        ),
    ):
        with pytest.raises(SetupFailedError):
            await provider._install_packages()


async def test_search_merges_youtube_results(
    provider: NewPipeProvider,
) -> None:
    """YouTube search results are parsed into tracks, artists and playlists."""
    result = await _search(provider, YT_SEARCH_RESULT, SERVICE_YOUTUBE)
    assert [track.item_id for track in result.tracks] == ["youtube:dQw4w9WgXcQ"]
    assert [artist.item_id for artist in result.artists] == [
        "youtube:UCuAXFkgsw1L7xaCfnd5JJOw"
    ]
    assert [playlist.item_id for playlist in result.playlists] == [
        "youtube:PLBCF2DAC6FF7A5A09"
    ]


async def test_search_merges_soundcloud_results(
    provider: NewPipeProvider,
) -> None:
    """SoundCloud search results are keyed by their permalinks."""
    result = await _search(provider, SC_SEARCH_RESULT, SERVICE_SOUNDCLOUD)
    assert [track.item_id for track in result.tracks] == [
        "soundcloud:nigeldelviero/chill-study-beats"
    ]
    assert [playlist.item_id for playlist in result.playlists] == [
        "soundcloud:officialsundial/sets/rollercoaster"
    ]


async def test_search_ignores_failing_service(
    provider: NewPipeProvider,
) -> None:
    """A service that fails to extract does not discard the other results."""

    async def _extract(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # services are searched concurrently, so answer by query, not by call order
        if "scsearch" in f"{args}{kwargs}":
            return SC_SEARCH_RESULT
        raise DownloadError("blocked")

    provider.config.get_value.side_effect = lambda key, default=None: (
        [SERVICE_YOUTUBE, SERVICE_SOUNDCLOUD]
        if key == "search_services"
        else default
    )
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        side_effect=_extract,
    ):
        search = NewPipeProvider.search  # type: ignore[attr-defined]
        result = await search(provider, "query", ALL_MEDIA_TYPES, 10)

    # YouTube failed, but the SoundCloud results still come through
    assert [track.item_id for track in result.tracks] == [
        "soundcloud:nigeldelviero/chill-study-beats"
    ]


async def test_search_without_extract_result(
    provider: NewPipeProvider,
) -> None:
    """A search that yields no results returns an empty result set."""
    result = await _search(provider, None, SERVICE_YOUTUBE)
    assert result.tracks == []
    assert result.artists == []
    assert result.playlists == []


async def test_get_track(provider: NewPipeProvider) -> None:
    """A full track extraction builds the track with its stream metadata."""
    full_info = {
        "id": "dQw4w9WgXcQ",
        "title": "Rick Astley - Never Gonna Give You Up",
        "duration": 213,
        "channel_id": "UCuAXFkgsw1L7xaCfnd5JJOw",
        "channel": "Rick Astley",
        "channel_url": "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
        "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "thumbnails": [{"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"}],
    }
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value=full_info,
    ):
        get_track = NewPipeProvider.get_track.__wrapped__  # type: ignore[attr-defined]
        track = await get_track(provider, "youtube:dQw4w9WgXcQ")

    assert track.item_id == "youtube:dQw4w9WgXcQ"
    assert track.duration == 213
    assert track.artists[0].name == "Rick Astley"


async def test_get_track_rejects_listing(provider: NewPipeProvider) -> None:
    """A playlist extraction is not a track."""
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value={"_type": "playlist", "entries": []},
    ):
        get_track = NewPipeProvider.get_track.__wrapped__  # type: ignore[attr-defined]
        with pytest.raises(MediaNotFoundError):
            await get_track(provider, "youtube:PLBCF2DAC6FF7A5A09")


async def test_get_track_translates_extraction_error(
    provider: NewPipeProvider,
) -> None:
    """An extraction failure surfaces as a Music Assistant error."""
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        side_effect=DownloadError("ERROR: video does not exist"),
    ):
        get_track = NewPipeProvider.get_track.__wrapped__  # type: ignore[attr-defined]
        with pytest.raises(MediaNotFoundError):
            await get_track(provider, "youtube:unknown")


@pytest.fixture(autouse=True)
def accepted_streams() -> Any:
    """No test asks YouTube whether it accepts a stream address."""
    with patch(
        "music_assistant.providers.newpipe.helpers.is_refused",
        new_callable=AsyncMock,
        return_value=False,
    ) as mock:
        yield mock


def _client(opts: dict[str, Any]) -> str | None:
    """Return the YouTube client these yt-dlp options ask for."""
    clients = opts.get("extractor_args", {}).get("youtube", {}).get("player_client")
    return clients[0] if clients else None


async def test_refused_stream_is_fetched_again(
    provider: NewPipeProvider, accepted_streams: AsyncMock
) -> None:
    """An address that YouTube refuses is replaced by a new one."""
    accepted_streams.side_effect = [True, False]
    infos = [{"url": f"https://x.googlevideo.com/{n}", "ext": "webm"} for n in (1, 2)]
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        side_effect=infos,
    ):
        details = await provider.get_stream_details("youtube:abc", MediaType.TRACK)
    assert details.path == "https://x.googlevideo.com/2"


async def test_stream_refused_every_time(
    provider: NewPipeProvider, accepted_streams: AsyncMock
) -> None:
    """The attempts are limited."""
    accepted_streams.return_value = True
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value={"url": "https://x.googlevideo.com/1", "ext": "webm"},
    ) as extract:
        with pytest.raises(UnplayableMediaError):
            await provider.get_stream_details("youtube:abc", MediaType.TRACK)
    assert extract.call_count == 4


async def test_stream_falls_back_to_default_clients(provider: NewPipeProvider) -> None:
    """A video the fast client does not offer is asked for once more with the defaults."""
    seen = []

    async def _extract(_provider: Any, _url: str, opts: dict[str, Any]) -> dict[str, Any]:
        seen.append(_client(opts))
        if seen[-1]:
            raise DownloadError("not available")
        return {"url": "https://x.googlevideo.com/1", "ext": "webm"}

    with patch("music_assistant.providers.newpipe.helpers.extract", _extract):
        await provider.get_stream_details("youtube:abc", MediaType.TRACK)
    assert seen == ["visionos", None]


async def test_download_to_read_only_folder(provider: NewPipeProvider) -> None:
    """A folder that cannot be written to is reported once, not once per track."""
    provider.logger = Mock()
    track = Mock(item_id="youtube:abc", artist_str="Artist", track_number=None)
    with patch(
        "music_assistant.providers.newpipe.helpers.download_track",
        new_callable=AsyncMock,
        side_effect=OSError(30, "Read-only file system"),
    ) as download:
        await provider._download_tracks([track, track])
    assert download.call_count == 1
    provider.logger.error.assert_called_once()


async def test_search_answers_before_the_slowest_source(provider: NewPipeProvider) -> None:
    """A slow source neither delays nor empties the results of the others."""
    provider.config.get_value.side_effect = lambda key, default=None: (
        [SERVICE_YOUTUBE, SERVICE_SOUNDCLOUD] if key == "search_services" else default
    )
    release = asyncio.Event()

    async def _extract(_provider: Any, url: str, *_args: Any) -> dict[str, Any]:
        if "scsearch" in url:
            return SC_SEARCH_RESULT
        await release.wait()
        return {"entries": []}

    with (
        patch("music_assistant.providers.newpipe.helpers.extract", _extract),
        patch("music_assistant.providers.newpipe.SEARCH_DEADLINE_SECONDS", 0.1),
    ):
        result = await provider.search("query", ALL_MEDIA_TYPES, 10)
        assert [track.item_id for track in result.tracks] == [
            "soundcloud:nigeldelviero/chill-study-beats"
        ]
        # the slow parts go on in the background
        assert len(provider._search_tasks) == 3
        release.set()
        await asyncio.gather(*provider._search_tasks)


async def test_get_stream_details(provider: NewPipeProvider) -> None:
    """A YouTube track streams over HTTP with a renewing URL."""
    stream_info = {
        "id": "dQw4w9WgXcQ",
        "url": "https://rr1---sn-xyz.googlevideo.com/videoplayback?sig=abc",
        "ext": "webm",
        "acodec": "opus",
        "asr": 48000,
        "abr": 128.5,
        "protocol": "https",
        "filesize": 3400000,
    }
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value=stream_info,
    ):
        get_stream_details = (
            NewPipeProvider.get_stream_details  # type: ignore[attr-defined]
        )
        details = await get_stream_details(
            provider, "youtube:dQw4w9WgXcQ", MediaType.TRACK
        )

    assert details.item_id == "youtube:dQw4w9WgXcQ"
    assert details.stream_type == StreamType.HTTP
    assert details.path == stream_info["url"]
    assert details.can_seek
    assert details.expiration is not None
    assert details.audio_format.content_type == ContentType.OPUS


async def test_get_stream_details_hls(provider: NewPipeProvider) -> None:
    """An HLS stream is reported as such."""
    stream_info = {
        "id": "1",
        "url": "https://cf-hls-media.sndcdn.com/playlist.m3u8",
        "ext": "mp3",
        "protocol": "m3u8",
    }
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value=stream_info,
    ):
        get_stream_details = (
            NewPipeProvider.get_stream_details  # type: ignore[attr-defined]
        )
        details = await get_stream_details(
            provider, "soundcloud:artist/track", MediaType.TRACK
        )

    assert details.stream_type == StreamType.HLS


async def test_get_stream_details_rejects_non_tracks(
    provider: NewPipeProvider,
) -> None:
    """Only tracks can be streamed."""
    with pytest.raises(UnplayableMediaError):
        get_stream_details = (
            NewPipeProvider.get_stream_details  # type: ignore[attr-defined]
        )
        await get_stream_details(provider, "youtube:abc", MediaType.ALBUM)


async def test_browse_root(provider: NewPipeProvider) -> None:
    """The browse root lists the PeerTube instances and the CCC archive."""
    browse = NewPipeProvider.browse  # type: ignore[attr-defined]
    folders = await browse(provider, "newpipe://")

    peertube_folders = [
        folder for folder in folders if isinstance(folder, BrowseFolder)
        and folder.item_id.startswith("peertube/")
    ]
    assert len(peertube_folders) == len(provider._peertube_instances())
    ccc = [
        folder for folder in folders if isinstance(folder, BrowseFolder)
        and folder.item_id == "ccc"
    ]
    assert len(ccc) == 1


async def test_get_similar_tracks_unsupported_service(
    provider: NewPipeProvider,
) -> None:
    """Sources without a related-content endpoint return no similar tracks."""
    get_similar = NewPipeProvider.get_similar_tracks.__wrapped__  # type: ignore[attr-defined]
    assert await get_similar(provider, "ccc:39c3-sos-fafo", 5) == []


async def test_get_playlist_tracks_paging(provider: NewPipeProvider) -> None:
    """Paged requests return no tracks, these listings do not page."""
    get_tracks = NewPipeProvider.get_playlist_tracks.__wrapped__  # type: ignore[attr-defined]
    assert await get_tracks(provider, "youtube:PLBCF2DAC6FF7A5A09", page=1) == []


async def test_get_artist_toptracks_unsupported_service(
    provider: NewPipeProvider,
) -> None:
    """Bandcamp and CCC expose no per-artist listing."""
    get_toptracks = (
        NewPipeProvider.get_artist_toptracks.__wrapped__  # type: ignore[attr-defined]
    )
    assert await get_toptracks(provider, "bandcamp:caribou") == []
    assert await get_toptracks(provider, "ccc:39c3-sos-fafo") == []


async def test_get_artist_albums_non_youtube(provider: NewPipeProvider) -> None:
    """Only YouTube channels offer a per-artist grouping."""
    get_albums = NewPipeProvider.get_artist_albums.__wrapped__  # type: ignore[attr-defined]
    assert await get_albums(provider, "soundcloud:some-artist") == []


async def test_get_artist_toptracks_youtube(provider: NewPipeProvider) -> None:
    """A channel's videos tab lists its tracks."""
    entries = {
        "entries": [
            {
                "id": "dQw4w9WgXcQ",
                "title": "Rick Astley - Never Gonna Give You Up",
                "duration": 213,
                "channel_id": "UCuAXFkgsw1L7xaCfnd5JJOw",
                "channel": "Rick Astley",
                "channel_url": "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
            }
        ]
    }
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value=entries,
    ):
        get_toptracks = (
            NewPipeProvider.get_artist_toptracks.__wrapped__  # type: ignore[attr-defined]
        )
        tracks = await get_toptracks(provider, "youtube:UCuAXFkgsw1L7xaCfnd5JJOw")

    assert [track.item_id for track in tracks] == ["youtube:dQw4w9WgXcQ"]


async def test_get_playlist_tracks_soundcloud(provider: NewPipeProvider) -> None:
    """SoundCloud set entries build tracks keyed by their permalinks."""
    entries = {
        "entries": [
            {
                "id": "286017854",
                "webpage_url": "https://soundcloud.com/officialsundial/your-text",
                "title": "your text",
                "duration": 197,
                "uploader": "sundial",
                "uploader_url": "https://soundcloud.com/officialsundial",
            }
        ]
    }
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value=entries,
    ):
        get_tracks = (
            NewPipeProvider.get_playlist_tracks.__wrapped__  # type: ignore[attr-defined]
        )
        tracks = await get_tracks(provider, "soundcloud:officialsundial/sets/rollercoaster")

    assert [track.item_id for track in tracks] == [
        "soundcloud:officialsundial/your-text"
    ]


async def test_get_playlist_tracks_ccc(provider: NewPipeProvider) -> None:
    """CCC conference entries build tracks keyed by their recording slug."""
    entries = {
        "entries": [
            {
                "id": "16339",
                "display_id": "39c3-sos-fafo",
                "title": "FAFO: How we stopped worrying",
                "creator": "q3k",
                "description": "A talk about electron microscopes",
            }
        ]
    }
    with patch(
        "music_assistant.providers.newpipe.helpers.extract",
        new_callable=AsyncMock,
        return_value=entries,
    ):
        get_tracks = (
            NewPipeProvider.get_playlist_tracks.__wrapped__  # type: ignore[attr-defined]
        )
        tracks = await get_tracks(provider, "ccc:39c3")

    assert [track.item_id for track in tracks] == ["ccc:39c3-sos-fafo"]
    assert tracks[0].artists[0].name == "q3k"


async def test_peertube_search(provider: NewPipeProvider) -> None:
    """PeerTube search queries the configured instances' APIs."""
    video = {
        "uuid": "8a2f0d1e",
        "name": "Test Video",
        "duration": 64,
        "videoChannel": {"name": "channel-1", "displayName": "Channel One"},
        "account": {"name": "user"},
    }
    with patch(
        "music_assistant.providers.newpipe.helpers.peertube_get",
        new_callable=AsyncMock,
        return_value={"data": [video]},
    ) as mock_get:
        search = NewPipeProvider.search  # type: ignore[attr-defined]
        provider.config.get_value.side_effect = lambda key, default=None: (
            [SERVICE_PEERTUBE] if key == "search_services" else default
        )
        result = await search(provider, "query", [MediaType.TRACK], 5)

    assert mock_get.call_count == len(provider._peertube_instances())
    assert [track.item_id for track in result.tracks][0].startswith("peertube:")


async def test_get_recommendation_items_unknown_row(
    provider: NewPipeProvider,
) -> None:
    """An unknown recommendation row yields no items."""
    get_items = (
        NewPipeProvider.get_recommendation_items  # type: ignore[attr-defined]
    )
    assert list(await get_items(provider, "unknown/row")) == []


async def test_get_recommendations(provider: NewPipeProvider) -> None:
    """One recommendation row is offered per configured PeerTube instance."""
    get_recommendations = (
        NewPipeProvider.get_recommendations  # type: ignore[attr-defined]
    )
    folders = await get_recommendations(provider)
    assert len(folders) == len(provider._peertube_instances())
    assert all(folder.item_id.startswith("peertube_trending/") for folder in folders)
