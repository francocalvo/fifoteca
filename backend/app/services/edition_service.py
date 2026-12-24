"""Helpers for resolving FIFA editions."""

import uuid

from fastapi import HTTPException, status
from sqlmodel import Session, col, select

from app.core.config import settings
from app.models import FifaEdition, FifaTeam


def get_edition_by_code(session: Session, code: str) -> FifaEdition | None:
    """Return the edition with the given code, or ``None``."""
    return session.exec(select(FifaEdition).where(FifaEdition.code == code)).first()


def resolve_default_edition(session: Session) -> FifaEdition:
    """Resolve the edition to use when a caller does not specify one.

    Prefers the edition flagged ``is_current`` (PLAN D1). If none is flagged
    (fresh database, half-completed rollover, migration test) fall back to
    ``settings.DEFAULT_EDITION_CODE`` (design §6).

    Raises:
        HTTPException: 500 if neither a current edition nor the configured
            default edition exists.
    """
    edition = session.exec(
        select(FifaEdition).where(col(FifaEdition.is_current).is_(True))
    ).first()
    if edition is not None:
        return edition

    edition = get_edition_by_code(session, settings.DEFAULT_EDITION_CODE)
    if edition is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "No current FIFA edition configured and the default edition "
                f"{settings.DEFAULT_EDITION_CODE!r} does not exist"
            ),
        )
    return edition


def resolve_edition(
    session: Session,
    edition_id: uuid.UUID | None = None,
    edition_code: str | None = None,
) -> FifaEdition:
    """Resolve an edition from an explicit id/code, else the default edition.

    Args:
        session: Database session.
        edition_id: Explicit edition id (takes precedence over ``edition_code``).
        edition_code: Explicit edition code, e.g. ``"fc26"``.

    Raises:
        HTTPException: 404 if an explicit id/code does not resolve.
    """
    if edition_id is not None:
        edition = session.get(FifaEdition, edition_id)
        if edition is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="FIFA edition not found",
            )
        return edition

    if edition_code is not None:
        edition = get_edition_by_code(session, edition_code)
        if edition is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"FIFA edition {edition_code!r} not found",
            )
        return edition

    return resolve_default_edition(session)


def require_same_edition(
    session: Session, first: FifaTeam, second: FifaTeam
) -> uuid.UUID:
    """Ensure two teams share a FIFA edition and return that edition id.

    A match pins the reference-data snapshot it was played with, so a team
    from FC 26 can never face a team from FC 27.

    Raises:
        HTTPException: 400 with a human-readable message if the teams belong
            to different editions.
    """
    if first.edition_id != second.edition_id:
        first_edition = session.get(FifaEdition, first.edition_id)
        second_edition = session.get(FifaEdition, second.edition_id)
        first_code = first_edition.code if first_edition else str(first.edition_id)
        second_code = second_edition.code if second_edition else str(second.edition_id)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Cannot create a match across FIFA editions: "
                f"'{first.name}' is from {first_code} but '{second.name}' is "
                f"from {second_code}. Both teams must belong to the same edition."
            ),
        )
    return first.edition_id
