"""Manual match cross-edition guards and edition selection (design §6/§9).

A manual match pins the reference-data snapshot it was played with: both teams
must belong to the same FIFA edition, and an optional explicit edition must
match the teams. The accept path re-validates the stored request so a legacy
cross-edition request can never produce a match row.
"""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlmodel import Session, delete, select

from app.core.config import settings
from app.models import (
    FifaLeague,
    FifaTeam,
    FifotecaManualMatchRequest,
    FifotecaMatch,
    FifotecaPlayer,
    ManualMatchRequestStatus,
    ManualMatchRequestType,
)
from tests.utils.fifoteca import get_edition_id
from tests.utils.user import authentication_token_from_email


def _uid() -> str:
    return str(uuid.uuid4())[:8]


def _setup_players(
    client: TestClient, db: Session
) -> tuple[dict[str, str], FifotecaPlayer, dict[str, str], FifotecaPlayer]:
    """Create two authenticated players with profiles."""
    suffix = _uid()
    headers1 = authentication_token_from_email(
        client=client, email=f"manual_p1_{suffix}@test.com", db=db
    )
    headers2 = authentication_token_from_email(
        client=client, email=f"manual_p2_{suffix}@test.com", db=db
    )

    p1_resp = client.post(
        f"{settings.API_V1_STR}/fifoteca/players/me", headers=headers1
    )
    assert p1_resp.status_code == 200
    p2_resp = client.post(
        f"{settings.API_V1_STR}/fifoteca/players/me", headers=headers2
    )
    assert p2_resp.status_code == 200

    player1 = db.get(FifotecaPlayer, uuid.UUID(p1_resp.json()["id"]))
    player2 = db.get(FifotecaPlayer, uuid.UUID(p2_resp.json()["id"]))
    assert player1 is not None
    assert player2 is not None
    return headers1, player1, headers2, player2


def _create_league_with_two_teams(
    db: Session, edition_code: str, label: str
) -> tuple[FifaLeague, FifaTeam, FifaTeam]:
    edition_id = get_edition_id(db, edition_code)
    suffix = _uid()
    league = FifaLeague(
        edition_id=edition_id,
        name=f"{label} League {suffix}",
        country="England",
    )
    db.add(league)
    db.flush()

    team1 = FifaTeam(
        edition_id=edition_id,
        name=f"{label} Team A {suffix}",
        league_id=league.id,
        attack_rating=80,
        midfield_rating=80,
        defense_rating=80,
        overall_rating=240,
    )
    team2 = FifaTeam(
        edition_id=edition_id,
        name=f"{label} Team B {suffix}",
        league_id=league.id,
        attack_rating=82,
        midfield_rating=82,
        defense_rating=82,
        overall_rating=246,
    )
    db.add(team1)
    db.add(team2)
    db.commit()
    db.refresh(team1)
    db.refresh(team2)
    return league, team1, team2


def _create_request(
    client: TestClient,
    headers: dict[str, str],
    *,
    opponent_id: uuid.UUID,
    my_team_id: uuid.UUID,
    opponent_team_id: uuid.UUID,
    query: str = "",
):
    return client.post(
        f"{settings.API_V1_STR}/fifoteca/manual-matches/create{query}",
        headers=headers,
        json={
            "opponent_id": str(opponent_id),
            "my_team_id": str(my_team_id),
            "opponent_team_id": str(opponent_team_id),
            "my_score": 2,
            "opponent_score": 1,
        },
    )


# ---------------------------------------------------------------------------
# POST /manual-matches/create
# ---------------------------------------------------------------------------


def test_create_manual_match_same_edition_persists_edition_on_accept(
    client: TestClient, db: Session
) -> None:
    """Same-edition manual match: request accepted, match pins that edition."""
    headers1, player1, headers2, player2 = _setup_players(client, db)
    fc26_id = get_edition_id(db, "fc26")
    league, team_a, team_b = _create_league_with_two_teams(db, "fc26", "FC26")
    try:
        response = _create_request(
            client,
            headers1,
            opponent_id=player2.id,
            my_team_id=team_a.id,
            opponent_team_id=team_b.id,
        )
        assert response.status_code == 200
        request_id = response.json()["id"]

        accept = client.post(
            f"{settings.API_V1_STR}/fifoteca/manual-matches/{request_id}/accept",
            headers=headers2,
        )
        assert accept.status_code == 200

        match = db.exec(
            select(FifotecaMatch).where(
                FifotecaMatch.player1_team_id == team_a.id,
                FifotecaMatch.player2_team_id == team_b.id,
            )
        ).first()
        assert match is not None
        assert match.edition_id == fc26_id
        assert match.room_id is None
        assert match.confirmed is True
        assert match.player1_score == 2
        assert match.player2_score == 1
        assert match.id is not None
    finally:
        db.exec(
            delete(FifotecaMatch).where(
                FifotecaMatch.player1_team_id.in_([team_a.id, team_b.id])  # type: ignore[attr-defined]
            )
        )
        db.exec(
            delete(FifotecaManualMatchRequest).where(
                FifotecaManualMatchRequest.responder_id == player2.id
            )
        )
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league.id))
        db.commit()


