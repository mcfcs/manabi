"""SQLAlchemy models — Phase 0/1 subset.

Later phases add: documents, document_pages, doc_elements, chunks,
chunk_embeddings, notes, artifacts, flashcards, quiz_*, citations.
Provenance and module isolation live in this module; see docs/plan.
"""

import enum
from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

EMBEDDING_DIM = 1024


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)


class Session(Base, TimestampMixin):
    __tablename__ = "sessions"

    # sha256 of the random session token; the raw token exists only in the cookie
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_sessions_expires_at", "expires_at"),)


class Course(Base, TimestampMixin):
    __tablename__ = "courses"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    instructor: Mapped[str | None] = mapped_column(String(255))
    term: Mapped[str | None] = mapped_column(String(64))
    accent_color: Mapped[str | None] = mapped_column(String(16))
    position: Mapped[int] = mapped_column(nullable=False, default=0)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    canvas_course_id: Mapped[int | None] = mapped_column(BigInteger)
    meeting_url: Mapped[str | None] = mapped_column(String(512))  # gmeet/zoom
    cover_image_path: Mapped[str | None] = mapped_column(String(1024))  # cosmetic card cover
    # Credit units — the weight this course carries in the term QPI.
    units: Mapped[float] = mapped_column(Float, nullable=False, default=3.0)
    # Absences allowed before the course is at risk. NULL = not recorded, which
    # reads differently from an allowance of zero.
    cut_allowance: Mapped[float | None] = mapped_column(Float)
    # This course's letter scheme: {"A": 93, "B+": 87, ...} for the six graded
    # letters (F is implicit, below D). NULL until taken from the syllabus.
    grade_cutoffs: Mapped[dict | None] = mapped_column(JSONB)
    # How the instructor writes quizzes — past questions + notes, pasted by
    # the student (0046). Quiz generation writes in this style.
    quiz_style: Mapped[str | None] = mapped_column(Text)

    modules: Mapped[list["Module"]] = relationship(
        back_populates="course", order_by="Module.position"
    )

    __table_args__ = (Index("ix_courses_user_id", "user_id"),)


class Module(Base, TimestampMixin):
    __tablename__ = "modules"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    course_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    position: Mapped[int] = mapped_column(nullable=False, default=0)
    # Staleness trigger: bumped on document add/remove/re-extract and note edits
    content_version: Mapped[int] = mapped_column(nullable=False, default=0)
    # Hidden "Course files" container (syllabus, COA, …) — excluded from
    # module lists; its documents default to no extraction / no AI.
    is_general: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Source Canvas module id when this module was cloned from Canvas — dedup key
    # so re-syncing updates in place instead of duplicating.
    canvas_module_id: Mapped[int | None] = mapped_column(BigInteger)

    course: Mapped[Course] = relationship(back_populates="modules")

    __table_args__ = (
        Index("ix_modules_course_id", "course_id"),
        Index("ix_modules_canvas_module_id", "canvas_module_id"),
    )


class CourseLink(Base, TimestampMixin):
    """An external resource link (Canvas ExternalUrl module-item, or a manually
    added URL). Links can't be AI-chunked — they're an openable reference list
    on the course / module."""

    __tablename__ = "course_links"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    course_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    module_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="CASCADE")
    )
    # Canvas module-item id — dedup key so re-sync upserts instead of duplicating.
    canvas_item_id: Mapped[int | None] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    position: Mapped[int] = mapped_column(nullable=False, default=0)

    __table_args__ = (
        Index("ix_course_links_course_id", "course_id"),
        Index(
            "uq_course_links_canvas_item",
            "course_id",
            "canvas_item_id",
            unique=True,
            postgresql_where=text("canvas_item_id IS NOT NULL"),
        ),
    )


class DocumentKind(enum.StrEnum):
    pdf = "pdf"
    pptx = "pptx"
    txt = "txt"


class ExtractStatus(enum.StrEnum):
    pending = "pending"
    processing = "processing"
    ready = "ready"
    failed = "failed"


