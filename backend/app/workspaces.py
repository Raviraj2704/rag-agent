"""Workspace membership, RBAC enforcement, and team management endpoints."""
import logging
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import User, current_user_id, get_session
from app.db import Workspace, WorkspaceMember, slugify

log = logging.getLogger("workspaces")

Role = Literal["viewer", "member", "admin", "owner"]

ROLE_RANK: dict[str, int] = {
    "viewer": 1,
    "member": 2,
    "admin": 3,
    "owner": 4,
}


@dataclass(frozen=True)
class WorkspaceContext:
    user_id: str
    workspace_id: str
    role: str

    def has_role(self, min_role: Role) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK[min_role]


def list_user_workspaces(db: Session, user_id: str) -> list[dict]:
    rows = db.execute(
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user_id)
        .order_by(WorkspaceMember.id.asc())
    ).all()
    return [
        {
            "id": ws.id,
            "name": ws.name,
            "slug": ws.slug,
            "role": role,
            "created_at": ws.created_at.isoformat() if ws.created_at else None,
        }
        for ws, role in rows
    ]


def _resolve_workspace_id(
    db: Session, user_id: str, header_ws_id: str | None
) -> tuple[str, str]:
    if header_ws_id:
        ws_id = header_ws_id.strip()
        membership = db.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == ws_id,
                WorkspaceMember.user_id == user_id,
            )
        )
        if membership is None:
            raise HTTPException(403, "You do not have access to this workspace")
        return ws_id, membership.role

    membership = db.scalar(
        select(WorkspaceMember)
        .where(WorkspaceMember.user_id == user_id)
        .order_by(WorkspaceMember.id.asc())
        .limit(1)
    )
    if membership is None:
        raise HTTPException(404, "No workspace found for user")
    return membership.workspace_id, membership.role


def require_workspace(min_role: Role = "viewer"):
    """FastAPI dependency returning WorkspaceContext and enforcing minimum RBAC role."""

    def _dependency(
        user_id: str = Depends(current_user_id),
        x_workspace_id: str | None = Header(default=None, alias="X-Workspace-Id"),
    ) -> WorkspaceContext:
        with SessionLocal() as db:
            ws_id, role = _resolve_workspace_id(db, user_id, x_workspace_id)
        if ROLE_RANK.get(role, 0) < ROLE_RANK[min_role]:
            raise HTTPException(
                403, f"Requires '{min_role}' role or higher (current role: '{role}')"
            )
        return WorkspaceContext(user_id=user_id, workspace_id=ws_id, role=role)

    return _dependency


# Avoid circular import at module load time
from app.db import SessionLocal  # noqa: E402


# ---------- schemas ----------
class CreateWorkspaceRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)


class AddMemberRequest(BaseModel):
    email: EmailStr
    role: Literal["viewer", "member", "admin"] = "member"


class UpdateRoleRequest(BaseModel):
    role: Literal["viewer", "member", "admin", "owner"]


# ---------- routes ----------
router = APIRouter(prefix="/api/v1/workspaces", tags=["workspaces"])


@router.get("")
def my_workspaces(
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_session),
):
    return list_user_workspaces(db, user_id)


@router.post("", status_code=201)
def create_workspace(
    body: CreateWorkspaceRequest,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_session),
):
    name = body.name.strip()
    ws = Workspace(name=name, slug=slugify(name), created_by=user_id)
    db.add(ws)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user_id, role="owner"))
    db.commit()
    return {
        "id": ws.id,
        "name": ws.name,
        "slug": ws.slug,
        "role": "owner",
        "created_at": ws.created_at.isoformat() if ws.created_at else None,
    }


@router.get("/{workspace_id}/members")
def list_members(
    workspace_id: str = Path(..., max_length=36),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_session),
):
    _resolve_workspace_id(db, user_id, workspace_id)
    rows = db.execute(
        select(WorkspaceMember, User.email, User.name)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(WorkspaceMember.id.asc())
    ).all()
    return [
        {
            "user_id": member.user_id,
            "email": email,
            "name": name,
            "role": member.role,
            "joined_at": member.created_at.isoformat() if member.created_at else None,
        }
        for member, email, name in rows
    ]


@router.post("/{workspace_id}/members", status_code=201)
def add_member(
    body: AddMemberRequest,
    workspace_id: str = Path(..., max_length=36),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_session),
):
    _, caller_role = _resolve_workspace_id(db, user_id, workspace_id)
    if ROLE_RANK.get(caller_role, 0) < ROLE_RANK["admin"]:
        raise HTTPException(403, "Only workspace admins or owners can add members")

    target_user = db.scalar(select(User).where(User.email == body.email.lower()))
    if target_user is None:
        raise HTTPException(404, "No registered user found with that email")

    existing = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == target_user.id,
        )
    )
    if existing is not None:
        raise HTTPException(409, "User is already a member of this workspace")

    member = WorkspaceMember(
        workspace_id=workspace_id, user_id=target_user.id, role=body.role
    )
    db.add(member)
    db.commit()
    return {
        "user_id": target_user.id,
        "email": target_user.email,
        "name": target_user.name,
        "role": member.role,
    }


@router.patch("/{workspace_id}/members/{member_user_id}")
def update_member_role(
    body: UpdateRoleRequest,
    workspace_id: str = Path(..., max_length=36),
    member_user_id: str = Path(..., max_length=36),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_session),
):
    _, caller_role = _resolve_workspace_id(db, user_id, workspace_id)
    if caller_role != "owner":
        raise HTTPException(403, "Only the workspace owner can change member roles")

    member = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == member_user_id,
        )
    )
    if member is None:
        raise HTTPException(404, "Member not found")

    if member.role == "owner" and body.role != "owner":
        owner_count = len(
            db.scalars(
                select(WorkspaceMember.id).where(
                    WorkspaceMember.workspace_id == workspace_id,
                    WorkspaceMember.role == "owner",
                )
            ).all()
        )
        if owner_count <= 1:
            raise HTTPException(400, "Workspace must have at least one owner")

    member.role = body.role
    db.commit()
    return {"user_id": member.user_id, "role": member.role}


@router.delete("/{workspace_id}/members/{member_user_id}", status_code=204)
def remove_member(
    workspace_id: str = Path(..., max_length=36),
    member_user_id: str = Path(..., max_length=36),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_session),
):
    _, caller_role = _resolve_workspace_id(db, user_id, workspace_id)
    if ROLE_RANK.get(caller_role, 0) < ROLE_RANK["admin"]:
        raise HTTPException(403, "Only workspace admins or owners can remove members")

    member = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == member_user_id,
        )
    )
    if member is None:
        raise HTTPException(404, "Member not found")

    if member.role == "owner":
        raise HTTPException(400, "Cannot remove a workspace owner")

    db.delete(member)
    db.commit()