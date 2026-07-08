"""Tipos de retorno compartidos entre youtube_client, cache y server."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class TranscriptSegment:
    text: str
    start: float
    duration: float


@dataclass
class TranscriptResult:
    video_id: str
    language: str
    text: str
    source: str  # "captions" | "whisper" | "cache"
    segments: list[TranscriptSegment] = field(default_factory=list)

    def to_dict(self, include_segments: bool = False) -> dict:
        data = {
            "video_id": self.video_id,
            "language": self.language,
            "text": self.text,
            "source": self.source,
        }
        if include_segments:
            data["segments"] = [asdict(s) for s in self.segments]
        return data


@dataclass
class VideoInfo:
    video_id: str
    title: str
    channel_handle: str
    upload_date: str | None = None  # ISO "YYYY-MM-DD" o None (flat playlist no siempre la trae)
    duration_seconds: int | None = None

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"

    def to_dict(self) -> dict:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "channel_handle": self.channel_handle,
            "upload_date": self.upload_date,
            "duration": self.duration_seconds,
            "url": self.url,
        }


@dataclass
class ChannelSummary:
    channel_handle: str
    cached_videos: int
    videos_with_transcript: int
    oldest_upload_date: str | None
    newest_upload_date: str | None

    def to_dict(self) -> dict:
        return {
            "channel_handle": self.channel_handle,
            "cached_videos": self.cached_videos,
            "videos_with_transcript": self.videos_with_transcript,
            "transcripts_pending": self.cached_videos - self.videos_with_transcript,
            "oldest_upload_date": self.oldest_upload_date,
            "newest_upload_date": self.newest_upload_date,
        }
