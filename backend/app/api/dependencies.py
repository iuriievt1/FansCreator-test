from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.enums import Role
from app.models import Membership
from app.queue import WorkSignal
from app.screening.prompts import PromptPolicy


@dataclass(frozen=True)
class Caller:
    user_id: str
    workspace_id: str
    role: Role

    @property
    def is_admin(self) -> bool:
        return self.role is Role.ADMIN


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_work_signal(request: Request) -> WorkSignal:
    return request.app.state.work_signal


def get_prompt_policy(request: Request) -> PromptPolicy:
    return request.app.state.prompt_policy


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
WorkSignalDep = Annotated[WorkSignal, Depends(get_work_signal)]
PromptPolicyDep = Annotated[PromptPolicy, Depends(get_prompt_policy)]
UserIdHeader = Annotated[str | None, Header(alias="X-User-Id")]
WorkspaceIdHeader = Annotated[str | None, Header(alias="X-Workspace-Id")]


async def identify_caller(
    session: SessionDep, user_id: UserIdHeader = None, workspace_id: WorkspaceIdHeader = None
) -> Caller | None:
    if not user_id or not workspace_id:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "X-User-Id and X-Workspace-Id headers are required"
        )
    membership = await session.get(Membership, (user_id, workspace_id))
    if membership is None:
        return None
    return Caller(user_id=user_id, workspace_id=workspace_id, role=membership.role)


async def require_member(caller: Annotated[Caller | None, Depends(identify_caller)]) -> Caller:
    if caller is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "user is not a member of this workspace")
    return caller


async def require_admin(caller: Annotated[Caller, Depends(require_member)]) -> Caller:
    if not caller.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only workspace admins can review media")
    return caller


OptionalCallerDep = Annotated[Caller | None, Depends(identify_caller)]
MemberDep = Annotated[Caller, Depends(require_member)]
AdminDep = Annotated[Caller, Depends(require_admin)]
