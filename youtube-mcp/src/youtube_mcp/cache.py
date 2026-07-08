"""Capa de caché persistente.

Backend primario: Supabase (Postgres, con full text search en español).
Fallback: SQLite local (FTS5) cuando SUPABASE_URL/SUPABASE_KEY no están
configuradas o el cliente no puede crearse.

Ambos backends exponen la misma interfaz (CacheBackend).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path

from youtube_mcp.models import ChannelSummary, TranscriptResult, VideoInfo

logger = logging.getLogger(__name__)

CHANNEL_LISTING_TTL_SECONDS = 6 * 60 * 60  # 6 horas
SEARCH_SNIPPET_CHARS = 400

_DEFAULT_SQLITE_PATH = Path.home() / ".cache" / "youtube-mcp" / "cache.db"


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CacheBackend(ABC):
    """Interfaz común de caché para transcripciones y listados de canal."""

    @abstractmethod
    def get_transcript(self, video_id: str, languages: list[str]) -> TranscriptResult | None: ...

    @abstractmethod
    def save_transcript(self, result: TranscriptResult, channel_handle: str | None = None) -> None: ...

    @abstractmethod
    def upsert_videos(self, videos: list[VideoInfo]) -> None: ...

    @abstractmethod
    def get_channel_videos(
        self, channel_handle: str, max_results: int, ttl_seconds: int = CHANNEL_LISTING_TTL_SECONDS
    ) -> list[VideoInfo] | None:
        """Devuelve el listado cacheado, o None si no existe o está vencido."""

    @abstractmethod
    def search_transcripts(
        self, query: str, channel_handle: str | None = None, limit: int = 10
    ) -> list[dict]: ...

    @abstractmethod
    def get_channel_summary(self, channel_handle: str) -> ChannelSummary: ...


class SupabaseCache(CacheBackend):
    """Caché sobre Supabase. Requiere la migración supabase/migrations/0001_init.sql."""

    def __init__(self, client) -> None:
        self.client = client

    def get_transcript(self, video_id: str, languages: list[str]) -> TranscriptResult | None:
        rows = (
            self.client.table("yt_transcripts")
            .select("video_id, language, text, source")
            .eq("video_id", video_id)
            .execute()
            .data
        )
        if not rows:
            return None
        by_language = {r["language"]: r for r in rows}
        row = next((by_language[lang] for lang in languages if lang in by_language), rows[0])
        return TranscriptResult(
            video_id=row["video_id"],
            language=row["language"],
            text=row["text"],
            source="cache",
        )

    def save_transcript(self, result: TranscriptResult, channel_handle: str | None = None) -> None:
        # yt_transcripts tiene FK a yt_videos: garantizamos la fila padre.
        video_row: dict = {"video_id": result.video_id}
        if channel_handle:
            video_row["channel_handle"] = channel_handle
        self.client.table("yt_videos").upsert(video_row, on_conflict="video_id").execute()
        self.client.table("yt_transcripts").upsert(
            {
                "video_id": result.video_id,
                "language": result.language,
                "text": result.text,
                "source": result.source,
                "fetched_at": _utcnow_iso(),
            },
            on_conflict="video_id,language",
        ).execute()

    def upsert_videos(self, videos: list[VideoInfo]) -> None:
        if not videos:
            return
        now = _utcnow_iso()
        rows = [
            {
                "video_id": v.video_id,
                "channel_handle": v.channel_handle,
                "title": v.title,
                "upload_date": v.upload_date,
                "duration_seconds": v.duration_seconds,
                "fetched_at": now,
            }
            for v in videos
        ]
        self.client.table("yt_videos").upsert(rows, on_conflict="video_id").execute()

    def get_channel_videos(
        self, channel_handle: str, max_results: int, ttl_seconds: int = CHANNEL_LISTING_TTL_SECONDS
    ) -> list[VideoInfo] | None:
        rows = (
            self.client.table("yt_videos")
            .select("*")
            .eq("channel_handle", channel_handle)
            .order("upload_date", desc=True)
            .limit(max_results)
            .execute()
            .data
        )
        if not rows or not _listing_is_fresh(rows, ttl_seconds):
            return None
        return [_video_from_row(r) for r in rows]

    def search_transcripts(
        self, query: str, channel_handle: str | None = None, limit: int = 10
    ) -> list[dict]:
        request = self.client.table("yt_transcripts").select(
            "video_id, language, text, yt_videos!inner(channel_handle, title, upload_date)"
        )
        if channel_handle:
            request = request.eq("yt_videos.channel_handle", channel_handle)
        rows = (
            request.text_search("tsv", query, options={"type": "websearch", "config": "spanish"})
            .limit(limit)
            .execute()
            .data
        )
        results = []
        for row in rows:
            video = row.get("yt_videos") or {}
            results.append(
                {
                    "video_id": row["video_id"],
                    "language": row["language"],
                    "title": video.get("title"),
                    "channel_handle": video.get("channel_handle"),
                    "upload_date": video.get("upload_date"),
                    "snippet": row["text"][:SEARCH_SNIPPET_CHARS],
                    "url": f"https://www.youtube.com/watch?v={row['video_id']}",
                }
            )
        return results

    def get_channel_summary(self, channel_handle: str) -> ChannelSummary:
        videos = (
            self.client.table("yt_videos")
            .select("video_id, upload_date")
            .eq("channel_handle", channel_handle)
            .execute()
            .data
        )
        video_ids = [v["video_id"] for v in videos]
        transcripts = []
        if video_ids:
            transcripts = (
                self.client.table("yt_transcripts")
                .select("video_id")
                .in_("video_id", video_ids)
                .execute()
                .data
            )
        dates = sorted(v["upload_date"] for v in videos if v.get("upload_date"))
        return ChannelSummary(
            channel_handle=channel_handle,
            cached_videos=len(videos),
            videos_with_transcript=len({t["video_id"] for t in transcripts}),
            oldest_upload_date=dates[0] if dates else None,
            newest_upload_date=dates[-1] if dates else None,
        )


class SQLiteCache(CacheBackend):
    """Fallback local con el mismo contrato que SupabaseCache (búsqueda vía FTS5)."""

    def __init__(self, db_path: str | Path = _DEFAULT_SQLITE_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS yt_videos (
                video_id TEXT PRIMARY KEY,
                channel_handle TEXT,
                title TEXT,
                upload_date TEXT,
                duration_seconds INTEGER,
                fetched_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS yt_transcripts (
                video_id TEXT NOT NULL REFERENCES yt_videos(video_id),
                language TEXT NOT NULL,
                text TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'captions',
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (video_id, language)
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS yt_transcripts_fts USING fts5(
                video_id UNINDEXED, language UNINDEXED, text
            );
            """
        )
        self._conn.commit()

    def get_transcript(self, video_id: str, languages: list[str]) -> TranscriptResult | None:
        rows = self._conn.execute(
            "SELECT video_id, language, text, source FROM yt_transcripts WHERE video_id = ?",
            (video_id,),
        ).fetchall()
        if not rows:
            return None
        by_language = {r["language"]: r for r in rows}
        row = next((by_language[lang] for lang in languages if lang in by_language), rows[0])
        return TranscriptResult(
            video_id=row["video_id"],
            language=row["language"],
            text=row["text"],
            source="cache",
        )

    def save_transcript(self, result: TranscriptResult, channel_handle: str | None = None) -> None:
        now = _utcnow_iso()
        self._conn.execute(
            """
            INSERT INTO yt_videos (video_id, channel_handle, fetched_at) VALUES (?, ?, ?)
            ON CONFLICT(video_id) DO UPDATE SET
                channel_handle = COALESCE(excluded.channel_handle, channel_handle)
            """,
            (result.video_id, channel_handle, now),
        )
        self._conn.execute(
            """
            INSERT INTO yt_transcripts (video_id, language, text, source, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(video_id, language) DO UPDATE SET
                text = excluded.text, source = excluded.source, fetched_at = excluded.fetched_at
            """,
            (result.video_id, result.language, result.text, result.source, now),
        )
        self._conn.execute(
            "DELETE FROM yt_transcripts_fts WHERE video_id = ? AND language = ?",
            (result.video_id, result.language),
        )
        self._conn.execute(
            "INSERT INTO yt_transcripts_fts (video_id, language, text) VALUES (?, ?, ?)",
            (result.video_id, result.language, result.text),
        )
        self._conn.commit()

    def upsert_videos(self, videos: list[VideoInfo]) -> None:
        now = _utcnow_iso()
        self._conn.executemany(
            """
            INSERT INTO yt_videos (video_id, channel_handle, title, upload_date, duration_seconds, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(video_id) DO UPDATE SET
                channel_handle = excluded.channel_handle,
                title = excluded.title,
                upload_date = COALESCE(excluded.upload_date, upload_date),
                duration_seconds = COALESCE(excluded.duration_seconds, duration_seconds),
                fetched_at = excluded.fetched_at
            """,
            [
                (v.video_id, v.channel_handle, v.title, v.upload_date, v.duration_seconds, now)
                for v in videos
            ],
        )
        self._conn.commit()

    def get_channel_videos(
        self, channel_handle: str, max_results: int, ttl_seconds: int = CHANNEL_LISTING_TTL_SECONDS
    ) -> list[VideoInfo] | None:
        rows = self._conn.execute(
            """
            SELECT * FROM yt_videos WHERE channel_handle = ?
            ORDER BY upload_date DESC LIMIT ?
            """,
            (channel_handle, max_results),
        ).fetchall()
        rows = [dict(r) for r in rows]
        if not rows or not _listing_is_fresh(rows, ttl_seconds):
            return None
        return [_video_from_row(r) for r in rows]

    def search_transcripts(
        self, query: str, channel_handle: str | None = None, limit: int = 10
    ) -> list[dict]:
        sql = """
            SELECT f.video_id, f.language, f.text, v.title, v.channel_handle, v.upload_date
            FROM yt_transcripts_fts f
            JOIN yt_videos v ON v.video_id = f.video_id
            WHERE yt_transcripts_fts MATCH ?
        """
        params: list = [_fts5_query(query)]
        if channel_handle:
            sql += " AND v.channel_handle = ?"
            params.append(channel_handle)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "video_id": r["video_id"],
                "language": r["language"],
                "title": r["title"],
                "channel_handle": r["channel_handle"],
                "upload_date": r["upload_date"],
                "snippet": r["text"][:SEARCH_SNIPPET_CHARS],
                "url": f"https://www.youtube.com/watch?v={r['video_id']}",
            }
            for r in rows
        ]

    def get_channel_summary(self, channel_handle: str) -> ChannelSummary:
        row = self._conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COUNT(t.video_id) AS with_transcript,
                   MIN(v.upload_date) AS oldest,
                   MAX(v.upload_date) AS newest
            FROM yt_videos v
            LEFT JOIN (SELECT DISTINCT video_id FROM yt_transcripts) t
                ON t.video_id = v.video_id
            WHERE v.channel_handle = ?
            """,
            (channel_handle,),
        ).fetchone()
        return ChannelSummary(
            channel_handle=channel_handle,
            cached_videos=row["total"],
            videos_with_transcript=row["with_transcript"],
            oldest_upload_date=row["oldest"],
            newest_upload_date=row["newest"],
        )


def _fts5_query(query: str) -> str:
    """Arma una query FTS5 segura: cada término entre comillas, unidos con AND."""
    terms = [t.replace('"', '""') for t in query.split() if t]
    return " ".join(f'"{t}"' for t in terms)


def _video_from_row(row: dict) -> VideoInfo:
    return VideoInfo(
        video_id=row["video_id"],
        title=row.get("title") or "",
        channel_handle=row.get("channel_handle") or "",
        upload_date=row.get("upload_date"),
        duration_seconds=row.get("duration_seconds"),
    )


def _listing_is_fresh(rows: list[dict], ttl_seconds: int) -> bool:
    """El listado se considera fresco si el fetched_at más nuevo está dentro del TTL."""
    newest: float = 0.0
    for row in rows:
        raw = row.get("fetched_at")
        if not raw:
            continue
        try:
            fetched = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        newest = max(newest, fetched.timestamp())
    return newest > 0 and (time.time() - newest) < ttl_seconds


def get_cache() -> CacheBackend:
    """Crea el backend según el entorno: Supabase si hay credenciales, si no SQLite."""
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if url and key:
        try:
            from supabase import create_client

            logger.info("Usando caché Supabase (%s)", url)
            return SupabaseCache(create_client(url, key))
        except Exception:
            logger.exception("No se pudo crear el cliente de Supabase; fallback a SQLite")
    sqlite_path = os.getenv("YOUTUBE_MCP_SQLITE_PATH", str(_DEFAULT_SQLITE_PATH))
    logger.info("Usando caché SQLite local (%s)", sqlite_path)
    return SQLiteCache(sqlite_path)
