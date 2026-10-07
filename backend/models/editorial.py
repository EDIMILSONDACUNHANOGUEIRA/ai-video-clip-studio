"""Versioned local analysis, transcripts and immutable editorial revisions."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from .entities import JSON_DOCUMENT, Base, UTCDateTime, utcnow


class Transcript(Base):
    __tablename__ = "transcripts"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"), unique=True)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.id"), index=True)
    status: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str | None] = mapped_column(String(20), nullable=True)
    language_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_metadata: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    quality: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    created_at: Mapped[Any] = mapped_column(UTCDateTime, default=utcnow)


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"
    __table_args__ = (
        UniqueConstraint("transcript_id", "ordinal", name="uq_segments_ordinal"),
        CheckConstraint("start_us >= 0 AND end_us > start_us", name="ck_segments_interval"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    transcript_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("transcripts.id"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    start_us: Mapped[int] = mapped_column(BigInteger)
    end_us: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text)
    avg_logprob: Mapped[float | None] = mapped_column(Float, nullable=True)
    no_speech_prob: Mapped[float | None] = mapped_column(Float, nullable=True)


class TranscriptWord(Base):
    __tablename__ = "transcript_words"
    __table_args__ = (
        UniqueConstraint("segment_id", "ordinal", name="uq_words_ordinal"),
        CheckConstraint("start_us >= 0 AND end_us > start_us", name="ck_words_interval"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    segment_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("transcript_segments.id"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    start_us: Mapped[int] = mapped_column(BigInteger)
    end_us: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text)
    probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    timestamp_source: Mapped[str] = mapped_column(String(40), default="asr_word")


class Scene(Base):
    __tablename__ = "scenes"
    __table_args__ = (
        CheckConstraint("start_us >= 0 AND end_us > start_us", name="ck_scenes_interval"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"), index=True)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.id"), index=True)
    start_us: Mapped[int] = mapped_column(BigInteger)
    end_us: Mapped[int] = mapped_column(BigInteger)
    change_score: Mapped[float] = mapped_column(Float, default=0)
    detector_version: Mapped[str] = mapped_column(String(60))


class ClipCandidate(Base):
    __tablename__ = "clip_candidates"
    __table_args__ = (
        CheckConstraint("start_us >= 0 AND end_us > start_us", name="ck_candidates_interval"),
        CheckConstraint(
            "score IS NULL OR (score >= 0 AND score <= 100)", name="ck_candidates_score"
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"), index=True)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.id"), index=True)
    start_us: Mapped[int] = mapped_column(BigInteger)
    end_us: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage: Mapped[float] = mapped_column(Float, default=0)
    explanation: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)


class Clip(Base):
    __tablename__ = "clips"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("projects.id"), index=True)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.id"), index=True)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"), index=True)
    candidate_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("clip_candidates.id"), unique=True)
    current_revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[Any] = mapped_column(UTCDateTime, default=utcnow)


class ClipRevision(Base):
    __tablename__ = "clip_revisions"
    __table_args__ = (UniqueConstraint("clip_id", "revision", name="uq_clip_revision"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    clip_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("clips.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    document: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT)
    created_at: Mapped[Any] = mapped_column(UTCDateTime, default=utcnow)


class RenderJob(Base):
    __tablename__ = "render_jobs"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    processing_job_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("processing_jobs.id"), index=True
    )
    clip_revision_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("clip_revisions.id"), index=True
    )
    artifact_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("media_artifacts.id"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(30), default="PENDING")
    created_at: Mapped[Any] = mapped_column(UTCDateTime, default=utcnow)
