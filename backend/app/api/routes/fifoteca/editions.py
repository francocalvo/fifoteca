"""FIFA edition endpoints for Fifoteca."""

from fastapi import APIRouter
from sqlmodel import col, func, select

from app.api.deps import CurrentUser, SessionDep
from app.models import FifaEdition, FifaEditionPublic, FifaLeague, FifaTeam

router = APIRouter(prefix="/editions", tags=["editions"])


class FifaEditionWithCountsPublic(FifaEditionPublic):
    """Edition with its reference-data row counts (design §6)."""

    league_count: int
    team_count: int


@router.get("/", response_model=list[FifaEditionWithCountsPublic])
def read_editions(
    session: SessionDep, _current_user: CurrentUser
) -> list[FifaEditionWithCountsPublic]:
    """List every FIFA edition, newest first, with league/team counts."""
    editions = list(
        session.exec(
            select(FifaEdition).order_by(col(FifaEdition.sort_order).desc())
        ).all()
    )

    results: list[FifaEditionWithCountsPublic] = []
    for edition in editions:
        league_count = session.exec(
            select(func.count())
            .select_from(FifaLeague)
            .where(FifaLeague.edition_id == edition.id)
        ).one()
        team_count = session.exec(
            select(func.count())
            .select_from(FifaTeam)
            .where(FifaTeam.edition_id == edition.id)
        ).one()
        results.append(
            FifaEditionWithCountsPublic(
                id=edition.id,
                code=edition.code,
                name=edition.name,
                season_year=edition.season_year,
                is_current=edition.is_current,
                league_count=int(league_count),
                team_count=int(team_count),
            )
        )
    return results
