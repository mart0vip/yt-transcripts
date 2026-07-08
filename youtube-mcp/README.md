# youtube-mcp

Servidor MCP (Model Context Protocol) en Python para obtener transcripciones de videos de YouTube y listar videos de un canal, con caché persistente en Supabase (fallback a SQLite local). Pensado para analizar el contenido de canales (ej: `@CEIBOARGENTINA`) desde Claude sin pegar transcripciones a mano.

## Tools expuestas

| Tool | Qué hace |
|---|---|
| `get_video_transcript(video_id, languages=["es","en"])` | Devuelve la transcripción (caché → youtube-transcript-api). Si no hay captions, devuelve `{error, unavailable, message}`. |
| `list_channel_videos(channel_handle, max_results=20, order="date")` | Lista videos recientes de un canal vía yt-dlp (flat playlist, sin API key). Cachea el listado 6 horas. |
| `search_transcripts(query, channel_handle=None, limit=10)` | Full text search (Postgres, config `spanish`) sobre las transcripciones **ya cacheadas**. No le pega a YouTube. |
| `get_channel_summary(channel_handle)` | Cuántos videos hay cacheados, rango de fechas y transcripciones pendientes. |

## Instalación

Requiere Python 3.11+ y [uv](https://docs.astral.sh/uv/).

```bash
cd youtube-mcp
uv sync
```

### Configurar Supabase

1. En tu proyecto de Supabase, ejecutá la migración [`supabase/migrations/0001_init.sql`](supabase/migrations/0001_init.sql) (SQL Editor del dashboard). Crea `yt_videos`, `yt_transcripts`, el índice GIN y el trigger que mantiene el `tsvector` en español.
2. Copiá `.env.example` a `.env` y completá:

```bash
cp .env.example .env
# SUPABASE_URL=https://TU-PROYECTO.supabase.co
# SUPABASE_KEY=...   (service role key, o anon key si RLS lo permite)
```

Si no configurás las credenciales, el server funciona igual con un caché SQLite local en `~/.cache/youtube-mcp/cache.db` (la búsqueda usa FTS5 en vez del FTS de Postgres).

## Probar con el MCP Inspector

```bash
uv run mcp dev src/youtube_mcp/server.py
# o el atajo:
./scripts/inspect_local.sh
```

Abre el MCP Inspector en el navegador; desde ahí podés invocar cada tool y validar los schemas antes de tocar la config real de Claude Desktop.

## Agregar a Claude Desktop

Editá `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`) y agregá el server a `mcpServers`:

```json
{
  "mcpServers": {
    "youtube-transcripts": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/Users/martovip/yt-transcripts/youtube-mcp",
        "python",
        "src/youtube_mcp/server.py"
      ]
    }
  }
}
```

> Si `uv` no está en el PATH que usa Claude Desktop, poné la ruta absoluta (ej: `/opt/homebrew/bin/uv`). Las variables de entorno se leen del `.env` del proyecto vía python-dotenv; alternativamente podés pasarlas con un bloque `"env": {...}` en la config.

Reiniciá Claude Desktop y las 4 tools aparecen bajo el server `youtube-transcripts`.

## Tests

```bash
uv run pytest
```

Los tests no le pegan a YouTube ni a Supabase: `youtube-transcript-api` y `yt-dlp` se mockean, `SupabaseCache` se testea con el cliente mockeado y `SQLiteCache` contra una base temporal real.

## Estructura

```
youtube-mcp/
├── src/youtube_mcp/
│   ├── server.py          # entrypoint MCP (FastMCP) — capa fina
│   ├── youtube_client.py  # youtube-transcript-api + yt-dlp + rate limiting (1 req/s)
│   ├── cache.py           # SupabaseCache / SQLiteCache (misma interfaz)
│   └── models.py          # dataclasses de retorno
├── supabase/migrations/0001_init.sql
├── tests/
└── scripts/inspect_local.sh
```

## Notas de diseño

- **Logging siempre a stderr** (nunca `print()`): el transporte es stdio y stdout es el canal JSON-RPC.
- **Rate limiting**: máximo 1 request por segundo a YouTube (limiter compartido para transcripciones y listados).
- **Errores estructurados**: ninguna tool crashea el server; las excepciones se devuelven como `{"error": true, "message": "..."}`.
- **TODO (segunda iteración)**: fallback con Whisper para videos sin captions — bajar el audio con yt-dlp y transcribir localmente. Hoy esos videos devuelven `{"error": true, "unavailable": true, ...}` (ver `TranscriptUnavailableError` en `youtube_client.py`).
- El server corre **local vía stdio**; exponerlo como conector remoto (HTTP) queda fuera de alcance por ahora.