def test_create_manual_match_rejects_cross_edition_teams(
    client: TestClient, db: Session
) -> None:
    """FC 26 team vs FC 27 team is rejected with a 400 and a clear message."""
    headers1, player1, _headers2, player2 = _setup_players(client, db)
    league26, team26_a, _team26_b = _create_league_with_two_teams(db, "fc26", "X26")
    league27, team27_a, _team27_b = _create_league_with_two_teams(db, "fc27", "X27")
    try:
        response = _create_request(
            client,
            headers1,
            opponent_id=player2.id,
            my_team_id=team26_a.id,
            opponent_team_id=team27_a.id,
        )
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "across FIFA editions" in detail
        assert "fc26" in detail
        assert "fc27" in detail

        # Nothing was persisted
        pending = db.exec(
            select(FifotecaManualMatchRequest).where(
                FifotecaManualMatchRequest.requester_id == player1.id
            )
        ).all()
        assert pending == []
    finally:
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league26.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league26.id))
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league27.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league27.id))
        db.commit()


def test_create_manual_match_validates_both_teams_belong_to_selected_edition(
    client: TestClient, db: Session
) -> None:
    """Explicit edition_code must match the teams' edition."""
    headers1, _player1, _headers2, player2 = _setup_players(client, db)
    league26, team26_a, team26_b = _create_league_with_two_teams(db, "fc26", "S26")
    league27, _team27_a, _team27_b = _create_league_with_two_teams(db, "fc27", "S27")
    try:
        # Both FC 26 teams, but fc27 selected -> 400
        response = _create_request(
            client,
            headers1,
            opponent_id=player2.id,
            my_team_id=team26_a.id,
            opponent_team_id=team26_b.id,
            query="?edition_code=fc27",
        )
        assert response.status_code == 400
        assert "selected FIFA edition" in response.json()["detail"]

        # Both FC 26 teams and fc26 selected -> 200
        ok = _create_request(
            client,
            headers1,
            opponent_id=player2.id,
            my_team_id=team26_a.id,
            opponent_team_id=team26_b.id,
            query="?edition_code=fc26",
        )
        assert ok.status_code == 200

        # Same teams with edition_id=fc26 -> 200
        ok_by_id = _create_request(
            client,
            headers1,
            opponent_id=player2.id,
            my_team_id=team26_a.id,
            opponent_team_id=team26_b.id,
            query=f"?edition_id={get_edition_id(db, 'fc26')}",
        )
        assert ok_by_id.status_code == 200
    finally:
        db.exec(
            delete(FifotecaManualMatchRequest).where(
                FifotecaManualMatchRequest.responder_id == player2.id
            )
        )
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league26.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league26.id))
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league27.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league27.id))
        db.commit()


def test_create_manual_match_unknown_edition_code_404(
    client: TestClient, db: Session
) -> None:
    headers1, _player1, _headers2, player2 = _setup_players(client, db)
    league26, team26_a, team26_b = _create_league_with_two_teams(db, "fc26", "U26")
    try:
        response = _create_request(
            client,
            headers1,
            opponent_id=player2.id,
            my_team_id=team26_a.id,
            opponent_team_id=team26_b.id,
            query="?edition_code=fc99",
        )
        assert response.status_code == 404
    finally:
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league26.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league26.id))
        db.commit()


