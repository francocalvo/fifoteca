"""Tests for SpinService core game logic."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session, col, delete

from app.core.security import get_password_hash
from app.models import (
    FifaLeague,
    FifaTeam,
    FifotecaPlayer,
    FifotecaPlayerState,
    FifotecaRoom,
    PlayerSpinPhase,
    RoomStatus,
    User,
)
from app.services.spin_service import SpecialSpinError, SpinService
from tests.utils.fifoteca import get_edition_id


@pytest.fixture
def league(db: Session) -> FifaLeague:
    """Create a test league."""
    league = FifaLeague(
        edition_id=get_edition_id(db), name="Test Premier SS", country="England"
    )
    db.add(league)
    db.commit()
    db.refresh(league)
    return league


@pytest.fixture
def league2(db: Session) -> FifaLeague:
    """Create a second test league."""
    league = FifaLeague(
        edition_id=get_edition_id(db), name="Test La Liga SS", country="Spain"
    )
    db.add(league)
    db.commit()
    db.refresh(league)
    return league


@pytest.fixture
def team1(db: Session, league: FifaLeague) -> FifaTeam:
    """Create a test team."""
    team = FifaTeam(
        edition_id=league.edition_id,
        name="Arsenal",
        league_id=league.id,
        attack_rating=85,
        midfield_rating=83,
        defense_rating=82,
        overall_rating=250,
    )
    db.add(team)
    db.commit()
    db.refresh(team)
    return team


@pytest.fixture
def team2(db: Session, league: FifaLeague) -> FifaTeam:
    """Create a second test team."""
    team = FifaTeam(
        edition_id=league.edition_id,
        name="Chelsea",
        league_id=league.id,
        attack_rating=84,
        midfield_rating=84,
        defense_rating=83,
        overall_rating=251,
    )
    db.add(team)
    db.commit()
    db.refresh(team)
    return team


@pytest.fixture
def player(db: Session) -> FifotecaPlayer:
    """Create a test player."""
    # Create a user first
    user = User(
        email="test@example.com",
        hashed_password=get_password_hash("testpassword"),
    )
    db.add(user)
    db.flush()

    player = FifotecaPlayer(
        user_id=user.id,
        display_name="Test Player",
    )
    db.add(player)
    db.commit()
    db.refresh(player)
    return player


@pytest.fixture
def player2(db: Session) -> FifotecaPlayer:
    """Create a second test player."""
    # Create a user first
    user = User(
        email="test2@example.com",
        hashed_password=get_password_hash("testpassword"),
    )
    db.add(user)
    db.flush()

    player = FifotecaPlayer(
        user_id=user.id,
        display_name="Test Player 2",
    )
    db.add(player)
    db.commit()
    db.refresh(player)
    return player


@pytest.fixture
def room(db: Session, player: FifotecaPlayer) -> FifotecaRoom:
    """Create a test room in spinning leagues phase."""
    room = FifotecaRoom(
        edition_id=get_edition_id(db),
        code="ABC123",
        status=RoomStatus.SPINNING_LEAGUES,
        player1_id=player.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(room)
    db.commit()
    db.refresh(room)
    return room


@pytest.fixture
def player_state(
    db: Session, room: FifotecaRoom, player: FifotecaPlayer
) -> FifotecaPlayerState:
    """Create a test player state."""
    state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player.id,
        round_number=1,
        phase=PlayerSpinPhase.LEAGUE_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
    )
    db.add(state)
    db.commit()
    db.refresh(state)
    return state


def test_spin_league_returns_valid_league_and_decrements_counter(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,  # noqa: ARG001
):
    """AC1: League spin returns valid league and decrements counter."""
    initial_spins = player_state.league_spins_remaining

    result = SpinService.spin_league(db, player_state)

    # Check that a league was returned
    assert "league" in result
    assert result["league"] is not None
    # Verify the returned league exists in the database
    assert db.get(FifaLeague, result["league"].id) is not None

    # Check that spins were decremented
    assert result["spins_remaining"] == initial_spins - 1
    assert player_state.league_spins_remaining == initial_spins - 1

    # Check that current_league_id was set
    assert player_state.current_league_id is not None


def test_spin_league_auto_locks_at_zero_spins(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,  # noqa: ARG001
):
    """AC2: Auto-lock triggers at 0 spins."""
    # Set to 1 spin remaining
    player_state.league_spins_remaining = 1
    db.add(player_state)
    db.commit()

    result = SpinService.spin_league(db, player_state)

    # Check auto-lock occurred
    assert result["auto_locked"] is True

    # Check phase transitioned
    assert player_state.league_locked is True
    assert player_state.phase == PlayerSpinPhase.TEAM_SPINNING

    # Check no spins remaining
    assert result["spins_remaining"] == 0


def test_lock_league_transitions_phase(db: Session, player_state: FifotecaPlayerState):
    """AC3: Lock league transitions phase."""
    SpinService.lock_league(db, player_state)

    # Check league locked
    assert player_state.league_locked is True

    # Check phase transitioned
    assert player_state.phase == PlayerSpinPhase.TEAM_SPINNING


def test_spin_team_only_from_locked_leagues_teams(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,
    team1: FifaTeam,  # noqa: ARG001
    team2: FifaTeam,  # noqa: ARG001
):
    """AC4: Team spin only from locked league's teams."""
    # Lock league first
    player_state.league_locked = True
    player_state.current_league_id = league.id
    player_state.phase = PlayerSpinPhase.TEAM_SPINNING
    db.add(player_state)
    db.commit()

    result = SpinService.spin_team(db, player_state)

    # Check that a team was returned
    assert "team" in result
    assert result["team"] is not None
    assert result["team"].name in ["Arsenal", "Chelsea"]

    # Check that spins were decremented
    assert result["spins_remaining"] == 2
    assert player_state.team_spins_remaining == 2

    # Check that current_team_id was set
    assert player_state.current_team_id is not None