class Document(Base, TimestampMixin):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    module_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[DocumentKind] = mapped_column(
        Enum(DocumentKind, name="document_kind"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    extract_status: Mapped[ExtractStatus] = mapped_column(
        Enum(ExtractStatus, name="extract_status"),
        nullable=False,
        default=ExtractStatus.pending,
    )
    # Pipeline checkpoint: last completed stage (parse/render/extract/persist/chunk)
    extract_stage: Mapped[str | None] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None] = mapped_column()
    # Per-material AI exclusion: enforced in retrieval SQL, not prompts
    ai_included: Mapped[bool] = mapped_column(nullable=False, default=True)
    # 'full' or 'render_only' (store + view pages, skip text extraction/AI)
    processing_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="full")
    # Two-page-spread handling: 'auto' (detect) | 'single' | 'spread' (force split).
    page_layout: Mapped[str] = mapped_column(String(8), nullable=False, default="auto")
    # What auto-detection concluded on the last extract: 'single' | 'spread' | None.
    detected_layout: Mapped[str | None] = mapped_column(String(8))
    # Origin URL when ingested from external content (a Canvas Page / discussion
    # / syllabus rendered to PDF) — lets re-sync update in place.
    source_url: Mapped[str | None] = mapped_column(String(1024))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="document", order_by="DocumentPage.page_no"
    )

    __table_args__ = (
        # Partial unique: a soft-deleted document must not block re-uploading
        # the same file (the dedup query also filters deleted_at IS NULL).
        Index(
            "uq_documents_module_hash",
            "module_id",
            "content_hash",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_documents_module_id", "module_id"),
    )


class DocumentPage(Base):
    __tablename__ = "document_pages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    page_no: Mapped[int] = mapped_column(nullable=False)  # 1-based
    title: Mapped[str | None] = mapped_column(String(512))
    speaker_notes: Mapped[str | None] = mapped_column(Text)
    # Sanitized rich text (<b>/<i>/<p>/<br> only). Native-layer styled text
    # where available; OCR-derived from doc_elements for scanned pages.
    text_html: Mapped[str | None] = mapped_column(Text)
    render_path: Mapped[str | None] = mapped_column(String(1024))
    thumb_path: Mapped[str | None] = mapped_column(String(1024))
    width: Mapped[int | None] = mapped_column()
    height: Mapped[int | None] = mapped_column()

    document: Mapped[Document] = relationship(back_populates="pages")

    __table_args__ = (
        UniqueConstraint("document_id", "page_no", name="uq_document_pages_doc_page"),
    )


class DocElement(Base):
    __tablename__ = "doc_elements"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    page_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("document_pages.id", ondelete="CASCADE")
    )
    order_index: Mapped[int] = mapped_column(nullable=False)
    element_type: Mapped[str] = mapped_column(String(32), nullable=False)
    text_content: Mapped[str | None] = mapped_column(Text)
    table_json: Mapped[dict | None] = mapped_column(JSONB)
    asset_path: Mapped[str | None] = mapped_column(String(1024))
    bbox: Mapped[dict | None] = mapped_column(JSONB)

    __table_args__ = (Index("ix_doc_elements_document_id", "document_id", "order_index"),)


class Chunk(Base, TimestampMixin):
    """Retrieval unit. module_id is DENORMALIZED on purpose — it is the
    module-isolation key every retrieval query filters on."""

    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    module_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    page_start: Mapped[int] = mapped_column(nullable=False)
    page_end: Mapped[int] = mapped_column(nullable=False)
    element_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    heading_path: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # tsv tsvector GENERATED column + GIN index exist in the DB (migration 0002)
    # but are intentionally not ORM-mapped; retrieval uses SQL directly.

    __table_args__ = (
        Index("ix_chunks_module_id", "module_id"),
        Index("ix_chunks_document_id", "document_id"),
    )


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"

    chunk_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(128), nullable=False)
    embedded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ArtifactType(enum.StrEnum):
    summary = "summary"
    flashcard_deck = "flashcard_deck"
    quiz = "quiz"
    lecture = "lecture"


class Artifact(Base, TimestampMixin):
    """An AI-generated study object. Lineage: artifact → citations →
    chunks → pages → documents → modules → courses."""

    __tablename__ = "artifacts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    module_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="CASCADE"), nullable=False
    )
    artifact_type: Mapped[ArtifactType] = mapped_column(
        Enum(ArtifactType, name="artifact_type"), nullable=False
    )
    scope_module_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    source_chunk_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    module_version_at_gen: Mapped[int] = mapped_column(nullable=False)
    job_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("jobs.id", ondelete="SET NULL")
    )
    # Scoped/custom generation provenance. None scope arrays = whole module;
    # generation_mode None (legacy rows) reads as "sources".
    scope_document_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    scope_note_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    instructions: Mapped[str | None] = mapped_column(Text)
    generation_mode: Mapped[str | None] = mapped_column(String(16))  # sources|exercise
    # Flashcard decks only: whether this deck's cards feed the SRS review queue.
    review_enabled: Mapped[bool | None] = mapped_column()

    __table_args__ = (Index("ix_artifacts_module_type", "module_id", "artifact_type"),)


class FlashcardStatus(enum.StrEnum):
    active = "active"
    suspended = "suspended"