def test_create_manual_match_accepts_fc27_only_pair(
    client: TestClient, db: Session
) -> None:
    """A past-edition or future-edition pair works without an explicit edition."""
    headers1, _player1, headers2, player2 = _setup_players(client, db)
    league27, team27_a, team27_b = _create_league_with_two_teams(db, "fc27", "P27")
    fc27_id = get_edition_id(db, "fc27")
    try:
        response = _create_request(
            client,
            headers1,
            opponent_id=player2.id,
            my_team_id=team27_a.id,
            opponent_team_id=team27_b.id,
        )
        assert response.status_code == 200
        request_id = response.json()["id"]

        accept = client.post(
            f"{settings.API_V1_STR}/fifoteca/manual-matches/{request_id}/accept",
            headers=headers2,
        )
        assert accept.status_code == 200

        match = db.exec(
            select(FifotecaMatch).where(FifotecaMatch.player1_team_id == team27_a.id)
        ).first()
        assert match is not None
        assert match.edition_id == fc27_id
    finally:
        db.exec(
            delete(FifotecaMatch).where(
                FifotecaMatch.player1_team_id.in_([team27_a.id, team27_b.id])  # type: ignore[attr-defined]
            )
        )
        db.exec(
            delete(FifotecaManualMatchRequest).where(
                FifotecaManualMatchRequest.responder_id == player2.id
            )
        )
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league27.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league27.id))
        db.commit()


# ---------------------------------------------------------------------------
# POST /manual-matches/{id}/accept re-validates the stored request
# ---------------------------------------------------------------------------


def test_accept_rejects_legacy_cross_edition_request(
    client: TestClient, db: Session
) -> None:
    """A pre-guard cross-edition request can never become a match."""
    _headers1, player1, headers2, player2 = _setup_players(client, db)
    league26, team26, _team26_b = _create_league_with_two_teams(db, "fc26", "L26")
    league27, team27, _team27_b = _create_league_with_two_teams(db, "fc27", "L27")

    now = datetime.now(UTC)
    request = FifotecaManualMatchRequest(
        requester_id=player1.id,
        responder_id=player2.id,
        request_type=ManualMatchRequestType.CREATE,
        status=ManualMatchRequestStatus.PENDING,
        requester_team_id=team26.id,
        responder_team_id=team27.id,
        requester_score=1,
        responder_score=0,
        rating_difference=abs(team26.overall_rating - team27.overall_rating),
        created_at=now,
        expires_at=now + timedelta(hours=24),
    )
    db.add(request)
    db.commit()
    db.refresh(request)

    try:
        response = client.post(
            f"{settings.API_V1_STR}/fifoteca/manual-matches/{request.id}/accept",
            headers=headers2,
        )
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "across FIFA editions" in detail
        assert "fc26" in detail
        assert "fc27" in detail

        # No match row was created
        matches = db.exec(
            select(FifotecaMatch).where(
                FifotecaMatch.player1_team_id.in_([team26.id, team27.id])  # type: ignore[attr-defined]
            )
        ).all()
        assert matches == []
    finally:
        db.exec(
            delete(FifotecaManualMatchRequest).where(
                FifotecaManualMatchRequest.id == request.id
            )
        )
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league26.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league26.id))
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league27.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league27.id))
        db.commit()


def test_accept_rejects_request_missing_responder_team(
    client: TestClient, db: Session
) -> None:
    _headers1, player1, headers2, player2 = _setup_players(client, db)
    league26, team26, _team26_b = _create_league_with_two_teams(db, "fc26", "M26")

    now = datetime.now(UTC)
    request = FifotecaManualMatchRequest(
        requester_id=player1.id,
        responder_id=player2.id,
        request_type=ManualMatchRequestType.CREATE,
        status=ManualMatchRequestStatus.PENDING,
        requester_team_id=team26.id,
        responder_team_id=None,
        requester_score=1,
        responder_score=0,
        rating_difference=1,
        created_at=now,
        expires_at=now + timedelta(hours=24),
    )
    db.add(request)
    db.commit()
    db.refresh(request)

    try:
        response = client.post(
            f"{settings.API_V1_STR}/fifoteca/manual-matches/{request.id}/accept",
            headers=headers2,
        )
        assert response.status_code == 400
        assert "no valid team" in response.json()["detail"]
    finally:
        db.exec(
            delete(FifotecaManualMatchRequest).where(
                FifotecaManualMatchRequest.id == request.id
            )
        )
        db.exec(delete(FifaTeam).where(FifaTeam.league_id == league26.id))
        db.exec(delete(FifaLeague).where(FifaLeague.id == league26.id))
        db.commit()