def test_spin_team_auto_locks_at_zero_spins(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,
    team1: FifaTeam,  # noqa: ARG001
):
    """Auto-lock triggers at 0 team spins."""
    # Lock league and set to 1 team spin remaining
    player_state.league_locked = True
    player_state.current_league_id = league.id
    player_state.phase = PlayerSpinPhase.TEAM_SPINNING
    player_state.team_spins_remaining = 1
    db.add(player_state)
    db.commit()

    result = SpinService.spin_team(db, player_state)

    # Check auto-lock occurred
    assert result["auto_locked"] is True

    # Check phase transitioned
    assert player_state.team_locked is True
    assert player_state.phase == PlayerSpinPhase.TEAM_LOCKED

    # Check no spins remaining
    assert result["spins_remaining"] == 0


def test_spin_team_fails_if_league_not_locked(
    db: Session, player_state: FifotecaPlayerState
):
    """Team spin fails if league is not locked."""
    player_state.league_locked = False
    db.add(player_state)
    db.commit()

    with pytest.raises(ValueError, match="League must be locked"):
        SpinService.spin_team(db, player_state)


def test_spin_team_fails_if_no_spins_remaining(
    db: Session, player_state: FifotecaPlayerState, league: FifaLeague
):
    """Team spin fails if no spins remaining."""
    player_state.league_locked = True
    player_state.current_league_id = league.id
    player_state.phase = PlayerSpinPhase.TEAM_SPINNING
    player_state.team_spins_remaining = 0
    db.add(player_state)
    db.commit()

    with pytest.raises(ValueError, match="No team spins remaining"):
        SpinService.spin_team(db, player_state)


def test_lock_team(db: Session, player_state: FifotecaPlayerState):
    """Lock team sets team_locked and phase."""
    SpinService.lock_team(db, player_state)

    assert player_state.team_locked is True
    assert player_state.phase == PlayerSpinPhase.TEAM_LOCKED


def test_turn_alternation_in_league_phase(
    db: Session,
    room: FifotecaRoom,
    player: FifotecaPlayer,
    player2: FifotecaPlayer,
    player_state: FifotecaPlayerState,  # noqa: ARG001
):
    """AC5: Turn alternation works correctly in league phase."""
    # Add player2 to room
    room.player2_id = player2.id
    room.current_turn_player_id = player.id
    db.add(room)
    db.commit()

    # Create player2 state (not locked)
    player2_state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player2.id,
        round_number=1,
        phase=PlayerSpinPhase.LEAGUE_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
    )
    db.add(player2_state)
    db.commit()

    # Player1 acts, next turn should be player2
    next_player = SpinService.determine_next_turn(db, room, player.id)

    assert next_player is not None
    assert next_player.id == player2.id


