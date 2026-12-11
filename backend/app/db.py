"""Settings, database engine, and models (workspaces, documents, chunks with pgvector)."""
import ssl
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import re
import uuid
from datetime import datetime, timezone

from pgvector.sqlalchemy import Vector
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    select,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    allowed_origins: str = "http://localhost:5173"
    max_upload_mb: int = 20
    max_pages: int = 300
    embed_model: str = "BAAI/bge-small-en-v1.5"
    embed_dim: int = 384
    chunk_size: int = 1000
    chunk_overlap: int = 150
    rerank_enabled: bool = True
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    local_storage_dir: str = "uploads"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "auto"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""


settings = Settings()


def _normalize_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        url = url.replace("postgresql+psycopg://", "postgresql+pg8000://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+pg8000://", 1)
    elif url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+pg8000://", 1)

    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query)
        if k not in ("sslmode", "channel_binding")
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

_needs_ssl = "sslmode=" in settings.database_url and "sslmode=disable" not in settings.database_url

engine = create_engine(
    _normalize_url(settings.database_url),
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=5,
    connect_args={"ssl_context": ssl.create_default_context()} if _needs_ssl else {},   
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def _now() -> datetime: 
    return datetime.now(timezone.utc)


def slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or "workspace").lower()).strip("-") or "workspace"
    return f"{base[:40]}-{uuid.uuid4().hex[:6]}"


class Base(DeclarativeBase):
    pass


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    created_by: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    members: Mapped[list["WorkspaceMember"]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan", passive_deletes=True
    )


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id", name="uq_ws_member_user"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(20), default="member")  # viewer | member | admin | owner
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    workspace: Mapped["Workspace"] = relationship(back_populates="members")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    workspace_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="processing")  # processing | ready | failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    page: Mapped[int] = mapped_column(Integer)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(settings.embed_dim))

    document: Mapped["Document"] = relationship(back_populates="chunks")


def _backfill_workspaces(conn) -> None:
    """Ensure every existing user has a workspace and existing docs/chunks/chats are linked."""
    users = conn.execute(text("SELECT id, name, email FROM users")).all()
    user_ws_map: dict[str, str] = {}

    for u in users:
        existing_ws = conn.execute(
            text(
                "SELECT workspace_id FROM workspace_members "
                "WHERE user_id = :uid ORDER BY id ASC LIMIT 1"
            ),
            {"uid": u.id},
        ).scalar()
        if existing_ws:
            user_ws_map[u.id] = existing_ws
            continue

        ws_id = str(uuid.uuid4())
        label = (u.name or u.email.split("@")[0] or "Personal").strip()
        ws_name = f"{label[:90]}'s Workspace"
        ws_slug = slugify(ws_name)
        conn.execute(
            text(
                "INSERT INTO workspaces (id, name, slug, created_by, created_at) "
                "VALUES (:id, :name, :slug, :uid, :now)"
            ),
            {"id": ws_id, "name": ws_name, "slug": ws_slug, "uid": u.id, "now": _now()},
        )
        conn.execute(
            text(
                "INSERT INTO workspace_members (workspace_id, user_id, role, created_at) "
                "VALUES (:ws_id, :uid, 'owner', :now)"
            ),
            {"ws_id": ws_id, "uid": u.id, "now": _now()},
        )
        user_ws_map[u.id] = ws_id

    default_fallback_ws = next(iter(user_ws_map.values()), None)
    if not default_fallback_ws:
        return

    for uid, ws_id in user_ws_map.items():
        conn.execute(
            text("UPDATE documents SET workspace_id = :ws_id WHERE owner_id = :uid AND (workspace_id IS NULL OR workspace_id = '')"),
            {"ws_id": ws_id, "uid": uid},
        )
        conn.execute(
            text("UPDATE chunks SET workspace_id = :ws_id WHERE owner_id = :uid AND (workspace_id IS NULL OR workspace_id = '')"),
            {"ws_id": ws_id, "uid": uid},
        )
        has_conv_ws = conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'conversations' AND column_name = 'workspace_id'"
            )
        ).first()
        if has_conv_ws:
            conn.execute(
                text("UPDATE conversations SET workspace_id = :ws_id WHERE user_id = :uid AND (workspace_id IS NULL OR workspace_id = '')"),
                {"ws_id": ws_id, "uid": uid},
            )

    conn.execute(
        text("UPDATE documents SET workspace_id = :ws WHERE workspace_id IS NULL OR workspace_id = ''"),
        {"ws": default_fallback_ws},
    )
    conn.execute(
        text("UPDATE chunks SET workspace_id = :ws WHERE workspace_id IS NULL OR workspace_id = ''"),
        {"ws": default_fallback_ws},
    )


def init_db() -> None:
    """Create pgvector extension, tables, indexes, and backfill multi-tenant columns."""
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(conn)

        conn.execute(
            text("ALTER TABLE documents ADD COLUMN IF NOT EXISTS workspace_id VARCHAR(36)")
        )
        conn.execute(
            text("ALTER TABLE chunks ADD COLUMN IF NOT EXISTS workspace_id VARCHAR(36)")
        )
        conn.execute(
            text("ALTER TABLE documents ADD COLUMN IF NOT EXISTS storage_key VARCHAR(500)")
        )
        conn.execute(
            text("ALTER TABLE documents ADD COLUMN IF NOT EXISTS content_type VARCHAR(120)")
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw "
                "ON chunks USING hnsw (embedding vector_cosine_ops)"
            )
        )
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_documents_workspace_id ON documents (workspace_id)")
        )
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_chunks_workspace_id ON chunks (workspace_id)")
        )

        has_users = conn.execute(
            text(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name = 'users'"
            )
        ).first()
        if has_users:
            _backfill_workspaces(conn)


def ensure_user_default_workspace(db, user_id: str, label: str = "My") -> Workspace:
    existing_id = db.scalar(
        select(WorkspaceMember.workspace_id)
        .where(WorkspaceMember.user_id == user_id)
        .order_by(WorkspaceMember.id.asc())
        .limit(1)
    )
    if existing_id:
        ws = db.get(Workspace, existing_id)
        if ws:
            return ws

    clean_label = (label or "My").strip()[:90]
    ws = Workspace(
        name=f"{clean_label}'s Workspace",
        slug=slugify(clean_label),
        created_by=user_id,
    )
    db.add(ws)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user_id, role="owner"))
    db.flush()
    return ws