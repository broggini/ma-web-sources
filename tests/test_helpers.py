"""Unit tests for the NewPipe provider helpers."""

from __future__ import annotations

import json

import pytest
from music_assistant_models.enums import ContentType, MediaType
from music_assistant_models.errors import (
    InvalidDataError,
    MediaNotFoundError,
    UnplayableMediaError,
)
from yt_dlp.utils import DownloadError

from music_assistant.providers.newpipe import helpers

# a flat YouTube search entry as returned by yt-dlp
YT_VIDEO_ENTRY = {
    "id": "dQw4w9WgXcQ",
    "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "title": "Rick Astley - Never Gonna Give You Up",
    "duration": 213,
    "channel_id": "UCuAXFkgsw1L7xaCfnd5JJOw",
    "channel": "Rick Astley",
    "channel_url": "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
    "thumbnails": [{"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"}],
}

YT_CHANNEL_ENTRY = {
    "id": "UCuAXFkgsw1L7xaCfnd5JJOw",
    "url": "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
    "title": "Rick Astley",
}

YT_PLAYLIST_ENTRY = {
    "id": "PLBCF2DAC6FF7A5A09",
    "url": "https://www.youtube.com/playlist?list=PLBCF2DAC6FF7A5A09",
    "title": "80s Hits",
}

YT_LIVE_ENTRY = {
    "id": "live123456789",
    "url": "https://www.youtube.com/watch?v=live123456789",
    "title": "Live Radio",
    "duration": None,
    "live_status": "is_live",
}

SC_TRACK_ENTRY = {
    "id": "417474360",
    "webpage_url": "https://soundcloud.com/nigeldelviero/chill-study-beats",
    "title": "Chill Study Beats",
    "duration": 7200.255,
    "uploader": "nigeldelviero",
    "uploader_id": "154582242",
    "uploader_url": "https://soundcloud.com/nigeldelviero",
    "thumbnails": [{"url": "https://i1.sndcdn.com/artworks-00032-large.jpg"}],
}

SC_SET_ENTRY = {
    "id": "1783585152",
    "webpage_url": "https://soundcloud.com/officialsundial/sets/rollercoaster",
    "title": "rollercoaster",
}


class TestItemIdHelpers:
    """Tests for item id and url handling."""

    def test_split_item_id(self) -> None:
        """A provider item id splits into service and raw id."""
        assert helpers.split_item_id("youtube:dQw4w9WgXcQ") == (
            "youtube",
            "dQw4w9WgXcQ",
        )

    @pytest.mark.parametrize(
        "item_id", ["", "youtube:", ":dQw4w9WgXcQ", "nolabel"]
    )
    def test_split_item_id_rejects_malformed(self, item_id: str) -> None:
        """Item ids without a service prefix are rejected."""
        with pytest.raises(InvalidDataError):
            helpers.split_item_id(item_id)

    def test_make_item_id(self) -> None:
        """Service and raw id combine into a provider item id."""
        assert helpers.make_item_id("ccc", "39c3-sos-fafo") == "ccc:39c3-sos-fafo"

    @pytest.mark.parametrize(
        ("service", "raw_id", "url"),
        [
            (
                "youtube",
                "dQw4w9WgXcQ",
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            ),
            (
                "youtube",
                "UCuAXFkgsw1L7xaCfnd5JJOw",
                "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
            ),
            (
                "youtube",
                "PLBCF2DAC6FF7A5A09",
                "https://www.youtube.com/playlist?list=PLBCF2DAC6FF7A5A09",
            ),
            (
                "soundcloud",
                "nigeldelviero/chill-study-beats",
                "https://soundcloud.com/nigeldelviero/chill-study-beats",
            ),
            (
                "soundcloud",
                "tracks/417474360",
                "https://api.soundcloud.com/tracks/417474360",
            ),
            (
                "bandcamp",
                "caribou/track/sister",
                "https://caribou.bandcamp.com/track/sister",
            ),
            (
                "peertube",
                "peertube.cpy.re/8a2f0d1e",
                "https://peertube.cpy.re/videos/watch/8a2f0d1e",
            ),
            ("ccc", "39c3-sos-fafo", "https://media.ccc.de/v/39c3-sos-fafo"),
        ],
    )
    def test_item_url(self, service: str, raw_id: str, url: str) -> None:
        """The canonical url of an item is rebuilt from its raw id."""
        assert helpers.item_url(service, raw_id) == url

    def test_item_url_rejects_unknown_service(self) -> None:
        """Unknown services are rejected."""
        with pytest.raises(InvalidDataError):
            helpers.item_url("spotify", "abc")


