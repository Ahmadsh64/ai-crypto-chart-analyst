"""Alembic environment — async migrations against PostgreSQL.

Default: Settings.effective_database_url (often Supabase) with verifying TLS.

Disposable local override (SMC-B.1): set ALEMBIC_DATABASE_URL to a non-Supabase
URL (e.g. docker postgres). When set, Settings supabase URL is ignored for
this alembic process only.
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.core.config import get_settings
from app.db.base import Base
from app.db.models import (  # noqa: F401
    AnalysisSession,
    AnalysisSnapshot,
    Decision,
    MarketOpportunityRow,
    OpportunityOutcomeEvent,
    OpportunityOutcomeSnapshot,
    OpportunityOutcomeState,
    ScannerRun,
    TradePlan,
)
from app.db.ssl_config import (
    alembic_async_connect_args,
    alembic_database_url,
    is_supabase_database_url,
    sanitize_tls_error_text,
)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _override_url() -> str | None:
    raw = (os.environ.get("ALEMBIC_DATABASE_URL") or "").strip()
    return raw or None


def get_url() -> str:
    """Resolve migration target URL (override wins for disposable DBs)."""
    override = _override_url()
    if override:
        settings = get_settings()
        return settings._ensure_asyncpg_url(override)
    return alembic_database_url(get_settings())


def run_migrations_offline() -> None:
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    settings = get_settings()
    configuration = config.get_section(config.config_ini_section) or {}
    url = get_url()
    configuration["sqlalchemy.url"] = url
    # Never log full URL; host/db only for operator confirmation.
    host_part = url.split("@")[-1] if "@" in url else "<unknown>"
    print(f"alembic_target_host={sanitize_tls_error_text(host_part)}")
    if _override_url() and is_supabase_database_url(url):
        raise RuntimeError(
            "ALEMBIC_DATABASE_URL override must not point at Supabase "
            "for disposable migration tests."
        )
    if _override_url():
        connect_args: dict = {"timeout": settings.db_connect_timeout_seconds}
    else:
        connect_args = alembic_async_connect_args(settings)
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