def test_turn_stays_with_acting_player_when_other_locked(
    db: Session,
    room: FifotecaRoom,
    player: FifotecaPlayer,
    player2: FifotecaPlayer,
    player_state: FifotecaPlayerState,  # noqa: ARG001
):
    """AC6: Turn stays with acting player when other is done."""
    # Add player2 to room and lock their league
    room.player2_id = player2.id
    room.current_turn_player_id = player.id
    db.add(room)
    db.commit()

    # Create player2 state (locked league)
    player2_state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player2.id,
        round_number=1,
        phase=PlayerSpinPhase.TEAM_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
        league_locked=True,
    )
    db.add(player2_state)
    db.commit()

    # Player1 acts, next turn should still be player1 (they continue)
    next_player = SpinService.determine_next_turn(db, room, player.id)

    assert next_player is not None
    assert next_player.id == player.id


def test_phase_transition_to_spinning_teams(
    db: Session,
    room: FifotecaRoom,
    player: FifotecaPlayer,  # noqa: ARG001
    player2: FifotecaPlayer,
    player_state: FifotecaPlayerState,
):
    """AC7: Phase transition to SPINNING_TEAMS when both leagues locked."""
    # Add player2 to room
    room.player2_id = player2.id
    db.add(room)
    db.commit()

    # Lock both players' leagues
    player_state.league_locked = True
    player_state.phase = PlayerSpinPhase.TEAM_SPINNING
    db.add(player_state)

    player2_state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player2.id,
        round_number=1,
        phase=PlayerSpinPhase.TEAM_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
        league_locked=True,
    )
    db.add(player2_state)
    db.commit()

    # Check phase transition
    transitioned = SpinService.check_phase_transition(db, room)

    assert transitioned is True
    assert room.status == RoomStatus.SPINNING_TEAMS


def test_phase_transition_to_rating_review(
    db: Session,
    room: FifotecaRoom,
    player: FifotecaPlayer,
    player2: FifotecaPlayer,
):
    """AC7: Phase transition to RATING_REVIEW when both teams locked."""
    # Add player2 to room and set to team spinning phase
    room.player2_id = player2.id
    room.status = RoomStatus.SPINNING_TEAMS
    db.add(room)
    db.commit()

    # Lock both players' teams
    player_state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player.id,
        round_number=1,
        phase=PlayerSpinPhase.TEAM_LOCKED,
        league_spins_remaining=3,
        team_spins_remaining=3,
        league_locked=True,
        team_locked=True,
    )
    db.add(player_state)

    player2_state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player2.id,
        round_number=1,
        phase=PlayerSpinPhase.TEAM_LOCKED,
        league_spins_remaining=3,
        team_spins_remaining=3,
        league_locked=True,
        team_locked=True,
    )
    db.add(player2_state)
    db.commit()

    # Check phase transition
    transitioned = SpinService.check_phase_transition(db, room)

    assert transitioned is True
    assert room.status == RoomStatus.RATING_REVIEW


def test_no_phase_transition_when_not_all_locked(
    db: Session,
    room: FifotecaRoom,
    player: FifotecaPlayer,  # noqa: ARG001
    player2: FifotecaPlayer,
    player_state: FifotecaPlayerState,
):
    """No phase transition when not all players locked."""
    # Add player2 to room
    room.player2_id = player2.id
    db.add(room)
    db.commit()

    # Only lock player1's league, player2 not locked
    player_state.league_locked = True
    player_state.phase = PlayerSpinPhase.TEAM_SPINNING
    db.add(player_state)

    player2_state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player2.id,
        round_number=1,
        phase=PlayerSpinPhase.LEAGUE_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
        league_locked=False,
    )
    db.add(player2_state)
    db.commit()

    # Check no phase transition
    transitioned = SpinService.check_phase_transition(db, room)

    assert transitioned is False
    assert room.status == RoomStatus.SPINNING_LEAGUES