class TestClassification:
    """Tests for search entry classification."""

    def test_youtube_video(self) -> None:
        """A YouTube entry with a duration is a track."""
        assert helpers.classify_youtube_entry(YT_VIDEO_ENTRY) == MediaType.TRACK

    def test_youtube_live_stream(self) -> None:
        """A YouTube live stream is a track despite having no duration."""
        assert helpers.classify_youtube_entry(YT_LIVE_ENTRY) == MediaType.TRACK

    def test_youtube_channel(self) -> None:
        """A YouTube entry with a UC id and no duration is an artist."""
        assert helpers.classify_youtube_entry(YT_CHANNEL_ENTRY) == MediaType.ARTIST

    def test_youtube_playlist(self) -> None:
        """A YouTube entry with a playlist id is a playlist."""
        assert helpers.classify_youtube_entry(YT_PLAYLIST_ENTRY) == MediaType.PLAYLIST

    def test_soundcloud_track(self) -> None:
        """A SoundCloud entry without /sets/ in its url is a track."""
        assert helpers.classify_soundcloud_entry(SC_TRACK_ENTRY) == MediaType.TRACK

    def test_soundcloud_set(self) -> None:
        """A SoundCloud entry with /sets/ in its url is a playlist."""
        assert helpers.classify_soundcloud_entry(SC_SET_ENTRY) == MediaType.PLAYLIST

    def test_soundcloud_path(self) -> None:
        """The permalink path is read from a SoundCloud entry."""
        assert helpers.soundcloud_path(SC_TRACK_ENTRY) == (
            "nigeldelviero/chill-study-beats"
        )

    def test_soundcloud_path_rejects_foreign_domain(self) -> None:
        """Urls of other domains carry no SoundCloud permalink."""
        assert (
            helpers.soundcloud_path({"webpage_url": "https://example.com/x/y"})
            is None
        )

    def test_bandcamp_path(self) -> None:
        """The item path is read from a Bandcamp url."""
        assert helpers.bandcamp_path(
            "https://caribou.bandcamp.com/track/sister"
        ) == "caribou/track/sister"

    def test_bandcamp_path_rejects_foreign_domain(self) -> None:
        """Urls of other domains carry no Bandcamp item path."""
        assert helpers.bandcamp_path("https://example.com/track/x") is None


class TestContentTypes:
    """Tests for audio format mapping."""

    @pytest.mark.parametrize(
        ("ext", "acodec", "content_type"),
        [
            ("webm", "opus", ContentType.OPUS),
            ("webm", "vorbis", ContentType.VORBIS),
            ("webm", None, ContentType.OPUS),
            ("m4a", "mp4a.40.2", ContentType.M4A),
            ("mp3", None, ContentType.MPEG),
            ("ogg", "opus", ContentType.OGG),
            ("flac", None, ContentType.FLAC),
            ("unknown-container", None, ContentType.UNKNOWN),
        ],
    )
    def test_map_content_type(
        self, ext: str, acodec: str | None, content_type: ContentType
    ) -> None:
        """Container and codec map to the Music Assistant content type."""
        assert helpers.map_content_type(ext, acodec) == content_type

    def test_build_audio_format(self) -> None:
        """Stream info builds an audio format with the rate and bitrate."""
        audio_format = helpers.build_audio_format(
            {"ext": "webm", "acodec": "opus", "asr": 48000, "abr": 128.5}
        )
        assert audio_format.content_type == ContentType.OPUS
        assert audio_format.sample_rate == 48000
        assert audio_format.bit_rate == 128

    def test_build_audio_format_without_bitrate(self) -> None:
        """A missing bitrate is left out instead of failing."""
        audio_format = helpers.build_audio_format({"ext": "mp3"})
        assert audio_format.bit_rate is None