class Flashcard(Base, TimestampMixin):
    __tablename__ = "flashcards"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    ord: Mapped[int] = mapped_column(nullable=False, default=0)
    front: Mapped[str] = mapped_column(Text, nullable=False)
    back: Mapped[str] = mapped_column(Text, nullable=False)
    edited: Mapped[bool] = mapped_column(nullable=False, default=False)
    status: Mapped[FlashcardStatus] = mapped_column(
        Enum(FlashcardStatus, name="flashcard_status"),
        nullable=False,
        default=FlashcardStatus.active,
    )

    __table_args__ = (Index("ix_flashcards_artifact_id", "artifact_id"),)


class QuizQuestion(Base):
    __tablename__ = "quiz_questions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    ord: Mapped[int] = mapped_column(nullable=False, default=0)
    qtype: Mapped[str] = mapped_column(String(16), nullable=False)  # mcq|tf|short
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list | None] = mapped_column(JSONB)  # mcq choices
    answer: Mapped[dict] = mapped_column(JSONB, nullable=False)
    explanation: Mapped[str | None] = mapped_column(Text)
    # What the question tests ("pointer arithmetic") and the module it was
    # written from — the axes an exam result is broken down by (0041).
    topic: Mapped[str | None] = mapped_column(String(120))
    module_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="SET NULL")
    )

    __table_args__ = (Index("ix_quiz_questions_artifact_id", "artifact_id"),)


class StudyPlan(Base, TimestampMixin):
    """A named, scoped study path inside a course (0042). Its tests are quiz
    artifacts tagged `content.plan_id`; NULL document_ids = every material of
    the chosen modules, NULL types = chosen from the material's shape."""

    __tablename__ = "study_plans"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    course_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    position: Mapped[int] = mapped_column(nullable=False, default=0)
    module_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    document_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    types: Mapped[list[str] | None] = mapped_column(ARRAY(String(16)))
    type_mix: Mapped[dict | None] = mapped_column(JSONB)
    focus: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_study_plans_course_id", "course_id"),)


class PracticeProblem(Base, TimestampMixin):
    """A judged practice problem (0044): HackerRank-style code (stdin →
    stdout) or a theory task (write a grammar / regex / DFA).

    The model writes the statement, a reference solution and test INPUTS;
    the expected outputs come from running the reference (code) or from
    membership in the reference language (theory), never from the model. A
    problem whose reference fails its own validation never becomes `ready`.
    `tests` and `reference` are hidden from the student until solved."""

    __tablename__ = "practice_problems"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    course_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE")
    )
    module_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="SET NULL")
    )
    plan_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("study_plans.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # code|grammar|regex|dfa
    language: Mapped[str | None] = mapped_column(String(16))  # c|cpp|python (code only)
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="Practice problem")
    topic: Mapped[str | None] = mapped_column(Text)
    difficulty: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="materials")
    statement: Mapped[str] = mapped_column(Text, nullable=False, default="")
    spec: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    samples: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    tests: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    reference: Mapped[str] = mapped_column(Text, nullable=False, default="")
    time_limit_ms: Mapped[int] = mapped_column(nullable=False, default=2000)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="generating")
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(nullable=False, default=0)
    model_name: Mapped[str | None] = mapped_column(String(128))
    source_chunk_ids: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), nullable=False, default=list
    )
    job_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("jobs.id", ondelete="SET NULL")
    )
    solved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_practice_problems_user", "user_id"),
        Index("ix_practice_problems_course", "course_id"),
    )


class PracticeSubmission(Base, TimestampMixin):
    """One Run (samples) or Submit (hidden tests) of a practice problem."""

    __tablename__ = "practice_submissions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    problem_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("practice_problems.id", ondelete="CASCADE"), nullable=False
    )
    mode: Mapped[str] = mapped_column(String(8), nullable=False)  # run|submit
    language: Mapped[str | None] = mapped_column(String(16))
    code: Mapped[str] = mapped_column(Text, nullable=False)
    verdict: Mapped[str] = mapped_column(String(24), nullable=False)
    passed: Mapped[int] = mapped_column(nullable=False, default=0)
    total: Mapped[int] = mapped_column(nullable=False, default=0)
    results: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    __table_args__ = (Index("ix_practice_submissions_problem", "problem_id"),)


class QuizAttempt(Base, TimestampMixin):
    __tablename__ = "quiz_attempts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responses: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    score: Mapped[float | None] = mapped_column()

    __table_args__ = (Index("ix_quiz_attempts_artifact_id", "artifact_id"),)


class CitationStatus(enum.StrEnum):
    verified = "verified"
    weak = "weak"
    source_removed = "source_removed"


