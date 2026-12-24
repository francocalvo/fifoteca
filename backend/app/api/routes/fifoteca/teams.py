import uuid

from fastapi import APIRouter, Query
from sqlmodel import col, select

from app.api.deps import CurrentUser, SessionDep
from app.models import FifaLeague, FifaTeam, FifaTeamPublic
from app.services.edition_service import resolve_edition

router = APIRouter(prefix="/teams", tags=["teams"])


@router.get("/", response_model=list[FifaTeamPublic])
def read_teams(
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
    league_id: uuid.UUID | None = Query(
        default=None, description="Filter by league ID"
    ),
    min_rating: int | None = Query(
        default=None, ge=0, description="Minimum overall rating"
    ),
    max_rating: int | None = Query(
        default=None, ge=0, description="Maximum overall rating"
    ),
) -> list[FifaTeamPublic]:
    """
    Retrieve teams with optional filtering by edition, league and rating range.

    The edition filter always applies: callers that omit it get the current
    edition's teams (never a cross-edition mix). When only ``league_id`` is
    given, the league pins the edition — a league belongs to exactly one
    edition (design §3.2), so reading a past edition's league still resolves
    even after the current edition rolled over.
    """
    if edition_id is None and edition_code is None and league_id is not None:
        league = session.get(FifaLeague, league_id)
        edition_filter_id = (
            league.edition_id if league is not None else resolve_edition(session).id
        )
    else:
        edition_filter_id = resolve_edition(
            session, edition_id=edition_id, edition_code=edition_code
        ).id

    statement = select(FifaTeam).where(FifaTeam.edition_id == edition_filter_id)

    # Apply filters
    if league_id is not None:
        statement = statement.where(FifaTeam.league_id == league_id)
    if min_rating is not None:
        statement = statement.where(FifaTeam.overall_rating >= min_rating)
    if max_rating is not None:
        statement = statement.where(FifaTeam.overall_rating <= max_rating)

    statement = statement.order_by(col(FifaTeam.name).asc())
    teams = list(session.exec(statement).all())
    return teams  # type: ignore[return-value]