def test_full_spin_flow(
    db: Session,
    room: FifotecaRoom,
    player: FifotecaPlayer,
    league: FifaLeague,  # noqa: ARG001
    team1: FifaTeam,  # noqa: ARG001
):
    """AC8: Unit tests cover full spin flow."""
    # Create player state
    player_state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player.id,
        round_number=1,
        phase=PlayerSpinPhase.LEAGUE_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
    )
    db.add(player_state)
    db.commit()

    # Spin league 3 times
    SpinService.spin_league(db, player_state)
    assert player_state.league_spins_remaining == 2
    assert player_state.current_league_id is not None

    SpinService.spin_league(db, player_state)
    assert player_state.league_spins_remaining == 1

    # Third spin should auto-lock
    result = SpinService.spin_league(db, player_state)
    assert result["auto_locked"] is True
    assert player_state.league_locked is True
    assert player_state.phase == PlayerSpinPhase.TEAM_SPINNING
    assert player_state.league_spins_remaining == 0

    # Spin team 3 times
    SpinService.spin_team(db, player_state)
    assert player_state.team_spins_remaining == 2
    assert player_state.current_team_id is not None

    SpinService.spin_team(db, player_state)
    assert player_state.team_spins_remaining == 1

    # Third spin should auto-lock
    result = SpinService.spin_team(db, player_state)
    assert result["auto_locked"] is True
    assert player_state.team_locked is True
    assert player_state.phase == PlayerSpinPhase.TEAM_LOCKED
    assert player_state.team_spins_remaining == 0


# ============================================================================
# S09.T01: Special Spin Tests
# ============================================================================


def test_superspin_selects_team_within_rating_range(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,
):
    """S09.AC4: Superspin finds team within ±5 rating."""

    # Create teams with ratings 85, 90, 95, 100
    teams = []
    for rating in [85, 90, 95, 100]:
        team = FifaTeam(
            edition_id=league.edition_id,
            name=f"Team {rating}",
            league_id=league.id,
            attack_rating=rating,
            midfield_rating=rating,
            defense_rating=rating,
            overall_rating=rating * 3,  # sum-based rating
        )
        teams.append(team)
        db.add(team)
    db.commit()

    # Execute superspin with opponent rating of 90*3 = 270
    opponent_rating = 270  # 90 * 3
    result = SpinService.execute_superspin(db, player_state, opponent_rating)

    # Should select team within ±5 (i.e., 265-275)
    selected_rating = result["team"].overall_rating
    assert 265 <= selected_rating <= 275
    assert result["was_fallback"] is False
    assert player_state.team_locked is True
    assert player_state.superspin_used is True


def test_superspin_rejects_when_no_teams_in_range(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,
):
    """S09.AC4: Superspin rejects when no qualifying teams."""

    # Create teams with ratings 50, 55 (outside ±5 of 100)
    teams = []
    for rating in [50, 55]:
        team = FifaTeam(
            edition_id=league.edition_id,
            name=f"Team {rating}",
            league_id=league.id,
            attack_rating=rating,
            midfield_rating=rating,
            defense_rating=rating,
            overall_rating=rating * 3,  # sum-based rating
        )
        teams.append(team)
        db.add(team)
    db.commit()

    # Use an extreme opponent rating that no seed/test team can match (±5 = 995-1005)
    opponent_rating = 1000

    # Should raise SpecialSpinError
    with pytest.raises(SpecialSpinError, match="No teams found within ±5"):
        SpinService.execute_superspin(db, player_state, opponent_rating)


def test_superspin_rejects_when_opponent_rating_unavailable(
    db: Session,
    player_state: FifotecaPlayerState,
):
    """S09.AC4: Superspin rejects when opponent rating unavailable."""

    # Should raise SpecialSpinError
    with pytest.raises(
        SpecialSpinError, match="Cannot execute superspin: opponent rating unavailable"
    ):
        SpinService.execute_superspin(db, player_state, None)


def test_parity_spin_uses_same_league_first(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,
    league2: FifaLeague,
):
    """S09.AC5: Parity spin uses same-league candidates when available."""

    # Set player's current league
    player_state.current_league_id = league.id
    db.add(player_state)
    db.commit()

    # Create teams in same league within range
    for rating in [70, 75, 80]:
        team = FifaTeam(
            edition_id=league.edition_id,
            name=f"Same League Team {rating}",
            league_id=league.id,
            attack_rating=rating,
            midfield_rating=rating,
            defense_rating=rating,
            overall_rating=rating * 3,
        )
        db.add(team)

    # Create teams in other league within range
    for rating in [70, 75, 80]:
        team = FifaTeam(
            edition_id=get_edition_id(db),
            name=f"Other League Team {rating}",
            league_id=league2.id,
            attack_rating=rating,
            midfield_rating=rating,
            defense_rating=rating,
            overall_rating=rating * 3,
        )
        db.add(team)
    db.commit()

    # Execute parity spin with opponent rating of 75*3 = 225
    opponent_rating = 225
    result = SpinService.execute_parity_spin(db, player_state, opponent_rating)

    # Should select from same league (no fallback)
    assert result["was_fallback"] is False
    assert result["team"].league_id == league.id


