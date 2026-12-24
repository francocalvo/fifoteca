import uuid

from fastapi import APIRouter, HTTPException, Query
from sqlmodel import col, select

from app.api.deps import CurrentUser, SessionDep
from app.models import FifaLeague, FifaLeaguePublic, FifaTeam, FifaTeamPublic
from app.services.edition_service import resolve_edition

router = APIRouter(prefix="/leagues", tags=["leagues"])


@router.get("/", response_model=list[FifaLeaguePublic])
def read_leagues(
    session: SessionDep,
    _current_user: CurrentUser,
    edition_id: uuid.UUID | None = Query(
        default=None,
        description="Filter by FIFA edition. Defaults to the current edition.",
    ),
    edition_code: str | None = Query(
        default=None,
        description="Filter by FIFA edition code (e.g. 'fc26'). Ignored when "
        "edition_id is given.",
    ),
) -> list[FifaLeaguePublic]:
    """
    Retrieve all leagues of one FIFA edition (current edition by default).
    """
    edition = resolve_edition(session, edition_id=edition_id, edition_code=edition_code)
    statement = (
        select(FifaLeague)
        .where(FifaLeague.edition_id == edition.id)
        .order_by(col(FifaLeague.name).asc())
    )
    leagues = list(session.exec(statement).all())
    return leagues  # type: ignore[return-value]


@router.get("/{id}/teams", response_model=list[FifaTeamPublic])
def read_league_teams(
    id: uuid.UUID, session: SessionDep, _current_user: CurrentUser
) -> list[FifaTeamPublic]:
    """
    Retrieve all teams in a specific league.

    Already edition-scoped by construction: a league belongs to exactly one
    edition and its teams share it.
    """
    league = session.get(FifaLeague, id)
    if not league:
        raise HTTPException(status_code=404, detail="League not found")

    statement = (
        select(FifaTeam)
        .where(FifaTeam.league_id == id)
        .order_by(col(FifaTeam.name).asc())
    )
    teams = list(session.exec(statement).all())
    return teams  # type: ignore[return-value]
