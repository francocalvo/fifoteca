"""Schema and startup-seed invariants for the FIFA edition dimension (PLAN T1.8)."""

import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, delete, select

from app.core.config import settings
from app.core.db import init_db
from app.models import FifaEdition, FifaLeague, FifaTeam
from tests.utils.fifoteca import get_edition_id

# The bundled FC 26 CSV: 273 rows, 12 distinct league names, 13
# (league, country) pairs (the two real "Pro League"s share one name).
FC26_LEAGUES = 12
FC26_TEAMS = 273


def _get_edition(session: Session, code: str) -> FifaEdition:
    edition = session.exec(select(FifaEdition).where(FifaEdition.code == code)).first()
    assert edition is not None, f"edition {code!r} missing — run the migrations"
    return edition


def _league_count(session: Session, edition_id: uuid.UUID) -> int:
    return len(
        session.exec(
            select(FifaLeague).where(col(FifaLeague.edition_id) == edition_id)
        ).all()
    )


def _team_count(session: Session, edition_id: uuid.UUID) -> int:
    return len(
        session.exec(
            select(FifaTeam).where(col(FifaTeam.edition_id) == edition_id)
        ).all()
    )


def _wipe_reference_data(session: Session, edition_id: uuid.UUID) -> None:
    session.execute(delete(FifaTeam).where(col(FifaTeam.edition_id) == edition_id))
    session.execute(delete(FifaLeague).where(col(FifaLeague.edition_id) == edition_id))
    session.commit()


@pytest.fixture
def spare_edition(db: Session) -> FifaEdition:
    """A non-current edition to exercise constraints without touching fc26."""
    edition = FifaEdition(
        code="fctest",
        name="EA Sports FC Test",
        season_year=2099,
        is_current=False,
    )
    db.add(edition)
    db.commit()
    db.refresh(edition)
    return edition


# ---------------------------------------------------------------------------
# Partial unique index: exactly one current edition
# ---------------------------------------------------------------------------