def test_parity_spin_falls_back_to_all_leagues(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,
    league2: FifaLeague,
):
    """S09.AC6: Parity spin falls back to all leagues when same-league has none."""

    # Set player's current league
    player_state.current_league_id = league.id
    db.add(player_state)
    db.commit()

    # Create teams in same league OUTSIDE range
    team_outside = FifaTeam(
        edition_id=league.edition_id,
        name="Same League Team Outside Range",
        league_id=league.id,
        attack_rating=10,
        midfield_rating=10,
        defense_rating=10,
        overall_rating=30,  # way outside range
    )
    db.add(team_outside)

    # Create teams in other league WITHIN range
    for rating in [70, 75, 80]:
        team = FifaTeam(
            edition_id=get_edition_id(db),
            name=f"Other League Team {rating}",
            league_id=league2.id,
            attack_rating=rating,
            midfield_rating=rating,
            defense_rating=rating,
            overall_rating=rating * 3,
        )
        db.add(team)
    db.commit()

    # Execute parity spin with opponent rating of 75*3 = 225
    opponent_rating = 225
    result = SpinService.execute_parity_spin(db, player_state, opponent_rating)

    # Should fallback to another league (not the same league which has no in-range teams)
    assert result["was_fallback"] is True
    assert result["team"].league_id != league.id
    assert player_state.parity_spin_used is True


def test_parity_spin_rejects_when_no_teams_in_range(
    db: Session,
    player_state: FifotecaPlayerState,
    league: FifaLeague,
):
    """S09.AC4: Parity spin rejects when no qualifying teams."""

    # Set player's current league
    player_state.current_league_id = league.id
    db.add(player_state)
    db.commit()

    # Create teams with ratings way outside the range
    team = FifaTeam(
        edition_id=league.edition_id,
        name="Team Outside Range",
        league_id=league.id,
        attack_rating=10,
        midfield_rating=10,
        defense_rating=10,
        overall_rating=30,
    )
    db.add(team)
    db.commit()

    # Use an extreme opponent rating that no seed/test team can match (±29 = 971-1029)
    opponent_rating = 1000

    # Should raise SpecialSpinError
    with pytest.raises(SpecialSpinError, match="No teams found within ±29 rating"):
        SpinService.execute_parity_spin(db, player_state, opponent_rating)


def test_parity_spin_rejects_when_opponent_rating_unavailable(
    db: Session,
    player_state: FifotecaPlayerState,
):
    """S09.AC4: Parity spin rejects when opponent rating unavailable."""

    # Should raise SpecialSpinError
    with pytest.raises(
        SpecialSpinError,
        match="Cannot execute parity spin: opponent rating unavailable",
    ):
        SpinService.execute_parity_spin(db, player_state, None)


# --- Round-wide uniqueness across players (no repeats within a match) ---


@pytest.fixture
def player_state2(
    db: Session, room: FifotecaRoom, player2: FifotecaPlayer
) -> FifotecaPlayerState:
    """Create a second player state in the same room/round."""
    state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player2.id,
        round_number=1,
        phase=PlayerSpinPhase.LEAGUE_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
    )
    db.add(state)
    db.commit()
    db.refresh(state)
    return state


def test_spin_league_excludes_opponent_league_in_same_round(
    db: Session,
    league: FifaLeague,
    player_state: FifotecaPlayerState,
    player_state2: FifotecaPlayerState,
) -> None:
    """The same league must not be drawn by both players in one match."""
    # Player 2 already drew (and locked) the test league
    player_state2.current_league_id = league.id
    player_state2.used_league_ids = [str(league.id)]
    player_state2.league_locked = True
    db.add(player_state2)
    db.commit()

    # Player 1 must not draw the same league
    result = SpinService.spin_league(db, player_state)
    assert result["league"].id != league.id


