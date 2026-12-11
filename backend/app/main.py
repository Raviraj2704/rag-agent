"""Day 1 - FastAPI app: upload, list, status, delete, health, and a quick search test."""
import json
import logging
import mimetypes
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.agent import stream_chat
from app.auth import User, current_user_id, peek_user_id, router as auth_router
from app.chat_store import router as chat_router
from app.db import Chunk, Document, SessionLocal, engine, init_db, settings
from app.ingestion import embed_query, process_document
from app.limits import RateLimitMiddleware
from app.maintenance import start_maintenance
from app.observability import RequestContextMiddleware, health_router, init_sentry, setup_logging
from app.rag import answer_question
from app.retrieval import ensure_search_indexes, hybrid_search
from app.security import (
    BodySizeLimitMiddleware,
    SecurityHeadersMiddleware,
    UploadQuotaMiddleware,
    harden_app,
)
from app.storage import build_storage_key, delete_file, read_file, save_file
from app.workspaces import WorkspaceContext, require_workspace, router as workspaces_router

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("api")
setup_logging()
init_sentry()

ALLOWED_EXT = {".pdf", ".txt", ".md", ".docx", ".xlsx", ".csv", ".pptx"}
OFFICE_ZIP_EXT = {".docx", ".xlsx", ".pptx"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    with engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE IF EXISTS conversations "
                "ADD COLUMN IF NOT EXISTS workspace_id VARCHAR(36)"
            )
        )
    init_db()
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_conversations_workspace_id "
                "ON conversations (workspace_id)"
            )
        )
    ensure_search_indexes()
    start_maintenance()
    log.info("Database ready")
    yield


app = FastAPI(title="RAG Research Agent", version="0.1.0", lifespan=lifespan)

app.add_middleware(UploadQuotaMiddleware, user_resolver=peek_user_id)
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(RequestContextMiddleware, user_resolver=peek_user_id)
app.add_middleware(RateLimitMiddleware, user_resolver=peek_user_id)
app.add_middleware(SecurityHeadersMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.allowed_origins.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- dependencies ----------
def get_db():
    with SessionLocal() as db:
        yield db


def get_owner() -> str:
    """Day 4 replaces this with the logged-in user's id from the JWT."""
    return "demo-user"


# ---------- helpers ----------
def doc_to_dict(doc: Document) -> dict:
    return {
        "id": doc.id,
        "workspace_id": doc.workspace_id,
        "owner_id": doc.owner_id,
        "filename": doc.filename,
        "size_bytes": doc.size_bytes,
        "status": doc.status,
        "error": doc.error,
        "page_count": doc.page_count,
        "chunk_count": doc.chunk_count,
        "content_type": doc.content_type,
        "has_file": bool(doc.storage_key),
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
    }


def get_workspace_doc(db: Session, doc_id: str, workspace_id: str) -> Document:
    doc = db.get(Document, doc_id)
    if doc is None or doc.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@app.exception_handler(Exception)
async def unhandled_error(request, exc):
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# ---------- routes ----------
@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "up"}


@app.post("/api/v1/documents", status_code=202)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    ws: WorkspaceContext = Depends(require_workspace("member")),
    db: Session = Depends(get_db),
):
    filename = Path(file.filename or "").name
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(415, f"Unsupported file type. Allowed: {sorted(ALLOWED_EXT)}")

    max_bytes = settings.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > max_bytes:
        raise HTTPException(413, f"File too large (max {settings.max_upload_mb} MB)")
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise HTTPException(415, "File is not a valid PDF")
    if ext in OFFICE_ZIP_EXT and not data.startswith(b"PK"):
        raise HTTPException(415, f"File is not a valid {ext.upper()} document")

    doc_id = str(uuid.uuid4())
    content_type = (
        file.content_type
        or mimetypes.guess_type(filename)[0]
        or "application/octet-stream"
    )
    storage_key = build_storage_key(ws.workspace_id, doc_id, filename)
    save_file(storage_key, data, content_type)

    doc = Document(
        id=doc_id,
        workspace_id=ws.workspace_id,
        owner_id=ws.user_id,
        filename=filename[:255],
        size_bytes=len(data),
        storage_key=storage_key,
        content_type=content_type[:120],
    )
    db.add(doc)
    db.commit()

    background_tasks.add_task(process_document, doc.id, data, filename)
    return doc_to_dict(doc)


@app.get("/api/v1/documents")
def list_documents(
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_db),
):
    docs = db.scalars(
        select(Document)
        .where(Document.workspace_id == ws.workspace_id)
        .order_by(Document.created_at.desc())
    ).all()
    return [doc_to_dict(d) for d in docs]


