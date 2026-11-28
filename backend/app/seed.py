import asyncio
from dataclasses import dataclass

import structlog
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import create_engine, create_session_factory
from app.enums import Role
from app.logs import configure_logging
from app.models import Membership, Workspace

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class SeedWorkspace:
    id: str
    name: str
    verified: bool
    members: tuple[tuple[str, Role], ...]


SEED_WORKSPACES = (
    SeedWorkspace(
        id="ws_verified",
        name="Verified workspace",
        verified=True,
        members=(("admin_v", Role.ADMIN), ("member_v", Role.MEMBER)),
    ),
    SeedWorkspace(
        id="ws_unverified",
        name="Unverified workspace",
        verified=False,
        members=(("admin_u", Role.ADMIN), ("member_u", Role.MEMBER)),
    ),
)


async def seed_workspaces(session: AsyncSession) -> None:
    for workspace in SEED_WORKSPACES:
        await session.execute(
            insert(Workspace)
            .values(id=workspace.id, name=workspace.name, verified=workspace.verified)
            .on_conflict_do_update(
                index_elements=[Workspace.id],
                set_={"name": workspace.name, "verified": workspace.verified},
            )
        )
        for user_id, role in workspace.members:
            await session.execute(
                insert(Membership)
                .values(user_id=user_id, workspace_id=workspace.id, role=role)
                .on_conflict_do_update(
                    index_elements=[Membership.user_id, Membership.workspace_id],
                    set_={"role": role},
                )
            )


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            await seed_workspaces(session)
    finally:
        await engine.dispose()
    logger.info("seed.completed", workspaces=[workspace.id for workspace in SEED_WORKSPACES])


if __name__ == "__main__":
    asyncio.run(main())