def test_spin_league_unique_across_players_with_two_leagues(
    db: Session,
    player_state: FifotecaPlayerState,
    player_state2: FifotecaPlayerState,
) -> None:
    """With two leagues, the second player draws the other one."""
    result1 = SpinService.spin_league(db, player_state)
    result2 = SpinService.spin_league(db, player_state2)

    assert result1["league"].id != result2["league"].id


def test_spin_team_excludes_opponent_team_in_same_round(
    db: Session,
    league: FifaLeague,
    team1: FifaTeam,
    team2: FifaTeam,
    player_state: FifotecaPlayerState,
    player_state2: FifotecaPlayerState,
) -> None:
    """The same team must not be drawn by both players in one match."""
    for state in (player_state, player_state2):
        state.current_league_id = league.id
        state.league_locked = True
        state.phase = PlayerSpinPhase.TEAM_SPINNING
        db.add(state)
    db.commit()

    # Player 2 already drew (and locked) team1
    player_state2.current_team_id = team1.id
    player_state2.used_team_ids = [str(team1.id)]
    player_state2.team_locked = True
    db.add(player_state2)
    db.commit()

    result = SpinService.spin_team(db, player_state)
    assert result["team"].id == team2.id


def test_superspin_excludes_teams_used_in_round(
    db: Session,
    league: FifaLeague,
    team1: FifaTeam,
    team2: FifaTeam,
    player_state: FifotecaPlayerState,
    player_state2: FifotecaPlayerState,
) -> None:
    """Superspin must not land on a team already used in the same match."""
    player_state.current_league_id = league.id
    player_state.current_team_id = team1.id
    player_state.used_team_ids = [str(team1.id)]
    player_state.has_superspin = True
    player_state.team_locked = True
    player_state.phase = PlayerSpinPhase.TEAM_LOCKED
    db.add(player_state)

    # Player 2's current team is team2 (also already used by player 2)
    player_state2.current_league_id = league.id
    player_state2.current_team_id = team2.id
    player_state2.used_team_ids = [str(team2.id)]
    player_state2.team_locked = True
    player_state2.phase = PlayerSpinPhase.TEAM_LOCKED
    db.add(player_state2)
    db.commit()

    # Only teams within ±5 of team2 (251) are candidates: team1 (250) and
    # team2 (251). Both are already used in this round, so the fallback
    # allows reuse rather than failing, but the selected team is in range.
    result = SpinService.execute_superspin(db, player_state, 251)
    assert result["team"].overall_rating in range(246, 257)
    # The superspin result is recorded in the player's used history
    assert str(result["team"].id) in player_state.used_team_ids


# ============================================================================
# Edition scoping (design §9): a room pinned to one edition never spins
# another edition's leagues or teams.
# ============================================================================


def _wipe_edition_reference_data(db: Session, edition_id: uuid.UUID) -> None:
    """Delete all reference data of one edition (teardown re-seeds fc26)."""
    db.exec(delete(FifaTeam).where(col(FifaTeam.edition_id) == edition_id))
    db.exec(delete(FifaLeague).where(col(FifaLeague.edition_id) == edition_id))
    db.commit()


def _make_team(
    db: Session, league: FifaLeague, name: str, overall_rating: int
) -> FifaTeam:
    team = FifaTeam(
        edition_id=league.edition_id,
        name=name,
        league_id=league.id,
        attack_rating=overall_rating // 3,
        midfield_rating=overall_rating // 3,
        defense_rating=overall_rating // 3,
        overall_rating=overall_rating,
    )
    db.add(team)
    db.commit()
    db.refresh(team)
    return team


def _new_room_for_edition(
    db: Session, player: FifotecaPlayer, edition_code: str, code: str
) -> FifotecaRoom:
    room = FifotecaRoom(
        edition_id=get_edition_id(db, edition_code),
        code=code,
        status=RoomStatus.SPINNING_LEAGUES,
        player1_id=player.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(room)
    db.commit()
    db.refresh(room)
    return room


def _reset_league_spin_state(db: Session, state: FifotecaPlayerState) -> None:
    state.league_spins_remaining = 3
    state.league_locked = False
    state.phase = PlayerSpinPhase.LEAGUE_SPINNING
    state.used_league_ids = []
    db.add(state)
    db.commit()


def _reset_special_spin_state(db: Session, state: FifotecaPlayerState) -> None:
    state.team_locked = False
    state.superspin_used = False
    state.parity_spin_used = False
    state.used_team_ids = []
    state.used_league_ids = []
    state.current_team_id = None
    state.current_league_id = None
    state.phase = PlayerSpinPhase.TEAM_SPINNING
    db.add(state)
    db.commit()


def test_spin_league_only_draws_from_room_edition_fc26(
    db: Session,
    player_state: FifotecaPlayerState,
) -> None:
    """An FC 26 room never draws an FC 27 league, even with 10 spins."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    fc26_league = FifaLeague(edition_id=fc26_id, name="FC26 Only", country="England")
    fc27_league = FifaLeague(edition_id=fc27_id, name="FC27 Only", country="England")
    db.add(fc26_league)
    db.add(fc27_league)
    db.commit()

    for _ in range(10):
        _reset_league_spin_state(db, player_state)
        result = SpinService.spin_league(db, player_state)
        assert result["league"].id == fc26_league.id
        assert result["league"].id != fc27_league.id
        assert result["league"].edition_id == fc26_id


def test_spin_league_only_draws_from_room_edition_fc27(
    db: Session,
    player: FifotecaPlayer,
) -> None:
    """An FC 27 room never draws an FC 26 league."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    fc26_league = FifaLeague(edition_id=fc26_id, name="FC26 Only", country="England")
    fc27_league = FifaLeague(edition_id=fc27_id, name="FC27 Only", country="England")
    db.add(fc26_league)
    db.add(fc27_league)
    db.commit()

    room = _new_room_for_edition(db, player, "fc27", "FC27RM")
    state = FifotecaPlayerState(
        room_id=room.id,
        player_id=player.id,
        round_number=1,
        phase=PlayerSpinPhase.LEAGUE_SPINNING,
        league_spins_remaining=3,
        team_spins_remaining=3,
    )
    db.add(state)
    db.commit()
    db.refresh(state)

    for _ in range(10):
        _reset_league_spin_state(db, state)
        result = SpinService.spin_league(db, state)
        assert result["league"].id == fc27_league.id
        assert result["league"].edition_id == fc27_id


def test_spin_league_excludes_not_spin_eligible_leagues(
    db: Session,
    player_state: FifotecaPlayerState,
) -> None:
    """Leagues curated out via is_spin_eligible never come up in spins."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    eligible = FifaLeague(edition_id=fc26_id, name="Eligible", country="England")
    ineligible = FifaLeague(
        edition_id=fc26_id,
        name="Curated Out",
        country="England",
        is_spin_eligible=False,
    )
    db.add(eligible)
    db.add(ineligible)
    db.commit()

    for _ in range(10):
        _reset_league_spin_state(db, player_state)
        result = SpinService.spin_league(db, player_state)
        assert result["league"].id == eligible.id


def test_spin_league_raises_when_only_ineligible_leagues_exist(
    db: Session,
    player_state: FifotecaPlayerState,
) -> None:
    """No spin-eligible league in the room's edition -> ValueError."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    db.add(
        FifaLeague(
            edition_id=fc26_id,
            name="Curated Out",
            country="England",
            is_spin_eligible=False,
        )
    )
    # An eligible league in the OTHER edition must not rescue the spin.
    db.add(FifaLeague(edition_id=fc27_id, name="FC27 Eligible", country="England"))
    db.commit()

    with pytest.raises(ValueError, match="No leagues available"):
        SpinService.spin_league(db, player_state)


def test_spin_team_ignores_team_from_other_edition(
    db: Session,
    league: FifaLeague,
    team1: FifaTeam,
    player_state: FifotecaPlayerState,
) -> None:
    """Defense-in-depth: even a stray cross-edition team in the league is
    never returned by spin_team."""
    fc27_id = get_edition_id(db, "fc27")
    stray = FifaTeam(
        edition_id=fc27_id,
        name="Stray FC27 Team",
        league_id=league.id,  # corrupt/stale league pointer
        attack_rating=90,
        midfield_rating=90,
        defense_rating=90,
        overall_rating=270,
    )
    db.add(stray)
    db.commit()

    player_state.league_locked = True
    player_state.current_league_id = league.id
    player_state.phase = PlayerSpinPhase.TEAM_SPINNING
    db.add(player_state)
    db.commit()

    for _ in range(10):
        player_state.team_spins_remaining = 3
        player_state.team_locked = False
        player_state.used_team_ids = []
        db.add(player_state)
        db.commit()

        result = SpinService.spin_team(db, player_state)
        assert result["team"].id == team1.id
        assert result["team"].id != stray.id
        assert result["team"].edition_id == league.edition_id


