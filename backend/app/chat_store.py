"""Day 4 - conversations + message history, and the persisted streaming chat endpoint."""
import json
import logging
import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.agent import stream_chat
from app.auth import get_session
from app.db import Base, SessionLocal
from app.workspaces import WorkspaceContext, require_workspace

log = logging.getLogger("chat_store")

MAX_MESSAGES_PER_CONVERSATION = 200
HISTORY_MESSAGES = 6  # fewer old messages = fewer tokens per question (this is the main cost lever)
HISTORY_CHARS = 1500  # cap on how much of each old message is sent back to the model
DEFAULT_TITLE = "New chat"


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- models ----------
class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(200), default=DEFAULT_TITLE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Message.id",
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(20))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    sources: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


# ---------- schemas + helpers ----------
class CreateConversationRequest(BaseModel):
    title: str = Field(DEFAULT_TITLE, min_length=1, max_length=120)


class RenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class MessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    document_ids: list[str] | None = None


def conversation_out(conv: Conversation) -> dict:
    return {
        "id": conv.id,
        "workspace_id": conv.workspace_id,
        "title": conv.title,
        "created_at": conv.created_at.isoformat(),
        "updated_at": conv.updated_at.isoformat(),
    }


def message_out(msg: Message) -> dict:
    return {
        "id": msg.id,
        "role": msg.role,
        "content": msg.content,
        "sources": msg.sources or [],
        "created_at": msg.created_at.isoformat(),
    }


def get_workspace_conversation(
    db: Session, conversation_id: str, workspace_id: str
) -> Conversation:
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.workspace_id != workspace_id:
        raise HTTPException(404, "Conversation not found")
    return conv


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _strip_refs(text: str) -> str:
    """Old [1] [2] markers point to sources of an earlier turn, so drop them from history."""
    return re.sub(r"\s*\[\d+\]", "", text).strip()[:HISTORY_CHARS]


def _save_assistant_message(conversation_id: str, answer: str, sources: list | None) -> int | None:
    try:
        with SessionLocal() as db:
            msg = Message(conversation_id=conversation_id, role="assistant", content=answer, sources=sources)
            db.add(msg)
            conv = db.get(Conversation, conversation_id)
            if conv is not None:
                conv.updated_at = _now()
            db.commit()
            return msg.id
    except Exception:  # noqa: BLE001 - the user already got their answer; just log
        log.exception("Could not save assistant message")
        return None


# ---------- routes ----------
router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"])


@router.post("", status_code=201)
def create_conversation(
    body: CreateConversationRequest | None = None,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_session),
):
    conv = Conversation(
        workspace_id=ws.workspace_id,
        user_id=ws.user_id,
        title=(body.title.strip() if body else DEFAULT_TITLE),
    )
    db.add(conv)
    db.commit()
    return conversation_out(conv)


@router.get("")
def list_conversations(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_session),
):
    rows = db.scalars(
        select(Conversation)
        .where(Conversation.workspace_id == ws.workspace_id)
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [conversation_out(c) for c in rows]


@router.get("/{conversation_id}")
def get_conversation(
    conversation_id: str,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_session),
):
    conv = get_workspace_conversation(db, conversation_id, ws.workspace_id)
    messages = db.scalars(
        select(Message)
        .where(Message.conversation_id == conv.id)
        .order_by(Message.id)
        .limit(MAX_MESSAGES_PER_CONVERSATION)
    ).all()
    return {**conversation_out(conv), "messages": [message_out(m) for m in messages]}


@router.patch("/{conversation_id}")
def rename_conversation(
    conversation_id: str,
    body: RenameRequest,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_session),
):
    conv = get_workspace_conversation(db, conversation_id, ws.workspace_id)
    conv.title = body.title.strip()
    db.commit()
    return conversation_out(conv)


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: str,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
    db: Session = Depends(get_session),
):
    conv = get_workspace_conversation(db, conversation_id, ws.workspace_id)
    if conv.user_id != ws.user_id and not ws.has_role("admin"):
        raise HTTPException(403, "Only the conversation owner or a workspace admin can delete it")
    db.delete(conv)
    db.commit()


@router.post("/{conversation_id}/messages")
def send_message(
    conversation_id: str,
    body: MessageRequest,
    ws: WorkspaceContext = Depends(require_workspace("viewer")),
):
    """Saves the user's message, streams the agent's answer (SSE), then saves the answer."""
    message = body.message.strip()
    if not message:
        raise HTTPException(422, "Message cannot be empty")
    if body.document_ids and len(body.document_ids) > 50:
        raise HTTPException(422, "Too many document_ids (max 50)")

    # Short-lived session: released before streaming starts.
    with SessionLocal() as db:
        conv = get_workspace_conversation(db, conversation_id, ws.workspace_id)
        count = db.scalar(
            select(func.count()).select_from(Message).where(Message.conversation_id == conv.id)
        )
        if count >= MAX_MESSAGES_PER_CONVERSATION:
            raise HTTPException(409, "This conversation is full. Please start a new one.")
        recent = db.execute(
            select(Message.role, Message.content)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.id.desc())
            .limit(HISTORY_MESSAGES)
        ).all()
        history = [{"role": r.role, "content": _strip_refs(r.content)} for r in reversed(recent)]
        db.add(Message(conversation_id=conv.id, role="user", content=message))
        if count == 0 or conv.title == DEFAULT_TITLE:
            conv.title = message[:60]
        conv.updated_at = _now()
        db.commit()
        title = conv.title

    def event_stream():
        yield _sse("meta", {"conversation_id": conversation_id, "title": title})
        sources: list | None = None
        parts: list[str] = []
        saved = False
        try:
            for item in stream_chat(
                ws.workspace_id, message, history, body.document_ids, actor_id=ws.user_id
            ):
                event, data = item["event"], item["data"]
                if event == "token":
                    parts.append(data.get("text", ""))
                elif event == "sources":
                    sources = data.get("sources")
                elif event == "done":
                    message_id = _save_assistant_message(conversation_id, data["answer"], sources)
                    saved = True
                    data = {**data, "message_id": message_id}
                yield _sse(event, data)
        except Exception:  # noqa: BLE001 - never leave the client hanging
            log.exception("Chat stream crashed")
            yield _sse("error", {"message": "Something went wrong. Please try again."})
        finally:
            # The reader left (closed the tab, pressed Stop, lost signal) or the stream broke
            # mid-answer: keep what was already written so the chat history stays complete.
            partial = "".join(parts).strip()
            if partial and not saved:
                _save_assistant_message(conversation_id, f"{partial}\n\n_(answer interrupted)_", sources)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )