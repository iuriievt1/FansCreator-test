import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import httpx
import pytest
import respx
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.connection import parse_url
from sqlalchemy import text

from app.config import Settings, get_settings
from app.database import SessionFactory, create_engine, create_session_factory
from app.main import create_app
from app.models import Base
from app.providers.registry import build_providers
from app.seed import seed_workspaces
from app.worker.factory import build_worker
from app.worker.runner import Worker
from tests.integration.fakes import FakePaidApi
from tests.integration.support import FAKE_PAID_API_URL, TEST_SETTINGS

BACKEND_DIR = Path(__file__).resolve().parents[2]


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "settings(**overrides): override Settings for one test")


def ensure_isolated_test_environment(settings: Settings) -> None:
    if not settings.postgres_db.endswith("_test"):
        raise RuntimeError(f"refusing to run tests against database {settings.postgres_db!r}")
    if parse_url(settings.redis_url).get("db", 0) == 0:
        raise RuntimeError("refusing to flush Redis database 0; point REDIS_URL at a test DB")


async def create_database_if_missing(settings: Settings) -> None:
    connection = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database="postgres",
    )
    try:
        exists = await connection.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", settings.postgres_db
        )
        if not exists:
            await connection.execute(f'CREATE DATABASE "{settings.postgres_db}"')
    finally:
        await connection.close()


@pytest.fixture(scope="session")
def migrated_database() -> None:
    settings = get_settings()
    ensure_isolated_test_environment(settings)
    asyncio.run(create_database_if_missing(settings))
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")


@pytest.fixture
def settings(request: pytest.FixtureRequest, tmp_path: Path, migrated_database: None) -> Settings:
    marker = request.node.get_closest_marker("settings")
    overrides = marker.kwargs if marker else {}
    return Settings(**{**TEST_SETTINGS, "upload_dir": tmp_path, **overrides})


@pytest.fixture
async def session_factory(settings: Settings) -> AsyncIterator[SessionFactory]:
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    async with factory() as session, session.begin():
        tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
        await session.execute(text(f"TRUNCATE {tables} CASCADE"))
        await seed_workspaces(session)
    yield factory
    await engine.dispose()


@pytest.fixture
async def redis(settings: Settings) -> AsyncIterator[Redis]:
    client = Redis.from_url(settings.redis_url)
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.fixture
def paid_api(settings: Settings) -> Iterator[FakePaidApi]:
    with respx.mock(assert_all_called=False) as router:
        yield FakePaidApi(router, f"{FAKE_PAID_API_URL}{settings.paid_api_score_path}")


@pytest.fixture
async def app(
    settings: Settings, session_factory: SessionFactory, redis: Redis
) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
        yield client


@pytest.fixture
async def worker(
    settings: Settings, session_factory: SessionFactory, redis: Redis
) -> AsyncIterator[Worker]:
    providers = build_providers(settings)
    yield build_worker(settings, session_factory, redis, providers)
    await providers.aclose()