@app.get("/api/v1/documents/{doc_id}")
def get_document(
    doc_id: str,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_db),
):
    return doc_to_dict(get_workspace_doc(db, doc_id, ws.workspace_id))


@app.get("/api/v1/documents/{doc_id}/file")
def get_document_file(
    doc_id: str,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_db),
):
    doc = get_workspace_doc(db, doc_id, ws.workspace_id)
    if not doc.storage_key:
        raise HTTPException(404, "Original file is not available for this document")
    data = read_file(doc.storage_key)
    if data is None:
        raise HTTPException(404, "Stored file not found")
    safe_name = doc.filename.replace('"', "").replace("\r", "").replace("\n", "")
    return Response(
        content=data,
        media_type=doc.content_type or "application/octet-stream",
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )


@app.delete("/api/v1/documents/{doc_id}", status_code=204)
def delete_document(
    doc_id: str,
    ws: WorkspaceContext = Depends(require_workspace("member")),
    db: Session = Depends(get_db),
):
    doc = get_workspace_doc(db, doc_id, ws.workspace_id)
    if doc.owner_id != ws.user_id and not ws.has_role("admin"):
        raise HTTPException(
            403, "Only the document owner or a workspace admin can delete this document"
        )
    storage_key = doc.storage_key
    db.delete(doc)
    db.commit()
    delete_file(storage_key)


@app.get("/api/v1/search")
def search_chunks(
    q: str = Query(..., min_length=2, max_length=500),
    k: int = Query(5, ge=1, le=20),
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_db),
):
    """Quick test endpoint to verify ingestion. Day 2 builds the real RAG on top."""
    distance = Chunk.embedding.cosine_distance(embed_query(q))
    rows = db.execute(
        select(Chunk, Document.filename, distance.label("distance"))
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.workspace_id == ws.workspace_id,
            Document.workspace_id == ws.workspace_id,
        )
        .order_by(distance)
        .limit(k)
    ).all()
    return [
        {
            "filename": filename,
            "page": chunk.page,
            "score": round(1 - dist, 4),
            "content": chunk.content,
        }
        for chunk, filename, dist in rows
    ]


# ---------- Day 2: retrieval + cited answers ----------
class RetrieveRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=1000)
    k: int = Field(5, ge=1, le=10)
    document_ids: list[str] | None = None


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000)
    k: int = Field(5, ge=1, le=10)
    document_ids: list[str] | None = None


def check_document_ids(document_ids: list[str] | None) -> None:
    if document_ids and len(document_ids) > 50:
        raise HTTPException(422, "Too many document_ids (max 50)")


@app.post("/api/v1/retrieve")
def retrieve(
    body: RetrieveRequest,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_db),
):
    """Hybrid (vector + keyword) retrieval. Useful for testing what the agent will see."""
    check_document_ids(body.document_ids)
    return hybrid_search(db, ws.workspace_id, body.query, body.k, body.document_ids)


@app.post("/api/v1/ask")
def ask(
    body: AskRequest,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_db),
):
    """Retrieve the best chunks, then answer using only them, with [n] citations."""
    check_document_ids(body.document_ids)
    chunks = hybrid_search(db, ws.workspace_id, body.question, body.k, body.document_ids)
    return answer_question(body.question, chunks)


# ---------- Day 3: streaming agent chat ----------
class HistoryItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=4000)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    history: list[HistoryItem] = Field(default_factory=list, max_length=10)
    document_ids: list[str] | None = None


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


@app.post("/api/v1/chat")
def chat(
    body: ChatRequest,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
):
    """Streams the agent's progress and answer as Server-Sent Events."""
    check_document_ids(body.document_ids)
    message = body.message.strip()
    if not message:
        raise HTTPException(422, "Message cannot be empty")
    history = [item.model_dump() for item in body.history]

    def event_stream():
        try:
            for item in stream_chat(
                ws.workspace_id, message, history, body.document_ids, actor_id=ws.user_id
            ):
                yield sse(item["event"], item["data"])
        except Exception:  # noqa: BLE001 - never leave the client hanging
            log.exception("Chat stream crashed")
            yield sse("error", {"message": "Something went wrong. Please try again."})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------- Day 4: auth, per-user isolation, chat history, error handling ----------
# Every route that depends on get_owner now gets the real logged-in user's id from the JWT.
app.dependency_overrides[get_owner] = current_user_id

app.include_router(auth_router)
app.include_router(workspaces_router)
app.include_router(chat_router)


@app.exception_handler(OperationalError)
async def database_unavailable(request, exc):
    log.error("Database unavailable on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database temporarily unavailable. Please retry in a moment."},
    )


# ---------- Day 7: hide the public API docs in production ----------
harden_app(app)