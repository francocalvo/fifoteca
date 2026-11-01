"""Shared helpers for building Fifoteca test fixtures."""

import uuid

from sqlmodel import Session, select

from app.models import FifaEdition


def get_edition_id(session: Session, code: str = "fc26") -> uuid.UUID:
    """Return the id of a migration-seeded edition.

    The editions are inserted by migration ``f1a2b3c4d5e6``, so the row exists
    in the test database before any fixture runs (PLAN Part H).

    Raises:
        AssertionError: if the requested edition is missing.
    """
    edition = session.exec(select(FifaEdition).where(FifaEdition.code == code)).first()
    assert edition is not None, f"edition {code!r} not found — run the migrations"
    return edition.id