def test_second_current_edition_is_rejected(db: Session) -> None:
    """fc26 is current; a second is_current row must violate the partial index."""
    db.add(
        FifaEdition(
            code="fc99",
            name="EA Sports FC 99",
            season_year=2099,
            is_current=True,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_multiple_non_current_editions_are_allowed(
    db: Session, spare_edition: FifaEdition
) -> None:
    """The partial index only constrains is_current rows."""
    db.add(
        FifaEdition(
            code="fc98",
            name="EA Sports FC 98",
            season_year=2098,
            is_current=False,
        )
    )
    db.commit()

    assert _get_edition(db, "fc98").is_current is False
    assert spare_edition.is_current is False


# ---------------------------------------------------------------------------
# League identity: (edition_id, name, country) — not name alone
# ---------------------------------------------------------------------------


def test_two_pro_leagues_with_different_countries_coexist(
    db: Session, spare_edition: FifaEdition
) -> None:
    """Belgian and Saudi `Pro League` must both be storable in one edition."""
    db.add(
        FifaLeague(edition_id=spare_edition.id, name="Pro League", country="Belgium")
    )
    db.add(
        FifaLeague(
            edition_id=spare_edition.id, name="Pro League", country="Saudi Arabia"
        )
    )
    db.commit()

    pro_leagues = db.exec(
        select(FifaLeague).where(
            col(FifaLeague.edition_id) == spare_edition.id,
            col(FifaLeague.name) == "Pro League",
        )
    ).all()
    assert {league.country for league in pro_leagues} == {
        "Belgium",
        "Saudi Arabia",
    }


def test_same_league_name_and_country_twice_is_rejected(
    db: Session, spare_edition: FifaEdition
) -> None:
    """(edition_id, name, country) is unique."""
    db.add(
        FifaLeague(edition_id=spare_edition.id, name="Pro League", country="Belgium")
    )
    db.commit()

    db.add(
        FifaLeague(edition_id=spare_edition.id, name="Pro League", country="Belgium")
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_same_league_name_across_editions_is_allowed(
    db: Session, spare_edition: FifaEdition
) -> None:
    """The same league name must be storable once per edition."""
    fc26_id = get_edition_id(db)
    db.add(FifaLeague(edition_id=fc26_id, name="Test Unique League", country="England"))
    db.add(
        FifaLeague(
            edition_id=spare_edition.id,
            name="Test Unique League",
            country="England",
        )
    )
    db.commit()

    leagues = db.exec(
        select(FifaLeague).where(col(FifaLeague.name) == "Test Unique League")
    ).all()
    assert {league.edition_id for league in leagues} == {
        fc26_id,
        spare_edition.id,
    }


# ---------------------------------------------------------------------------
# ON DELETE RESTRICT
# ---------------------------------------------------------------------------


def test_deleting_an_edition_with_leagues_is_restricted(
    db: Session, spare_edition: FifaEdition
) -> None:
    """An edition that owns reference data cannot be deleted (PLAN A2-A6)."""
    db.add(
        FifaLeague(
            edition_id=spare_edition.id, name="Restrict League", country="England"
        )
    )
    db.commit()

    # Core DELETE bypasses the ORM unit of work, so this exercises the database
    # level ON DELETE RESTRICT rather than SQLAlchemy's own FK handling.
    with pytest.raises(IntegrityError):
        db.execute(delete(FifaEdition).where(col(FifaEdition.id) == spare_edition.id))
        db.commit()
    db.rollback()


# ---------------------------------------------------------------------------
# Startup seed (PLAN C6 / F6)
# ---------------------------------------------------------------------------


def test_init_db_seeds_fc26_when_empty(db: Session) -> None:
    """An empty fc26 edition is seeded with the bundled CSV."""
    fc26 = _get_edition(db, "fc26")
    _wipe_reference_data(db, fc26.id)
    assert _team_count(db, fc26.id) == 0

    init_db(db)

    assert _league_count(db, fc26.id) == FC26_LEAGUES
    assert _team_count(db, fc26.id) == FC26_TEAMS
    # The two real Pro Leagues collapse into one row; the first row's country
    # wins, which is what production has today (PLAN F2).
    pro_leagues = db.exec(
        select(FifaLeague).where(
            col(FifaLeague.edition_id) == fc26.id,
            col(FifaLeague.name) == "Pro League",
        )
    ).all()
    assert len(pro_leagues) == 1
    assert pro_leagues[0].country == "Saudi Arabia"


def test_init_db_writes_nothing_when_fc26_is_populated(db: Session) -> None:
    """A populated fc26 edition is never touched at startup."""
    fc26 = _get_edition(db, "fc26")
    # The autouse fixture already ran init_db, so fc26 is populated.
    assert _team_count(db, fc26.id) == FC26_TEAMS
    before = db.exec(
        select(FifaTeam.id).where(col(FifaTeam.edition_id) == fc26.id)
    ).all()

    init_db(db)

    after = db.exec(
        select(FifaTeam.id).where(col(FifaTeam.edition_id) == fc26.id)
    ).all()
    assert _league_count(db, fc26.id) == FC26_LEAGUES
    assert len(after) == FC26_TEAMS
    assert set(after) == set(before)


def test_init_db_is_not_confused_by_fc27_leagues_sharing_fc26_names(
    db: Session,
) -> None:
    """F6 regression: fc27 leagues named like FC 26 ones must not leak in.

    With fc26 empty and fc27 already holding leagues that share FC 26 names,
    the startup seed must seed fc26 correctly, leave fc27 untouched, and above
    all not raise (an exception here would break `prestart`).
    """
    fc26 = _get_edition(db, "fc26")
    fc27 = _get_edition(db, "fc27")

    _wipe_reference_data(db, fc26.id)
    _wipe_reference_data(db, fc27.id)

    for name, country in (
        ("Premier League", "England"),
        ("Pro League", "Belgium"),
        ("Pro League", "Saudi Arabia"),
    ):
        db.add(FifaLeague(edition_id=fc27.id, name=name, country=country))
    db.commit()

    assert _league_count(db, fc27.id) == 3

    init_db(db)  # must not raise

    assert _league_count(db, fc26.id) == FC26_LEAGUES
    assert _team_count(db, fc26.id) == FC26_TEAMS
    # fc27 is untouched by the FC 26 seed.
    assert _league_count(db, fc27.id) == 3
    assert _team_count(db, fc27.id) == 0


# ---------------------------------------------------------------------------
# Default edition resolution + DEFAULT_EDITION_CODE fallback (design §6)
# ---------------------------------------------------------------------------


def _set_current(session: Session, code: str | None) -> None:
    """Mark exactly one edition as current (None clears all)."""
    editions = session.exec(select(FifaEdition)).all()
    for edition in editions:
        edition.is_current = edition.code == code
        session.add(edition)
    session.commit()


def test_resolve_default_edition_prefers_the_current_edition(db: Session) -> None:
    from app.services.edition_service import resolve_default_edition

    assert resolve_default_edition(db).code == "fc26"


def test_resolve_default_edition_falls_back_to_default_edition_code(
    db: Session,
) -> None:
    """With no is_current row, settings.DEFAULT_EDITION_CODE is the fallback."""
    from app.services.edition_service import resolve_default_edition

    try:
        _set_current(db, None)
        assert settings.DEFAULT_EDITION_CODE == "fc27"
        assert resolve_default_edition(db).code == "fc27"
    finally:
        _set_current(db, "fc26")


def test_resolve_default_edition_raises_500_when_fallback_missing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    from app.services.edition_service import resolve_default_edition

    monkeypatch.setattr(settings, "DEFAULT_EDITION_CODE", "fc99")
    try:
        _set_current(db, None)
        with pytest.raises(HTTPException) as exc_info:
            resolve_default_edition(db)
        assert exc_info.value.status_code == 500
        assert "fc99" in str(exc_info.value.detail)
    finally:
        _set_current(db, "fc26")


def test_resolve_edition_by_id_and_code(db: Session) -> None:
    from fastapi import HTTPException

    from app.services.edition_service import resolve_edition

    fc27_id = get_edition_id(db, "fc27")

    # No args -> current edition (fc26)
    assert resolve_edition(db).code == "fc26"
    # Explicit id wins
    assert resolve_edition(db, edition_id=fc27_id).code == "fc27"
    # Explicit code
    assert resolve_edition(db, edition_code="fc27").code == "fc27"
    # Unknown id/code -> 404
    with pytest.raises(HTTPException) as exc_info:
        resolve_edition(db, edition_id=uuid.uuid4())
    assert exc_info.value.status_code == 404
    with pytest.raises(HTTPException) as exc_info:
        resolve_edition(db, edition_code="fc99")
    assert exc_info.value.status_code == 404