class TestModelBuilders:
    """Tests for the Music Assistant model builders."""

    def test_build_track_from_youtube_entry(self) -> None:
        """A flat YouTube entry builds a track with its channel as artist."""
        track = helpers.build_track("newpipe", "newpipe--test", "youtube", YT_VIDEO_ENTRY)
        assert track.item_id == "youtube:dQw4w9WgXcQ"
        assert track.name == "Rick Astley - Never Gonna Give You Up"
        assert track.duration == 213
        assert len(track.artists) == 1
        assert track.artists[0].item_id == "youtube:UCuAXFkgsw1L7xaCfnd5JJOw"
        assert track.artists[0].name == "Rick Astley"
        assert next(iter(track.provider_mappings)).url == YT_VIDEO_ENTRY["url"]
        assert track.metadata.images
        assert track.metadata.images[0].path == YT_VIDEO_ENTRY["thumbnails"][0]["url"]

    def test_build_track_from_soundcloud_entry(self) -> None:
        """A SoundCloud entry builds a track keyed by its permalink."""
        track = helpers.build_track(
            "newpipe",
            "newpipe--test",
            "soundcloud",
            SC_TRACK_ENTRY,
            raw_id="nigeldelviero/chill-study-beats",
        )
        assert track.item_id == "soundcloud:nigeldelviero/chill-study-beats"
        assert track.duration == 7200
        assert len(track.artists) == 1
        assert track.artists[0].item_id == "soundcloud:nigeldelviero"
        assert track.artists[0].name == "nigeldelviero"

    def test_build_track_soundcloud_defaults_to_permalink(self) -> None:
        """Without a raw id, a full SoundCloud info dict is keyed by its permalink, not its numeric id."""
        track = helpers.build_track("newpipe", "newpipe--test", "soundcloud", SC_TRACK_ENTRY)
        assert track.item_id == "soundcloud:nigeldelviero/chill-study-beats"

    def test_build_track_soundcloud_falls_back_to_api_track_id(self) -> None:
        """A SoundCloud entry with only an api url is keyed by tracks/<id>, which item_url resolves."""
        entry = {
            "id": "417474360",
            "url": "https://api.soundcloud.com/tracks/417474360",
            "title": "Chill Study Beats",
        }
        track = helpers.build_track("newpipe", "newpipe--test", "soundcloud", entry)
        assert track.item_id == "soundcloud:tracks/417474360"
        assert helpers.item_url("soundcloud", "tracks/417474360") == entry["url"]

    def test_build_track_parses_stringified_genres(self) -> None:
        """SoundCloud's stringified genre lists parse into a genre set."""
        track = helpers.build_track(
            "newpipe",
            "newpipe--test",
            "soundcloud",
            {**SC_TRACK_ENTRY, "genres": "['Hip-hop & Rap']"},
        )
        assert track.metadata.genres == {"Hip-hop & Rap"}

    def test_build_track_without_artist(self) -> None:
        """An entry without artist fields builds a track without artists."""
        track = helpers.build_track(
            "newpipe", "newpipe--test", "ccc", {"id": "39c3-sos-fafo", "title": "FAFO"}
        )
        assert track.item_id == "ccc:39c3-sos-fafo"
        assert track.artists == []

    def test_build_artist(self) -> None:
        """An artist builds with its id, name and page url."""
        artist = helpers.build_artist(
            "newpipe",
            "newpipe--test",
            "youtube",
            "UCuAXFkgsw1L7xaCfnd5JJOw",
            "Rick Astley",
            url="https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw",
        )
        assert artist.item_id == "youtube:UCuAXFkgsw1L7xaCfnd5JJOw"
        assert artist.name == "Rick Astley"
        assert next(iter(artist.provider_mappings)).url == (
            "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw"
        )

    def test_resolve_artist_for_bandcamp(self) -> None:
        """A Bandcamp artist is identified by the page's subdomain."""
        artist = helpers.resolve_artist(
            "newpipe",
            "newpipe--test",
            "bandcamp",
            {
                "title": "Sister",
                "artist": "Caribou",
                "webpage_url": "https://caribou.bandcamp.com/track/sister",
            },
        )
        assert artist is not None
        assert artist.item_id == "bandcamp:caribou"
        assert artist.name == "Caribou"

    def test_peertube_video_info(self) -> None:
        """A PeerTube video object normalizes to the yt-dlp info shape."""
        info = helpers.peertube_video_info(
            "peertube.cpy.re",
            {
                "uuid": "8a2f0d1e",
                "name": "Test Video",
                "duration": 64,
                "videoChannel": {"name": "channel-1", "displayName": "Channel One"},
                "account": {"name": "user"},
                "thumbnail": {"path": "/static/thumbs/8a2f0d1e.jpg"},
            },
        )
        assert info["id"] == "8a2f0d1e"
        assert info["title"] == "Test Video"
        assert info["channel"] == "Channel One"
        assert info["channel_id"] == "channel-1"
        assert info["channel_url"] == "https://peertube.cpy.re/video-channels/channel-1"
        assert info["thumbnail"] == "https://peertube.cpy.re/static/thumbs/8a2f0d1e.jpg"
        assert info["webpage_url"] == "https://peertube.cpy.re/videos/watch/8a2f0d1e"


