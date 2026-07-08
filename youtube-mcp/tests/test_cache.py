"""Tests de cache.py.

- SQLiteCache: contra una base SQLite real en un directorio temporal.
- SupabaseCache: con el cliente de Supabase mockeado (sin red).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from youtube_mcp.cache import SQLiteCache, SupabaseCache, get_cache
from youtube_mcp.models import TranscriptResult, VideoInfo


def make_transcript(video_id="v1", language="es", text="hola mundo desde el test") -> TranscriptResult:
    return TranscriptResult(video_id=video_id, language=language, text=text, source="captions")


def make_video(video_id="v1", handle="CEIBOARGENTINA", title="Un video", upload_date="2026-07-01") -> VideoInfo:
    return VideoInfo(
        video_id=video_id,
        title=title,
        channel_handle=handle,
        upload_date=upload_date,
        duration_seconds=120,
    )


class TestSQLiteCache:
    @pytest.fixture
    def cache(self, tmp_path) -> SQLiteCache:
        return SQLiteCache(tmp_path / "cache.db")

    def test_get_transcript_miss_returns_none(self, cache):
        assert cache.get_transcript("nope", ["es"]) is None

    def test_save_and_get_transcript_roundtrip(self, cache):
        cache.save_transcript(make_transcript())

        result = cache.get_transcript("v1", ["es", "en"])

        assert result is not None
        assert result.video_id == "v1"
        assert result.language == "es"
        assert result.text == "hola mundo desde el test"
        assert result.source == "cache"

    def test_get_transcript_prefers_requested_language(self, cache):
        cache.save_transcript(make_transcript(language="en", text="hello"))
        cache.save_transcript(make_transcript(language="es", text="hola"))

        assert cache.get_transcript("v1", ["es"]).language == "es"
        assert cache.get_transcript("v1", ["en"]).language == "en"
        # Idioma no cacheado: devuelve lo que haya antes que nada.
        assert cache.get_transcript("v1", ["fr"]) is not None

    def test_save_transcript_is_idempotent(self, cache):
        cache.save_transcript(make_transcript(text="version vieja"))
        cache.save_transcript(make_transcript(text="version nueva"))

        result = cache.get_transcript("v1", ["es"])
        assert result.text == "version nueva"
        # FTS no debe tener duplicados
        assert len(cache.search_transcripts("nueva")) == 1

    def test_channel_videos_roundtrip_and_ttl(self, cache):
        cache.upsert_videos([make_video("v1"), make_video("v2", upload_date="2026-07-03")])

        videos = cache.get_channel_videos("CEIBOARGENTINA", max_results=10)
        assert [v.video_id for v in videos] == ["v2", "v1"]  # orden por fecha desc

        # Con TTL vencido devuelve None (hay que refrescar contra YouTube).
        assert cache.get_channel_videos("CEIBOARGENTINA", 10, ttl_seconds=0) is None

    def test_channel_videos_unknown_channel_returns_none(self, cache):
        assert cache.get_channel_videos("otro-canal", 10) is None

    def test_search_transcripts_matches_and_filters_by_channel(self, cache):
        cache.upsert_videos([make_video("v1"), make_video("v2", handle="OTRO")])
        cache.save_transcript(make_transcript("v1", text="hablamos de inteligencia artificial"))
        cache.save_transcript(make_transcript("v2", text="también inteligencia artificial acá"))

        results = cache.search_transcripts("inteligencia")
        assert {r["video_id"] for r in results} == {"v1", "v2"}
        assert results[0]["snippet"]
        assert results[0]["url"].startswith("https://www.youtube.com/watch?v=")

        filtered = cache.search_transcripts("inteligencia", channel_handle="CEIBOARGENTINA")
        assert [r["video_id"] for r in filtered] == ["v1"]

        assert cache.search_transcripts("blockchain") == []

    def test_channel_summary(self, cache):
        cache.upsert_videos(
            [
                make_video("v1", upload_date="2026-01-15"),
                make_video("v2", upload_date="2026-07-01"),
                make_video("v3", upload_date="2026-03-10"),
            ]
        )
        cache.save_transcript(make_transcript("v1"))

        summary = cache.get_channel_summary("CEIBOARGENTINA")

        assert summary.cached_videos == 3
        assert summary.videos_with_transcript == 1
        assert summary.to_dict()["transcripts_pending"] == 2
        assert summary.oldest_upload_date == "2026-01-15"
        assert summary.newest_upload_date == "2026-07-01"


def make_supabase_mock():
    """Cliente de Supabase mockeado: client.table(...) devuelve un builder encadenable."""
    client = MagicMock()
    tables: dict[str, MagicMock] = {}

    def get_table(name):
        if name not in tables:
            builder = MagicMock()
            # Cualquier método encadenado devuelve el mismo builder.
            for method in ("select", "eq", "in_", "order", "limit", "text_search", "upsert"):
                getattr(builder, method).return_value = builder
            builder.execute.return_value = MagicMock(data=[])
            tables[name] = builder
        return tables[name]

    client.table.side_effect = get_table
    client._tables = tables
    return client


class TestSupabaseCache:
    def test_get_transcript_hit(self):
        client = make_supabase_mock()
        client.table("yt_transcripts").execute.return_value = MagicMock(
            data=[{"video_id": "v1", "language": "es", "text": "hola", "source": "captions"}]
        )
        cache = SupabaseCache(client)

        result = cache.get_transcript("v1", ["es"])

        client.table("yt_transcripts").eq.assert_called_with("video_id", "v1")
        assert result.text == "hola"
        assert result.source == "cache"

    def test_get_transcript_miss(self):
        cache = SupabaseCache(make_supabase_mock())
        assert cache.get_transcript("v1", ["es"]) is None

    def test_save_transcript_upserts_video_and_transcript(self):
        client = make_supabase_mock()
        cache = SupabaseCache(client)

        cache.save_transcript(make_transcript(), channel_handle="CEIBOARGENTINA")

        video_upsert = client._tables["yt_videos"].upsert
        video_upsert.assert_called_once()
        assert video_upsert.call_args.args[0] == {
            "video_id": "v1",
            "channel_handle": "CEIBOARGENTINA",
        }

        transcript_upsert = client._tables["yt_transcripts"].upsert
        transcript_upsert.assert_called_once()
        row = transcript_upsert.call_args.args[0]
        assert row["video_id"] == "v1"
        assert row["language"] == "es"
        assert row["source"] == "captions"
        assert transcript_upsert.call_args.kwargs["on_conflict"] == "video_id,language"

    def test_get_channel_videos_fresh_listing(self):
        client = make_supabase_mock()
        now = datetime.now(timezone.utc).isoformat()
        client.table("yt_videos").execute.return_value = MagicMock(
            data=[
                {
                    "video_id": "v1",
                    "channel_handle": "CEIBOARGENTINA",
                    "title": "Video",
                    "upload_date": "2026-07-01",
                    "duration_seconds": 60,
                    "fetched_at": now,
                }
            ]
        )
        cache = SupabaseCache(client)

        videos = cache.get_channel_videos("CEIBOARGENTINA", max_results=10)

        assert len(videos) == 1
        assert videos[0].video_id == "v1"

    def test_get_channel_videos_stale_returns_none(self):
        client = make_supabase_mock()
        stale = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        client.table("yt_videos").execute.return_value = MagicMock(
            data=[{"video_id": "v1", "channel_handle": "c", "fetched_at": stale}]
        )
        cache = SupabaseCache(client)

        assert cache.get_channel_videos("c", 10) is None

    def test_search_transcripts_uses_spanish_fts(self):
        client = make_supabase_mock()
        builder = client.table("yt_transcripts")
        builder.execute.return_value = MagicMock(
            data=[
                {
                    "video_id": "v1",
                    "language": "es",
                    "text": "hablamos de exportaciones",
                    "yt_videos": {
                        "channel_handle": "CEIBOARGENTINA",
                        "title": "Video",
                        "upload_date": "2026-07-01",
                    },
                }
            ]
        )
        cache = SupabaseCache(client)

        results = cache.search_transcripts("exportaciones", channel_handle="CEIBOARGENTINA", limit=5)

        builder.text_search.assert_called_once_with(
            "tsv", "exportaciones", options={"type": "websearch", "config": "spanish"}
        )
        builder.eq.assert_called_with("yt_videos.channel_handle", "CEIBOARGENTINA")
        builder.limit.assert_called_with(5)
        assert results[0]["video_id"] == "v1"
        assert results[0]["channel_handle"] == "CEIBOARGENTINA"
        assert "exportaciones" in results[0]["snippet"]

    def test_channel_summary_counts(self):
        client = make_supabase_mock()
        client.table("yt_videos").execute.return_value = MagicMock(
            data=[
                {"video_id": "v1", "upload_date": "2026-01-01"},
                {"video_id": "v2", "upload_date": "2026-06-01"},
            ]
        )
        client.table("yt_transcripts").execute.return_value = MagicMock(
            data=[{"video_id": "v1"}]
        )
        cache = SupabaseCache(client)

        summary = cache.get_channel_summary("CEIBOARGENTINA")

        assert summary.cached_videos == 2
        assert summary.videos_with_transcript == 1
        assert summary.oldest_upload_date == "2026-01-01"
        assert summary.newest_upload_date == "2026-06-01"


class TestGetCacheFactory:
    def test_falls_back_to_sqlite_without_credentials(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_KEY", raising=False)
        monkeypatch.setenv("YOUTUBE_MCP_SQLITE_PATH", str(tmp_path / "fallback.db"))

        assert isinstance(get_cache(), SQLiteCache)

    def test_uses_supabase_with_credentials(self, monkeypatch, mocker):
        monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
        monkeypatch.setenv("SUPABASE_KEY", "secret")
        create_client = mocker.patch("supabase.create_client", return_value=MagicMock())

        cache = get_cache()

        create_client.assert_called_once_with("https://demo.supabase.co", "secret")
        assert isinstance(cache, SupabaseCache)
