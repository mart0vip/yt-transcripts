"""Tests de youtube_client.py — sin pegarle a YouTube real (todo mockeado)."""

from unittest.mock import MagicMock

import pytest
from youtube_transcript_api import NoTranscriptFound, TranscriptsDisabled

from youtube_mcp import youtube_client
from youtube_mcp.youtube_client import (
    RateLimiter,
    TranscriptUnavailableError,
    YouTubeClientError,
    normalize_channel_handle,
)


@pytest.fixture(autouse=True)
def no_rate_limit_sleep(mocker):
    """Que el rate limiter no duerma de verdad en los tests."""
    mocker.patch.object(youtube_client._rate_limiter, "wait")


class TestFetchTranscript:
    def _mock_api(self, mocker):
        api_cls = mocker.patch.object(youtube_client, "YouTubeTranscriptApi")
        return api_cls.return_value

    def test_success_returns_transcript_result(self, mocker):
        api = self._mock_api(mocker)
        fetched = MagicMock()
        fetched.language_code = "es"
        fetched.to_raw_data.return_value = [
            {"text": "hola", "start": 0.0, "duration": 1.5},
            {"text": "mundo", "start": 1.5, "duration": 2.0},
        ]
        api.fetch.return_value = fetched

        result = youtube_client.fetch_transcript("abc123", ["es", "en"])

        api.fetch.assert_called_once_with("abc123", languages=["es", "en"])
        assert result.video_id == "abc123"
        assert result.language == "es"
        assert result.text == "hola mundo"
        assert result.source == "captions"
        assert len(result.segments) == 2
        assert result.segments[0].start == 0.0

    def test_transcripts_disabled_raises_unavailable(self, mocker):
        api = self._mock_api(mocker)
        api.fetch.side_effect = TranscriptsDisabled("abc123")

        with pytest.raises(TranscriptUnavailableError):
            youtube_client.fetch_transcript("abc123", ["es"])

    def test_no_transcript_found_raises_unavailable(self, mocker):
        api = self._mock_api(mocker)
        api.fetch.side_effect = NoTranscriptFound("abc123", ["es"], MagicMock())

        with pytest.raises(TranscriptUnavailableError):
            youtube_client.fetch_transcript("abc123", ["es"])


class TestListChannelVideos:
    def _mock_ydl(self, mocker, info):
        ydl_cls = mocker.patch.object(youtube_client.yt_dlp, "YoutubeDL")
        ydl = ydl_cls.return_value.__enter__.return_value
        ydl.extract_info.return_value = info
        return ydl_cls, ydl

    def test_maps_entries_to_video_info(self, mocker):
        _, ydl = self._mock_ydl(
            mocker,
            {
                "entries": [
                    {"id": "v1", "title": "Video uno", "duration": 90.0, "upload_date": "20260701"},
                    {"id": "v2", "title": "Video dos", "duration": None, "upload_date": None},
                    None,  # yt-dlp a veces devuelve entries nulas
                ]
            },
        )

        videos = youtube_client.list_channel_videos("@CEIBOARGENTINA", max_results=5)

        ydl.extract_info.assert_called_once_with(
            "https://www.youtube.com/@CEIBOARGENTINA/videos", download=False
        )
        assert [v.video_id for v in videos] == ["v1", "v2"]
        assert videos[0].title == "Video uno"
        assert videos[0].channel_handle == "CEIBOARGENTINA"
        assert videos[0].duration_seconds == 90
        assert videos[0].upload_date == "2026-07-01"
        assert videos[0].url == "https://www.youtube.com/watch?v=v1"
        assert videos[1].duration_seconds is None
        assert videos[1].upload_date is None

    def test_passes_max_results_to_ydl_opts(self, mocker):
        ydl_cls, _ = self._mock_ydl(mocker, {"entries": []})

        youtube_client.list_channel_videos("canal", max_results=7)

        opts = ydl_cls.call_args.args[0]
        assert opts["extract_flat"] is True
        assert opts["playlist_items"] == "1:7"

    def test_ydl_error_raises_client_error(self, mocker):
        ydl_cls = mocker.patch.object(youtube_client.yt_dlp, "YoutubeDL")
        ydl_cls.return_value.__enter__.return_value.extract_info.side_effect = RuntimeError("boom")

        with pytest.raises(YouTubeClientError):
            youtube_client.list_channel_videos("canal")


class TestNormalizeChannelHandle:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("CEIBOARGENTINA", "CEIBOARGENTINA"),
            ("@CEIBOARGENTINA", "CEIBOARGENTINA"),
            ("https://www.youtube.com/@CEIBOARGENTINA", "CEIBOARGENTINA"),
            ("https://www.youtube.com/@CEIBOARGENTINA/", "CEIBOARGENTINA"),
            ("  @canal  ", "canal"),
        ],
    )
    def test_normalization(self, raw, expected):
        assert normalize_channel_handle(raw) == expected


class TestRateLimiter:
    def test_sleeps_when_called_too_fast(self, mocker):
        sleep = mocker.patch.object(youtube_client.time, "sleep")
        clock = iter([100.1, 100.2])
        mocker.patch.object(youtube_client.time, "monotonic", side_effect=lambda: next(clock))

        limiter = RateLimiter(min_interval=1.0)
        limiter._last_request = 100.0  # simula una request recién hecha
        limiter.wait()

        sleep.assert_called_once()
        assert sleep.call_args.args[0] == pytest.approx(0.9)

    def test_no_sleep_when_interval_elapsed(self, mocker):
        sleep = mocker.patch.object(youtube_client.time, "sleep")
        mocker.patch.object(youtube_client.time, "monotonic", return_value=200.0)

        limiter = RateLimiter(min_interval=1.0)
        limiter._last_request = 100.0
        limiter.wait()

        sleep.assert_not_called()
