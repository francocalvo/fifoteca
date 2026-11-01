"""Helpers for resolving FIFA editions."""

from fastapi import HTTPException, status
from sqlmodel import Session, col, select

from app.models import FifaEdition


def resolve_current_edition(session: Session) -> FifaEdition:
    """Return the single current FIFA edition (PLAN D1).

    Raises:
        HTTPException: 500 if no edition is marked current.
    """
    edition = session.exec(
        select(FifaEdition).where(col(FifaEdition.is_current).is_(True))
    ).first()
    if edition is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="No current FIFA edition configured",
        )
    return edition


def get_edition_by_code(session: Session, code: str) -> FifaEdition | None:
    """Return the edition with the given code, or ``None``."""
    return session.exec(select(FifaEdition).where(FifaEdition.code == code)).first()
