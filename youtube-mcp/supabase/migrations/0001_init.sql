-- Migración inicial para el caché de youtube-mcp.
-- Correr manualmente en el SQL Editor del proyecto de Supabase (o vía supabase db push).

create table if not exists yt_videos (
    video_id         text primary key,
    channel_handle   text,
    title            text,
    upload_date      date,
    duration_seconds integer,
    fetched_at       timestamptz not null default now()
);

create index if not exists yt_videos_channel_handle_idx
    on yt_videos (channel_handle);

create table if not exists yt_transcripts (
    video_id   text not null references yt_videos(video_id) on delete cascade,
    language   text not null,
    text       text not null,
    source     text not null default 'captions',
    fetched_at timestamptz not null default now(),
    tsv        tsvector,
    primary key (video_id, language)
);

-- Índice GIN para full text search en español sobre el tsvector.
create index if not exists yt_transcripts_tsv_idx
    on yt_transcripts using gin (tsv);

-- Trigger que mantiene el tsvector actualizado en insert/update del texto.
create or replace function yt_transcripts_tsv_update() returns trigger as $$
begin
    new.tsv := to_tsvector('spanish', coalesce(new.text, ''));
    return new;
end;
$$ language plpgsql;

drop trigger if exists yt_transcripts_tsv_trg on yt_transcripts;
create trigger yt_transcripts_tsv_trg
    before insert or update of text on yt_transcripts
    for each row execute function yt_transcripts_tsv_update();