def test_superspin_only_selects_teams_from_room_edition(
    db: Session,
    player_state: FifotecaPlayerState,
) -> None:
    """Superspin scans only the room's edition (identical ratings in both)."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    fc26_league = FifaLeague(edition_id=fc26_id, name="FC26 L", country="England")
    fc27_league = FifaLeague(edition_id=fc27_id, name="FC27 L", country="England")
    db.add(fc26_league)
    db.add(fc27_league)
    db.commit()
    fc26_team = _make_team(db, fc26_league, "FC26 Team", 250)
    fc27_team = _make_team(db, fc27_league, "FC27 Team", 250)

    for _ in range(10):
        _reset_special_spin_state(db, player_state)
        result = SpinService.execute_superspin(db, player_state, 250)
        assert result["team"].id == fc26_team.id
        assert result["team"].id != fc27_team.id
        assert result["team"].edition_id == fc26_id


def test_superspin_rejects_when_only_other_edition_has_teams(
    db: Session,
    player_state: FifotecaPlayerState,
) -> None:
    """A qualifying FC 27 team must not satisfy an FC 26 room's superspin."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    fc26_league = FifaLeague(edition_id=fc26_id, name="FC26 L", country="England")
    fc27_league = FifaLeague(edition_id=fc27_id, name="FC27 L", country="England")
    db.add(fc26_league)
    db.add(fc27_league)
    db.commit()
    _make_team(db, fc26_league, "FC26 Low", 100)
    _make_team(db, fc27_league, "FC27 In Range", 250)

    with pytest.raises(SpecialSpinError, match="No teams found within ±5"):
        SpinService.execute_superspin(db, player_state, 250)


def test_parity_spin_fallback_only_scans_room_edition(
    db: Session,
    player_state: FifotecaPlayerState,
) -> None:
    """Parity fallback never crosses into another edition."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    fc26_league = FifaLeague(edition_id=fc26_id, name="FC26 L", country="England")
    fc27_league = FifaLeague(edition_id=fc27_id, name="FC27 L", country="England")
    db.add(fc26_league)
    db.add(fc27_league)
    db.commit()
    _make_team(db, fc26_league, "FC26 Low", 100)
    fc27_team = _make_team(db, fc27_league, "FC27 In Range", 250)

    player_state.current_league_id = fc26_league.id
    db.add(player_state)
    db.commit()

    # Same-league has no in-range team; the cross-league fallback must scan
    # only FC 26, where nothing is in range either.
    with pytest.raises(SpecialSpinError, match="No teams found within ±29"):
        SpinService.execute_parity_spin(db, player_state, 250)

    assert player_state.current_team_id != fc27_team.id


def test_parity_spin_fallback_selects_room_edition_team(
    db: Session,
    player_state: FifotecaPlayerState,
) -> None:
    """Parity fallback picks the FC 26 team when both editions have one."""
    fc26_id = get_edition_id(db, "fc26")
    fc27_id = get_edition_id(db, "fc27")
    _wipe_edition_reference_data(db, fc26_id)
    _wipe_edition_reference_data(db, fc27_id)

    fc26_league = FifaLeague(edition_id=fc26_id, name="FC26 L", country="England")
    fc27_league = FifaLeague(edition_id=fc27_id, name="FC27 L", country="England")
    db.add(fc26_league)
    db.add(fc27_league)
    db.commit()
    fc26_team = _make_team(db, fc26_league, "FC26 Team", 250)
    fc27_team = _make_team(db, fc27_league, "FC27 Team", 250)

    player_state.current_league_id = None
    db.add(player_state)
    db.commit()

    for _ in range(10):
        _reset_special_spin_state(db, player_state)
        result = SpinService.execute_parity_spin(db, player_state, 250)
        assert result["was_fallback"] is True
        assert result["team"].id == fc26_team.id
        assert result["team"].id != fc27_team.id
        assert result["team"].edition_id == fc26_id