class Citation(Base):
    """Provenance edge from an artifact item to a chunk. Denormalized doc
    title/pages keep the label renderable after the chunk is deleted."""

    __tablename__ = "citations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    item_ref: Mapped[str] = mapped_column(String(64), nullable=False)  # 'sec:0:block:2'
    chunk_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("chunks.id", ondelete="SET NULL")
    )
    # Elements within the chunk that actually support this claim (precise
    # highlight targets); NULL = fall back to all chunk elements
    element_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    document_id: Mapped[int | None] = mapped_column(BigInteger)
    document_title: Mapped[str] = mapped_column(String(512), nullable=False)
    page_start: Mapped[int | None] = mapped_column()
    page_end: Mapped[int | None] = mapped_column()
    quote_excerpt: Mapped[str | None] = mapped_column(Text)
    support_score: Mapped[float | None] = mapped_column()
    status: Mapped[CitationStatus] = mapped_column(
        Enum(CitationStatus, name="citation_status"),
        nullable=False,
        default=CitationStatus.verified,
    )

    __table_args__ = (
        Index("ix_citations_artifact_id", "artifact_id"),
        Index("ix_citations_chunk_id", "chunk_id"),
    )


class Note(Base, TimestampMixin):
    """User-authored — never cascaded by any document/AI operation."""

    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    module_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("modules.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="Notes")
    position: Mapped[int] = mapped_column(nullable=False, default=0)
    pm_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    plain_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_notes_module_id", "module_id"),)


class NoteSnapshot(Base, TimestampMixin):
    __tablename__ = "note_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    note_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("notes.id", ondelete="CASCADE"), nullable=False
    )
    pm_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class Annotation(Base, TimestampMixin):
    """User highlight (+ optional note) on a document's extracted text.
    Anchored by exact quote + page number — resilient to re-renders; if the
    text is later re-extracted and the quote no longer matches, the
    annotation surfaces as 'unanchored' instead of being lost."""

    __tablename__ = "annotations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    page_no: Mapped[int] = mapped_column(nullable=False)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str] = mapped_column(String(16), nullable=False, default="yellow")

    __table_args__ = (Index("ix_annotations_document_id", "document_id"),)


class SummaryHighlight(Base, TimestampMixin):
    """User highlight (+ optional note) on a summary artifact's prose. Anchored
    by exact quote (re-found in the rendered blocks) — the summary analogue of
    Annotation, which is document/page-anchored and so can't cover an artifact."""

    __tablename__ = "summary_highlights"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str] = mapped_column(String(16), nullable=False, default="yellow")

    __table_args__ = (Index("ix_summary_highlights_artifact_id", "artifact_id"),)


class ChatThread(Base, TimestampMixin):
    """Chat conversations. Per-module (module_id set) OR general/personal
    (module_id NULL — the "Manabi AI" assistant). Ownership is by user_id so
    both kinds share one ownership check."""

    __tablename__ = "chat_threads"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # Owner — set on both module and general threads (general threads have no
    # module to derive it from).
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # NULL = a general/assistant thread (not tied to a module).
    module_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="CASCADE")
    )
    # Teacher persona (Steven) — changes voice, never grounding
    teacher_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    # Material scope: NULL = all module materials, [] = none of that kind.
    scope_document_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    scope_note_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    # General-assistant cross-module material scope: NULL/[] = none forced.
    scope_module_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    # General assistant: auto-scan the user's materials when the question is
    # relevant (cosine-gated), instead of never scanning by default.
    auto_materials: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # General assistant: per-chat model override (NULL = use the global
    # general_chat_model, else the node's effective_chat_model). Never applied to
    # module threads.
    model_override: Mapped[str | None] = mapped_column(String(128))
    # True = strict material-first grounding; False = material + free reasoning.
    strict_grounding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Viewer-originated "discussion": the passage/page this thread is about.
    source_document_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_page: Mapped[int | None] = mapped_column()
    # Multi-page "Ask about pages 1-3, 5": the exact pages that ground this
    # thread. NULL = single-page/passage (use source_page/source_quote).
    source_pages: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    source_quote: Mapped[str | None] = mapped_column(Text)
    # Rolling recap of the turns that no longer fit the prompt window (written
    # by the chat model once a thread outgrows it) and the last message id it
    # covers. Shown to the user as "Earlier in this thread".
    summary: Mapped[str | None] = mapped_column(Text)
    summary_upto_id: Mapped[int | None] = mapped_column(BigInteger)

    __table_args__ = (
        Index("ix_chat_threads_module_id", "module_id"),
        Index("ix_chat_threads_user_id", "user_id"),
    )


class ChatRole(enum.StrEnum):
    user = "user"
    assistant = "assistant"