class TestYtRelatedParsing:
    """Tests for the YouTube related-videos parser."""

    def _lockup(self, video_id: str, title: str, channel: str) -> dict:
        """Build a lockupViewModel as embedded in a watch page."""
        return {
            "itemSectionRenderer": {
                "contents": [
                    {
                        "lockupViewModel": {
                            "contentId": video_id,
                            "metadata": {
                                "lockupMetadataViewModel": {
                                    "title": {"content": title},
                                    "metadata": {
                                        "contentMetadataViewModel": {
                                            "metadataRows": [
                                                {
                                                    "metadataParts": [
                                                        {"text": {"content": channel}}
                                                    ]
                                                }
                                            ]
                                        }
                                    },
                                    "image": {
                                        "decoratedAvatarViewModel": {
                                            "rendererContext": {
                                                "commandContext": {
                                                    "onTap": {
                                                        "innertubeCommand": {
                                                            "commandMetadata": {
                                                                "webCommandMetadata": {
                                                                    "url": f"/channel/UC{video_id}"
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    },
                                }
                            },
                        }
                    }
                ]
            }
        }

    def test_parse_yt_related(self) -> None:
        """Related videos are read from the watch page's ytInitialData."""
        payload = {
            "contents": {
                "twoColumnWatchNextResults": {
                    "secondaryResults": {
                        "secondaryResults": {
                            "results": [
                                self._lockup("aaaa", "Video A", "Channel A"),
                                self._lockup("bbbb", "Video B", "Channel B"),
                            ]
                        }
                    }
                }
            }
        }
        html = (
            "<html><script>var ytInitialData = "
            + json.dumps(payload)
            + ";</script></html>"
        )
        related = helpers.parse_yt_related(html)
        assert [item["id"] for item in related] == ["aaaa", "bbbb"]
        assert related[0]["title"] == "Video A"
        assert related[0]["channel"] == "Channel A"
        assert related[0]["channel_url"] == "/channel/UCaaaa"

    def test_parse_yt_related_without_payload(self) -> None:
        """A page without ytInitialData yields no related videos."""
        assert helpers.parse_yt_related("<html></html>") == []

    def test_parse_yt_related_with_broken_payload(self) -> None:
        """A malformed ytInitialData payload yields no related videos."""
        html = "<script>var ytInitialData = {broken};</script>"
        assert helpers.parse_yt_related(html) == []


class TestCccConferencesParsing:
    """Tests for the media.ccc.de conferences parser."""

    def test_parse_ccc_conferences(self) -> None:
        """Conferences are read from the page's embedded JSON payload."""
        html = (
            '<html><body><script>window.data = {"conferences":['
            '{"acronym":"39c3","title":"39C3: Power Cycles"},'
            '{"acronym":"gpn19","title":"GPN 19"}'
            ']};</script></body></html>'
        )
        conferences = helpers.parse_ccc_conferences(html)
        assert conferences == [("39c3", "39C3: Power Cycles"), ("gpn19", "GPN 19")]

    def test_parse_ccc_conferences_without_payload(self) -> None:
        """A page without the payload yields no conferences."""
        assert helpers.parse_ccc_conferences("<html></html>") == []


class TestErrorTranslation:
    """Tests for the yt-dlp error translation."""

    def test_drm_error(self) -> None:
        """DRM protected content translates to an unplayable error."""
        error = helpers.translate_ytdlp_error(
            DownloadError("This video is DRM protected"), "soundcloud:1"
        )
        assert isinstance(error, UnplayableMediaError)
        assert "protected" in str(error)

    def test_missing_error(self) -> None:
        """Missing content translates to a not-found error."""
        error = helpers.translate_ytdlp_error(
            DownloadError("ERROR: video does not exist"), "youtube:1"
        )
        assert isinstance(error, MediaNotFoundError)
        assert "not available" in str(error)

    def test_generic_error(self) -> None:
        """Any other extraction error stays unplayable."""
        error = helpers.translate_ytdlp_error(DownloadError("HTTP Error 429"), "youtube:1")
        assert isinstance(error, UnplayableMediaError)
        assert "can not be played" in str(error)
