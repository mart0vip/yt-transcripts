# Prompt para Claude Code: MCP Server de transcripciones de YouTube

Copiá y pegá todo el bloque de abajo como prompt inicial en Claude Code (dentro del directorio donde querés crear el proyecto).

---

## PROMPT

```
Quiero que implementes un servidor MCP (Model Context Protocol) en Python que
me permita, desde Claude, obtener transcripciones de videos de YouTube y
listar los videos de un canal. El objetivo final es poder analizar el
contenido de canales de YouTube (empezando por el canal @CEIBOARGENTINA)
sin tener que pegar manualmente cada transcripción.

## Stack y herramientas
- Python 3.11+
- Gestor de paquetes: uv (uv init / uv add)
- SDK: mcp (oficial, con FastMCP) — https://github.com/modelcontextprotocol/python-sdk
- youtube-transcript-api para transcripciones
- yt-dlp como fallback para listar videos de un canal y para bajar audio
  cuando no haya transcripción disponible
- Supabase (ya tengo un proyecto activo) como capa de caché persistente,
  usando el cliente supabase-py
- pytest para tests

## Estructura del proyecto
youtube-mcp/
├── pyproject.toml
├── README.md
├── .env.example
├── src/
│   └── youtube_mcp/
│       ├── __init__.py
│       ├── server.py          # entrypoint MCP (FastMCP)
│       ├── youtube_client.py  # wrapper sobre youtube-transcript-api + yt-dlp
│       ├── cache.py           # capa de caché (Supabase, con fallback a SQLite local)
│       └── models.py          # tipos/dataclasses de retorno
├── tests/
│   ├── test_youtube_client.py
│   └── test_cache.py
└── scripts/
    └── inspect_local.sh       # atajo para levantar mcp dev

## Herramientas (tools) que debe exponer el server

1. `get_video_transcript(video_id: str, languages: list[str] = ["es", "en"]) -> dict`
   - Devuelve: { video_id, language, text, segments (opcional), source: "captions"|"whisper"|"cache" }
   - Primero busca en caché (Supabase). Si no está, intenta youtube-transcript-api.
   - Si el video no tiene captions disponibles, cae a un modo "unavailable"
     y devuelve un mensaje claro (NO intentes transcribir con Whisper todavía,
     dejalo como TODO documentado — lo evaluamos en una segunda iteración).
   - Guarda el resultado en caché antes de devolver.

2. `list_channel_videos(channel_handle: str, max_results: int = 20, order: str = "date") -> list[dict]`
   - Usa yt-dlp con --flat-playlist para listar videos recientes de un canal
     por handle (ej: "CEIBOARGENTINA") sin necesitar API key de Google.
   - Devuelve: [{ video_id, title, upload_date, duration, url }]
   - Cachea el listado por un TTL corto (ej 6 horas) para no golpear YouTube
     en cada llamada.

3. `search_transcripts(query: str, channel_handle: str | None = None, limit: int = 10) -> list[dict]`
   - Busca en la caché local (Supabase) transcripciones ya bajadas que
     contengan el término de búsqueda (usar full text search de Postgres,
     no un LIKE ingenuo).
   - Si channel_handle se especifica, filtra por ese canal.
   - Esta tool NO debe pegarle a YouTube — opera solo sobre lo ya cacheado.

4. `get_channel_summary(channel_handle: str) -> dict`
   - Devuelve metadata simple: cuántos videos tenemos cacheados de ese canal,
     rango de fechas cubierto, y si hay transcripciones pendientes de bajar.

## Esquema de caché en Supabase
Necesito que definas (y me des el SQL de migración) dos tablas:

- `yt_videos`: video_id (PK), channel_handle, title, upload_date, duration_seconds,
  fetched_at
- `yt_transcripts`: video_id (FK a yt_videos), language, text, source,
  fetched_at, tsvector_column para full text search en español

Incluí el índice GIN para full text search y una función/trigger que
actualice el tsvector automáticamente al insertar/actualizar.

## Requisitos no funcionales
- Manejo de errores: cada tool debe capturar excepciones y devolver un
  error estructurado (no dejar que el server crashee), siguiendo el patrón
  de MCP: { error: true, message: "..." }.
- Rate limiting básico: no más de 1 request a YouTube por segundo desde
  yt-dlp/youtube-transcript-api (usar un simple sleep o token bucket).
- Logging: usar el módulo logging de Python, SIEMPRE escribiendo a stderr
  (nunca a stdout, porque el transporte es stdio y rompería el protocolo
  JSON-RPC). Nada de print().
- Variables de entorno vía .env (python-dotenv): SUPABASE_URL,
  SUPABASE_KEY. Documentar en .env.example.
- Tests unitarios para youtube_client.py (mockeando las librerías externas,
  sin pegarle a YouTube real en los tests) y para cache.py (contra una
  instancia local o mockeada de Supabase).

## Pasos que quiero que sigas, en orden
1. Inicializá el proyecto con uv y armá la estructura de carpetas.
2. Instalá dependencias (mcp, youtube-transcript-api, yt-dlp, supabase,
   python-dotenv, pytest, pytest-mock).
3. Escribí el SQL de migración para Supabase y dejalo en
   supabase/migrations/0001_init.sql (no lo ejecutes vos, yo lo corro
   manualmente en mi proyecto de Supabase).
4. Implementá youtube_client.py con las funciones de bajo nivel primero,
   con tests.
5. Implementá cache.py con las funciones de lectura/escritura a Supabase,
   con tests (mockeando el cliente supabase).
6. Implementá server.py exponiendo las 4 tools de arriba usando FastMCP,
   delegando toda la lógica a youtube_client.py y cache.py (el server debe
   ser una capa fina, sin lógica de negocio).
7. Armá un README.md con: instrucciones de instalación, cómo correr
   `uv run mcp dev src/youtube_mcp/server.py` para probar con el MCP
   Inspector, y cómo agregar el server a la config de Claude Desktop
   (mcpServers en claude_desktop_config.json) con el comando exacto.
8. Corré los tests y mostrame el resultado.
9. Al final, decime explícitamente: qué falta para poder usarlo end-to-end
   (ej: crear el proyecto en Supabase, correr la migración, configurar
   las env vars) — no asumas que ya lo hice.

## Cosas que NO quiero que hagas
- No implementes autenticación OAuth ni nada relacionado a subir contenido
  a YouTube — esto es solo lectura de transcripciones públicas.
- No implementes todavía el fallback de Whisper para videos sin captions;
  dejalo como TODO comentado en el código y mencionado en el README.
- No hardcodees credenciales de Supabase en ningún archivo versionado.
- No asumas transporte HTTP remoto — por ahora el server corre local vía
  stdio para uso con Claude Desktop. Si más adelante quiero exponerlo como
  conector remoto lo pedimos aparte.

Empezá por el paso 1 y confirmame la estructura antes de seguir con la
lógica de negocio.
```

---

## Notas para vos (no van dentro del prompt)

- Dejé explícitamente afuera lo de Whisper como fallback para que Claude Code no se vaya por las ramas en la primera iteración — lo sumamos después si hace falta.
- El full text search en `tsvector` te va a servir para hacer preguntas tipo "qué dijeron sobre tal tema en los últimos videos" sin tener que releer transcripciones completas.
- Cuando tengas el server andando localmente, probalo primero con `mcp dev` (el Inspector) antes de cargarlo en `claude_desktop_config.json` — así detectás errores de schema sin ensuciar tu config real.
- Si en algún momento querés que el servidor sea accesible también desde claude.ai (no solo Claude Desktop local), vas a necesitar desplegarlo con transporte HTTP — para eso me avisás y armamos un prompt de seguimiento específico para el deploy (podríamos usar tu Supabase + algún hosting tipo Fly.io o Railway).