class ChatMessage(Base, TimestampMixin):
    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    thread_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chat_threads.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[ChatRole] = mapped_column(Enum(ChatRole, name="chat_role"), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # grounded=True: answered from module materials (citations present).
    # general_knowledge=True: sources didn't cover it; model knowledge used,
    # clearly labeled in the UI.
    grounded: Mapped[bool] = mapped_column(nullable=False, default=True)
    general_knowledge: Mapped[bool] = mapped_column(nullable=False, default=False)
    citations: Mapped[list | None] = mapped_column(JSONB)  # snapshot list
    # An assistant-proposed action (Steven "takes actions"): {kind, status,
    # summary, params, result?}. NULL = a normal message. Nothing executes until
    # the user confirms — the server re-reads this to run it.
    action: Mapped[dict | None] = mapped_column(JSONB)
    job_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("jobs.id", ondelete="SET NULL")
    )

    __table_args__ = (Index("ix_chat_messages_thread_id", "thread_id"),)


class JobQueue(enum.StrEnum):
    cpu = "cpu"
    gpu = "gpu"


class JobStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


class Job(Base, TimestampMixin):
    """App-facing job record; Procrastinate's own tables stay internal."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    queue: Mapped[JobQueue] = mapped_column(Enum(JobQueue, name="job_queue"), nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, name="job_status"), nullable=False, default=JobStatus.queued
    )
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON)
    progress_pct: Mapped[int | None] = mapped_column()
    progress_note: Mapped[str | None] = mapped_column(String(255))
    # Rolling tail of the model's streamed output while generating
    preview: Mapped[str | None] = mapped_column(Text)
    procrastinate_job_id: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None] = mapped_column(Text)
    module_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("modules.id", ondelete="SET NULL")
    )
    document_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_jobs_status_created_at", "status", "created_at"),
        Index("ix_jobs_module_id", "module_id"),
    )


class AINodeHeartbeat(Base):
    """Freshness of this row is the 'AI ● online' signal — no health-probe protocol."""

    __tablename__ = "ai_node_heartbeats"

    worker_name: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    gpu_info: Mapped[dict | None] = mapped_column(JSON)


# ── Increment 9: schedule, calendar, tasks, push ──────────────────────────
# Timezone rule: calendar-shaped data stores naive local (Asia/Manila) values
# as DATE + minutes-since-midnight INT columns. Audit fields (done_at, …)
# stay timestamptz. Conversions happen only at boundaries (Canvas, Google).


class Schedule(Base, TimestampMixin):
    """Named schedule group (Class schedule, Internship, ...)."""

    __tablename__ = "schedules"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    position: Mapped[int] = mapped_column(nullable=False, default=0)


class ScheduleBlock(Base, TimestampMixin):
    """One entry of a schedule: course-linked or free-label, timed or TBA
    (day_of_week/start/end NULL)."""

    __tablename__ = "schedule_blocks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    schedule_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("schedules.id", ondelete="CASCADE"), nullable=False
    )
    course_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE")
    )
    label: Mapped[str | None] = mapped_column(String(128))  # used when no course
    color: Mapped[str | None] = mapped_column(String(16))
    day_of_week: Mapped[int | None] = mapped_column(SmallInteger)  # 0=Mon, NULL=TBA
    start_minute: Mapped[int | None] = mapped_column()
    end_minute: Mapped[int | None] = mapped_column()
    location: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        Index("ix_schedule_blocks_course_id", "course_id"),
        CheckConstraint(
            "start_minute IS NULL OR end_minute IS NULL OR end_minute > start_minute",
            name="ck_schedule_block_range",
        ),
    )


class CutEntry(Base, TimestampMixin):
    """A self-tracked class absence ("cut") or late. A late consumes 0.5 of a
    cut; totals are computed at read time, never stored."""

    __tablename__ = "cut_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    course_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)  # naive Manila date
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # cut | late
    reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_cut_entries_course_id", "course_id"),)


class ClassRoundup(Base, TimestampMixin):
    """What happened in one class meeting, written by the student that
    evening (0045): one note per course per day. Shown on the calendar and
    the course's class log, and read by Steven's briefing."""

    __tablename__ = "class_roundups"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    course_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)  # naive Manila date
    text: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("course_id", "date", name="uq_class_roundups_course_date"),
        Index("ix_class_roundups_date", "date"),
    )


class Pronunciation(Base, TimestampMixin):
    """How Steven says one term in a course (0047): "Quimpo" → "Keem Poe".
    `say` is fed to the voice in place of the term (manabi_core.pronounce);
    the transcript keeps the real word. source: "auto" (learned when a
    reading was narrated) or "user" (typed or corrected on the course page).
    `match` is how close the voice's actual sounds came to the intended ones
    (1 = exact) — low ones are worth a listen."""

    __tablename__ = "pronunciations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    course_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    term: Mapped[str] = mapped_column(String(80), nullable=False)
    say: Mapped[str] = mapped_column(String(160), nullable=False)
    source: Mapped[str] = mapped_column(String(8), nullable=False, default="auto")
    match: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("course_id", "term", name="uq_pronunciations_course_term"),)


class GradeComponent(Base, TimestampMixin):
    """One weighted section of a course's syllabus breakdown ("Quizzes 30%").

    Weights are the syllabus', not Canvas's — Canvas group weights are unset on
    most courses. A component with nothing graded is left out of the standing
    and the rest are renormalised (manabi_server.grades)."""

    __tablename__ = "grade_components"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    course_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    weight: Mapped[float] = mapped_column(Float, nullable=False)  # percent of the final grade
    position: Mapped[int] = mapped_column(nullable=False, default=0)

    items: Mapped[list["GradeItem"]] = relationship(
        back_populates="component",
        order_by="GradeItem.position, GradeItem.id",
        cascade="all, delete-orphan",
    )

    __table_args__ = (Index("ix_grade_components_course", "course_id"),)


class GradeItem(Base, TimestampMixin):
    """One score inside a component: points (earned/possible) or a straight
    percent. `earned is None` on a points row means it is not graded yet, so it
    is shown but excluded from the average. Optionally mirrors a Canvas
    assignment, whose score is refreshed on sync."""

    __tablename__ = "grade_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    component_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("grade_components.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    earned: Mapped[float | None] = mapped_column(Float)
    possible: Mapped[float | None] = mapped_column(Float)
    percent: Mapped[float | None] = mapped_column(Float)  # instead of points
    canvas_assignment_id: Mapped[int | None] = mapped_column(BigInteger)
    position: Mapped[int] = mapped_column(nullable=False, default=0)

    component: Mapped["GradeComponent"] = relationship(back_populates="items")

    __table_args__ = (
        Index("ix_grade_items_component", "component_id"),
        Index(
            "uq_grade_items_canvas",
            "component_id",
            "canvas_assignment_id",
            unique=True,
            postgresql_where=text("canvas_assignment_id IS NOT NULL"),
        ),
    )


class AppSettings(Base):
    """Single-row app configuration (id always 1)."""

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    semester_start: Mapped[date] = mapped_column(Date, nullable=False)
    semester_end: Mapped[date] = mapped_column(Date, nullable=False)
    gcal_ics_url: Mapped[str | None] = mapped_column(Text)
    gcal_last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gcal_last_error: Mapped[str | None] = mapped_column(Text)
    class_reminders: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_announcement_id: Mapped[int | None] = mapped_column(BigInteger)
    canvas_last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    canvas_last_error: Mapped[str | None] = mapped_column(Text)
    # Canvas token pasted in Settings; wins over .env. NULL = use .env. Never
    # sent to the browser (Settings shows the last four characters).
    canvas_access_token: Mapped[str | None] = mapped_column(Text)
    # Last good sync before Canvas calls started failing; cleared by Backfill
    # (or by the next good sync when the gap was under an hour). NULL = none owed.
    canvas_backfill_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Auto-play Steven's voice for chat replies (default off; per-device toggle
    # in the chat UI overrides this for the session).
    chat_autovoice: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Steven narrates readings: PDFs are scripted + synthesized after parsing
    # (never auto-played); the viewer shows a Listen bar.
    narration_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Ollama model for the general "Manabi AI" assistant. NULL = fall back to the
    # worker's effective_chat_model. Does NOT affect per-module chat.
    general_chat_model: Mapped[str | None] = mapped_column(String(128))
    # Manila date of the most recent daily briefing produced (Steven's "good day"
    # digest). NULL = never. Gates once-per-day generation on assistant open.
    last_briefing_date: Mapped[date | None] = mapped_column(Date)
    # Hide every grade figure behind a blur (click to reveal). Default off.
    grades_hidden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class CalendarEvent(Base, TimestampMixin):
    """User-created event: one-off or weekly-repeating until a date."""

    __tablename__ = "calendar_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    course_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="SET NULL")
    )
    # Categorize under a schedule group (e.g. Internship) instead of a course —
    # the event then takes that schedule's color and filter.
    schedule_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("schedules.id", ondelete="SET NULL")
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)
    start_minute: Mapped[int | None] = mapped_column()  # both NULL = all-day
    end_minute: Mapped[int | None] = mapped_column()
    repeat_weekly: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    repeat_until: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (Index("ix_calendar_events_date", "date"),)


class DayMark(Base):
    """Per-date location declaration. For classes: whole day (course_id NULL) or
    one course, mode sync|async. For a labeled schedule block (block_id set,
    e.g. an internship): mode rto|wfh."""

    __tablename__ = "day_marks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    course_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="CASCADE")
    )
    # Set instead of course_id when the mark targets a non-course schedule block
    # (internship / org duty) — its RTO/WFH state for that date.
    block_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("schedule_blocks.id", ondelete="CASCADE")
    )
    mode: Mapped[str] = mapped_column(String(8), nullable=False)  # sync|async|rto|wfh
    note: Mapped[str | None] = mapped_column(String(255))

    __table_args__ = (
        UniqueConstraint(
            "date",
            "course_id",
            "block_id",
            name="uq_day_marks_date_course",
            postgresql_nulls_not_distinct=True,
        ),
    )


class CanvasCalendarEvent(Base):
    """Read-only cache of the student's Canvas calendar events — linked courses,
    their own calendar and their groups' (where a Scheduler booking for a group
    lands). Rewritten on every Canvas sync; served beside the Google events."""

    __tablename__ = "canvas_calendar_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    canvas_event_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    course_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="SET NULL")
    )
    context_code: Mapped[str] = mapped_column(String(64), nullable=False)
    appointment_group_id: Mapped[int | None] = mapped_column(BigInteger)
    date: Mapped[date] = mapped_column(Date, nullable=False)  # Manila
    start_minute: Mapped[int | None] = mapped_column()  # NULL = all-day
    end_minute: Mapped[int | None] = mapped_column()
    location: Mapped[str | None] = mapped_column(String(255))
    html_url: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_canvas_calendar_events_date", "date"),
        Index("ix_canvas_calendar_events_course", "course_id"),
    )


class GcalEvent(Base):
    """Read-only cache of the user's Google Calendar (secret ICS feed).
    Wiped and rewritten on every fetch — never edited locally."""

    __tablename__ = "gcal_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    uid: Mapped[str] = mapped_column(String(512), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    calendar: Mapped[str | None] = mapped_column(String(128))  # source feed name
    date: Mapped[date] = mapped_column(Date, nullable=False)
    start_minute: Mapped[int | None] = mapped_column()  # NULL = all-day
    end_minute: Mapped[int | None] = mapped_column()
    location: Mapped[str | None] = mapped_column(String(255))
    organizer: Mapped[str | None] = mapped_column(String(255))
    # [{name, status}] — status: accepted | declined | tentative | needs-action
    attendees: Mapped[list | None] = mapped_column(JSONB)
    # This user's PARTSTAT (matched by the feed-owner email in the ICS URL)
    my_status: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (Index("ix_gcal_events_date", "date"),)


class StudyTask(Base, TimestampMixin):
    """User task, optionally imported from a Canvas assignment."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    course_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("courses.id", ondelete="SET NULL")
    )
    due_date: Mapped[date | None] = mapped_column(Date)
    due_minute: Mapped[int | None] = mapped_column()
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who set done_at: 'manual' (the user ticked/unticked it) | 'canvas' (the
    # sync closed it because Canvas reported a submission). NULL = never set.
    done_source: Mapped[str | None] = mapped_column(String(16))
    # Latch: Canvas's "done" state has already been applied once. While it is
    # set the sync leaves done_at alone, so a manual un-check survives re-syncs;
    # it clears when Canvas stops saying done (redo request).
    canvas_done_seen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    canvas_assignment_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    # A Canvas Scheduler sheet still waiting for a booking ("Sign up for a slot")
    canvas_appointment_group_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_tasks_due_date", "due_date"),)


class PushSubscription(Base, TimestampMixin):
    """Web Push subscription (one row per browser/device install)."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    endpoint: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    p256dh: Mapped[str] = mapped_column(String(255), nullable=False)
    auth: Mapped[str] = mapped_column(String(255), nullable=False)
    user_agent: Mapped[str | None] = mapped_column(String(255))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ── Increment 10: teacher voice + spaced repetition ───────────────────────


class LectureAudio(Base, TimestampMixin):
    """Synthesized narration for one lecture segment (worker → Postgres →
    app server; the GPU worker has no file path to app storage)."""

    __tablename__ = "lecture_audio"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    segment_index: Mapped[int] = mapped_column(nullable=False)
    audio: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_ms: Mapped[int] = mapped_column(nullable=False)
    voice: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (
        UniqueConstraint("artifact_id", "segment_index", name="uq_lecture_audio_segment"),
    )


class LectureCheckpointResult(Base):
    """The student's answer to an in-lecture checkpoint question."""

    __tablename__ = "lecture_checkpoint_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    segment_index: Mapped[int] = mapped_column(nullable=False)
    correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    answered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_checkpoint_results_artifact", "artifact_id", "segment_index"),)


class CardReview(Base):
    """SM-2-lite scheduling state, one row per flashcard."""

    __tablename__ = "card_reviews"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    flashcard_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("flashcards.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    interval_days: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    ease: Mapped[float] = mapped_column(Float, nullable=False, default=2.5)
    reps: Mapped[int] = mapped_column(nullable=False, default=0)
    lapses: Mapped[int] = mapped_column(nullable=False, default=0)
    last_rating: Mapped[str | None] = mapped_column(String(8))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Snapshot of the row before the last rating ({"new": true} when the last
    # rating created it) — one-level undo. Cleared once undone.
    prev_state: Mapped[dict | None] = mapped_column(JSONB)
    # Auto-suspended after LEECH_LAPSES lapses; reset from the Leeches panel.
    is_leech: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (Index("ix_card_reviews_due", "due_date"),)


class SpeechClip(Base, TimestampMixin):
    """Synthesized audio for one chat message (teacher voice replies)."""

    __tablename__ = "speech_clips"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_message_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    audio: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_ms: Mapped[int] = mapped_column(nullable=False)
    voice: Mapped[str] = mapped_column(String(64), nullable=False)


class VoicePreview(Base, TimestampMixin):
    """Voice-lab A/B sample: one line rendered by one voice variant."""

    __tablename__ = "voice_previews"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    variant: Mapped[str] = mapped_column(String(16), nullable=False)  # base|tuned
    text: Mapped[str] = mapped_column(String(500), nullable=False)
    audio: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_ms: Mapped[int] = mapped_column(nullable=False)

    __table_args__ = (UniqueConstraint("variant", "text", name="uq_voice_previews_variant_text"),)


class Narration(Base, TimestampMixin):
    """Steven's reading of one document: status of the recording plus the
    options the script was built with. Segments hold the audio."""

    __tablename__ = "narrations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    # scripted → synthesizing → ready | failed
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="scripted")
    options: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    script_version: Mapped[int] = mapped_column(nullable=False, default=1)
    error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class NarrationSegment(Base):
    """One spoken paragraph/heading of a narration. `text` is what the reader
    sees, `spoken_text` what the synthesizer said; audio is filled in per
    segment as the GPU worker progresses (mono MP3 bytes)."""

    __tablename__ = "narration_segments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    narration_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("narrations.id", ondelete="CASCADE"), nullable=False
    )
    ord: Mapped[int] = mapped_column(nullable=False)
    page_no: Mapped[int] = mapped_column(nullable=False)
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # title|abstract|heading|paragraph|caption
    text: Mapped[str] = mapped_column(Text, nullable=False)
    spoken_text: Mapped[str] = mapped_column(Text, nullable=False)
    audio: Mapped[bytes | None] = mapped_column(LargeBinary)
    mime: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int | None] = mapped_column()
    voice: Mapped[str | None] = mapped_column(String(64))
    # Start time (ms) of each whitespace token of `text` in the audio (0048),
    # for word highlighting while Steven reads. NULL until aligned.
    # none_as_null: a carried-over None must stay SQL NULL — JSON null hid
    # every paragraph from the backfill that looks for NULL.
    word_times: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (
        UniqueConstraint("narration_id", "ord", name="uq_narration_segments_ord"),
        Index("ix_narration_segments_narration", "narration_id"),
    )


