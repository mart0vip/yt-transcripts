"""Entrypoint MCP (FastMCP, transporte stdio).

Capa fina: toda la lógica vive en youtube_client.py y cache.py.
IMPORTANTE: el logging va SIEMPRE a stderr — stdout es el canal JSON-RPC.
"""

from __future__ import annotations

import functools
import logging
import sys

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from youtube_mcp import cache as cache_module
from youtube_mcp import youtube_client
from youtube_mcp.cache import CacheBackend
from youtube_mcp.youtube_client import TranscriptUnavailableError

load_dotenv()

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
logger = logging.getLogger(__name__)

mcp = FastMCP("youtube-transcripts")


@functools.lru_cache(maxsize=1)
def get_cache() -> CacheBackend:
    return cache_module.get_cache()


def safe_tool(func):
    """Convierte cualquier excepción en un error estructurado MCP en vez de crashear."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as exc:
            logger.exception("Tool %s falló", func.__name__)
            return {"error": True, "message": f"{exc.__class__.__name__}: {exc}"}

    return wrapper


@mcp.tool()
@safe_tool
def get_video_transcript(video_id: str, languages: list[str] = ["es", "en"]) -> dict:
    """Obtiene la transcripción de un video de YouTube.

    Busca primero en la caché; si no está, la baja con youtube-transcript-api
    y la guarda. Si el video no tiene captions, devuelve un error claro
    (el fallback con Whisper queda para una iteración futura).

    Args:
        video_id: ID del video (ej: "dQw4w9WgXcQ").
        languages: idiomas preferidos en orden de prioridad.
    """
    cached = get_cache().get_transcript(video_id, languages)
    if cached is not None:
        return cached.to_dict()

    try:
        result = youtube_client.fetch_transcript(video_id, languages)
    except TranscriptUnavailableError as exc:
        # TODO(whisper): bajar audio con yt-dlp y transcribir con Whisper.
        return {
            "error": True,
            "unavailable": True,
            "video_id": video_id,
            "message": str(exc),
        }

    get_cache().save_transcript(result)
    return result.to_dict()


@mcp.tool()
@safe_tool
def list_channel_videos(channel_handle: str, max_results: int = 20, order: str = "date") -> list[dict] | dict:
    """Lista los videos recientes de un canal de YouTube por handle.

    Usa yt-dlp (flat playlist, sin API key). El listado se cachea 6 horas.

    Args:
        channel_handle: handle del canal, con o sin @ (ej: "CEIBOARGENTINA").
        max_results: cantidad máxima de videos a devolver.
        order: solo se soporta "date" (el tab /videos ya viene ordenado por fecha).
    """
    if order != "date":
        return {"error": True, "message": f"order={order!r} no soportado; solo 'date'"}

    handle = youtube_client.normalize_channel_handle(channel_handle)
    cached = get_cache().get_channel_videos(handle, max_results)
    if cached is not None:
        return [v.to_dict() for v in cached]

    videos = youtube_client.list_channel_videos(handle, max_results)
    get_cache().upsert_videos(videos)
    return [v.to_dict() for v in videos]


@mcp.tool()
@safe_tool
def search_transcripts(query: str, channel_handle: str | None = None, limit: int = 10) -> list[dict] | dict:
    """Busca un término en las transcripciones ya cacheadas (no toca YouTube).

    Usa full text search de Postgres (config "spanish") en Supabase, o FTS5
    si se está usando el fallback SQLite local.

    Args:
        query: término o frase a buscar.
        channel_handle: si se indica, filtra por ese canal.
        limit: cantidad máxima de resultados.
    """
    handle = youtube_client.normalize_channel_handle(channel_handle) if channel_handle else None
    return get_cache().search_transcripts(query, handle, limit)


@mcp.tool()
@safe_tool
def get_channel_summary(channel_handle: str) -> dict:
    """Resumen de lo cacheado para un canal: cantidad de videos, rango de
    fechas cubierto y cuántas transcripciones faltan bajar.
    """
    handle = youtube_client.normalize_channel_handle(channel_handle)
    return get_cache().get_channel_summary(handle).to_dict()


if __name__ == "__main__":
    mcp.run()  # stdio por defecto
