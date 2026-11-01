from collections.abc import Generator
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, delete, not_

from app.core.config import settings
from app.core.db import engine, init_db
from app.main import app
from app.models import (
    FifaEdition,
    FifaLeague,
    FifaTeam,
    FifotecaMatch,
    FifotecaPlayer,
    FifotecaPlayerState,
    FifotecaRoom,
    Item,
    User,
)
from tests.utils.fifoteca import get_edition_id
from tests.utils.user import authentication_token_from_email
from tests.utils.utils import get_superuser_token_headers


@pytest.fixture(scope="function", autouse=True)
def db() -> Generator[Session, None, None]:
    with Session(engine) as session:
        # Always init_db to ensure superuser exists
        init_db(session)

        yield session
        # Delete in reverse dependency order to respect foreign keys
        # Rollback any pending transaction first
        try:
            session.rollback()
        except Exception:
            pass

        try:
            statement = delete(FifotecaPlayerState)
            session.execute(statement)
            statement = delete(FifotecaMatch)
            session.execute(statement)
            statement = delete(FifotecaRoom)
            session.execute(statement)
            statement = delete(FifotecaPlayer)
            session.execute(statement)
            statement = delete(FifaTeam)
            session.execute(statement)
            statement = delete(FifaLeague)
            session.execute(statement)
            # Drop editions created by tests; keep the migration-seeded ones.
            statement = delete(FifaEdition).where(
                not_(FifaEdition.code.in_(["fc26", "fc27"]))  # type: ignore[attr-defined]
            )
            session.execute(statement)
            statement = delete(Item)
            session.execute(statement)
            # Don't delete superuser - keep it for next test
            statement = delete(User).where(not_(User.is_superuser))
            session.execute(statement)
            session.commit()
        except Exception as e:
            # If cleanup fails, at least rollback and close
            try:
                session.rollback()
            except Exception:
                pass
            raise e


@pytest.fixture(scope="function")
def edition_id(db: Session) -> uuid.UUID:
    """Id of the migration-seeded FC 26 edition (PLAN Part H)."""
    return get_edition_id(db)


@pytest.fixture(scope="function")
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="function")
def superuser_token_headers(client: TestClient) -> dict[str, str]:
    return get_superuser_token_headers(client)


@pytest.fixture(scope="function")
def normal_user_token_headers(client: TestClient, db: Session) -> dict[str, str]:
    return authentication_token_from_email(
        client=client, email=settings.EMAIL_TEST_USER, db=db
    )