class AIFeedbackKind(enum.StrEnum):
    question_regenerated = "question_regenerated"  # user rejected a quiz question
    answer_disputed = "answer_disputed"  # user challenged a stored answer
    card_edited = "card_edited"  # user rewrote a generated flashcard


class AIFeedback(Base, TimestampMixin):
    """A judgement the owner made about generated output, with the output that
    was rejected kept alongside what replaced it.

    Every one of these signals used to be destroyed at the moment it was
    created: regenerating a quiz question overwrote the question in place and
    deleted its citations, a dispute verdict landed in `jobs.result` with no
    reference back to the question, and `flashcards.edited` was a bare boolean
    with no record of the text it replaced. They are the only labels in the
    system that say "the model got this wrong", and they are not
    reconstructible after the fact — hence recording them now, well before
    anything consumes them.

    `rejected` / `preferred` are deliberately loose JSON: the shape differs per
    kind, and this table is an append-only log, not something the app reads
    back to render a screen.
    """

    __tablename__ = "ai_feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[AIFeedbackKind] = mapped_column(
        Enum(AIFeedbackKind, name="ai_feedback_kind"), nullable=False
    )
    # Ownership follows the artifact up to its course, as everywhere else.
    artifact_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("artifacts.id", ondelete="CASCADE")
    )
    question_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("quiz_questions.id", ondelete="SET NULL")
    )
    flashcard_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("flashcards.id", ondelete="SET NULL")
    )
    rejected: Mapped[dict | None] = mapped_column(JSONB)
    preferred: Mapped[dict | None] = mapped_column(JSONB)
    # The generation config that produced the rejected output, so a later
    # comparison can attribute it. Artifact stores only model + prompt version.
    model_name: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (Index("ix_ai_feedback_kind_created", "kind", "created_at"),)
