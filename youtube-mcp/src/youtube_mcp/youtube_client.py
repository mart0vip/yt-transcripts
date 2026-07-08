"""Wrapper de bajo nivel sobre youtube-transcript-api y yt-dlp.

Toda salida de log va a stderr (configurado en server.py); acá solo usamos
logging, nunca print(), porque el transporte MCP es stdio.
"""

from __future__ import annotations

import logging
import threading
import time

import yt_dlp
from youtube_transcript_api import (
    CouldNotRetrieveTranscript,
    NoTranscriptFound,
    TranscriptsDisabled,
    VideoUnavailable,
    YouTubeTranscriptApi,
)

from youtube_mcp.models import TranscriptResult, TranscriptSegment, VideoInfo

logger = logging.getLogger(__name__)


class YouTubeClientError(Exception):
    """Error genérico al hablar con YouTube."""


class TranscriptUnavailableError(YouTubeClientError):
    """El video no tiene captions disponibles en los idiomas pedidos.

    TODO(whisper): en una segunda iteración, cuando no haya captions,
    bajar el audio con yt-dlp y transcribir con Whisper. Por ahora se
    devuelve un error claro y no se intenta transcribir.
    """


class RateLimiter:
    """Limita a 1 request por `min_interval` segundos (thread-safe)."""

    def __init__(self, min_interval: float = 1.0) -> None:
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last_request: float = 0.0

    def wait(self) -> None:
        with self._lock:
            elapsed = time.monotonic() - self._last_request
            remaining = self.min_interval - elapsed
            if remaining > 0:
                time.sleep(remaining)
            self._last_request = time.monotonic()


# Un solo limiter compartido para todas las llamadas a YouTube del proceso.
_rate_limiter = RateLimiter(min_interval=1.0)


def normalize_channel_handle(channel_handle: str) -> str:
    """Acepta "@CEIBOARGENTINA", "CEIBOARGENTINA" o la URL completa."""
    handle = channel_handle.strip()
    if handle.startswith("http"):
        handle = handle.rstrip("/").rsplit("/", 1)[-1]
    return handle.lstrip("@")


def fetch_transcript(video_id: str, languages: list[str]) -> TranscriptResult:
    """Baja la transcripción de un video vía youtube-transcript-api.

    Raises:
        TranscriptUnavailableError: si el video no tiene captions.
        YouTubeClientError: para cualquier otro fallo de red/YouTube.
    """
    _rate_limiter.wait()
    logger.info("Fetching transcript for %s (languages=%s)", video_id, languages)
    try:
        fetched = YouTubeTranscriptApi().fetch(video_id, languages=languages)
    except (TranscriptsDisabled, NoTranscriptFound, VideoUnavailable) as exc:
        raise TranscriptUnavailableError(
            f"El video {video_id} no tiene transcripción disponible en {languages}: "
            f"{exc.__class__.__name__}"
        ) from exc
    except CouldNotRetrieveTranscript as exc:
        raise YouTubeClientError(f"No se pudo obtener la transcripción de {video_id}: {exc}") from exc

    raw = fetched.to_raw_data()
    segments = [
        TranscriptSegment(text=s["text"], start=s["start"], duration=s["duration"])
        for s in raw
    ]
    text = " ".join(s.text.strip() for s in segments if s.text.strip())
    return TranscriptResult(
        video_id=video_id,
        language=fetched.language_code,
        text=text,
        source="captions",
        segments=segments,
    )


def _parse_upload_date(value: str | None) -> str | None:
    """yt-dlp devuelve YYYYMMDD; lo pasamos a ISO YYYY-MM-DD."""
    if not value or len(value) != 8 or not value.isdigit():
        return None
    return f"{value[0:4]}-{value[4:6]}-{value[6:8]}"


def list_channel_videos(channel_handle: str, max_results: int = 20) -> list[VideoInfo]:
    """Lista los videos más recientes de un canal usando yt-dlp --flat-playlist.

    No requiere API key de Google. El tab /videos de YouTube ya viene
    ordenado por fecha (más nuevo primero).
    """
    handle = normalize_channel_handle(channel_handle)
    url = f"https://www.youtube.com/@{handle}/videos"
    opts = {
        "extract_flat": True,
        "quiet": True,
        "no_warnings": True,
        "playlist_items": f"1:{max_results}",
    }
    _rate_limiter.wait()
    logger.info("Listing videos for @%s (max_results=%d)", handle, max_results)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # yt-dlp lanza DownloadError y variantes
        raise YouTubeClientError(f"No se pudo listar los videos de @{handle}: {exc}") from exc

    entries = (info or {}).get("entries") or []
    videos: list[VideoInfo] = []
    for entry in entries:
        if not entry or not entry.get("id"):
            continue
        duration = entry.get("duration")
        videos.append(
            VideoInfo(
                video_id=entry["id"],
                title=entry.get("title") or "",
                channel_handle=handle,
                upload_date=_parse_upload_date(entry.get("upload_date")),
                duration_seconds=int(duration) if duration else None,
            )
        )
    return videos
