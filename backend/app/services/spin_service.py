"""SpinService for Fifoteca core game logic.

This service handles league and team spins, locking, turn management,
and phase transitions for the turn-based spin game.
"""

import random
import uuid

from sqlmodel import Session, col, select

from app.models import (
    FifaLeague,
    FifaTeam,
    FifotecaPlayer,
    FifotecaPlayerState,
    FifotecaRoom,
    PlayerSpinPhase,
    RoomStatus,
)


# Special spin exceptions
class SpecialSpinError(Exception):
    """Base exception for special spin validation errors."""

    pass


class SpinService:
    """Service for Fifoteca spin and lock logic."""

    @staticmethod
    def _room_edition_id(
        session: Session, player_state: FifotecaPlayerState
    ) -> uuid.UUID:
        """Return the edition id of the room this player state belongs to.

        Every reference-data scan in SpinService is scoped to this id so a
        room pinned to one edition can never spin another edition's data
        (design §6).
        """
        room = session.get(FifotecaRoom, player_state.room_id)
        if room is None:
            raise ValueError("Room not found for player state")
        return room.edition_id

    @staticmethod
    def _get_round_used_ids(
        session: Session, player_state: FifotecaPlayerState
    ) -> tuple[set[str], set[str]]:
        """Get league and team IDs already used in the current round by ALL players.

        A match is a single round between two players, so uniqueness is
        enforced across both players' spin histories to prevent repeated
        leagues/teams within the same match.

        Args:
            session: Database session.
            player_state: The player state to derive room/round from.

        Returns:
            Tuple of (used_league_ids, used_team_ids) as sets of string IDs.
        """
        statement = select(FifotecaPlayerState).where(
            FifotecaPlayerState.room_id == player_state.room_id,
            FifotecaPlayerState.round_number == player_state.round_number,
        )
        round_states = session.exec(statement).all()

        used_leagues: set[str] = set()
        used_teams: set[str] = set()
        for state in round_states:
            used_leagues.update(state.used_league_ids or [])
            used_teams.update(state.used_team_ids or [])

        return used_leagues, used_teams

    @staticmethod
    def spin_league(session: Session, player_state: FifotecaPlayerState) -> dict:
        """Pick random league and decrement spins remaining.

        Each spin within the same round must yield a unique league.

        Args:
            session: Database session.
            player_state: The player state to spin for.

        Returns:
            Dictionary with spin result:
                {"league": FifaLeague, "spins_remaining": int}

        Raises:
            ValueError: If no leagues available or player has no spins remaining.
        """
        if player_state.league_spins_remaining <= 0:
            raise ValueError("No league spins remaining")

        # Get leagues of the room's edition only (never another edition's)
        edition_id = SpinService._room_edition_id(session, player_state)
        statement = select(FifaLeague).where(
            FifaLeague.edition_id == edition_id,
            col(FifaLeague.is_spin_eligible).is_(True),
        )
        leagues = list(session.exec(statement).all())

        # Exclude leagues already used in this round (by either player)
        round_used_leagues, _ = SpinService._get_round_used_ids(session, player_state)
        if round_used_leagues:
            available = [lg for lg in leagues if str(lg.id) not in round_used_leagues]
            if available:
                leagues = available
            # Fallback: every league was already used this round (very small
            # dataset) — allow reuse rather than breaking the game.

        if not leagues:
            raise ValueError("No leagues available")

        # Pick random league
        league = random.choice(leagues)

        # Track this league as used (own history only; exclusion above uses
        # the round-wide set so neither player repeats a league in the match)
        own_used = set(player_state.used_league_ids or [])
        player_state.used_league_ids = list(own_used | {str(league.id)})

        # Update player state
        player_state.current_league_id = league.id
        player_state.league_spins_remaining -= 1

        # Auto-lock if this was the last spin
        auto_locked = False
        if player_state.league_spins_remaining == 0:
            SpinService.lock_league(session, player_state)
            auto_locked = True

        session.add(player_state)
        session.commit()
        session.refresh(player_state)

        return {
            "league": league,
            "spins_remaining": player_state.league_spins_remaining,
            "auto_locked": auto_locked,
        }

    @staticmethod
    def lock_league(session: Session, player_state: FifotecaPlayerState) -> None:
        """Lock current league and transition to team spinning phase.

        Args:
            session: Database session.
            player_state: The player state to lock.
        """
        player_state.league_locked = True
        player_state.phase = PlayerSpinPhase.TEAM_SPINNING

        session.add(player_state)
        session.commit()

    @staticmethod
    def spin_team(session: Session, player_state: FifotecaPlayerState) -> dict:
        """Pick random team from locked league.

        Each spin within the same round must yield a unique team.

        Args:
            session: Database session.
            player_state: The player state to spin for.

        Returns:
            Dictionary with spin result:
                {"team": FifaTeam, "spins_remaining": int}

        Raises:
            ValueError: If league not locked, no teams in league,
                       or no spins remaining.
        """
        if not player_state.league_locked:
            raise ValueError("League must be locked before spinning teams")

        if player_state.team_spins_remaining <= 0:
            raise ValueError("No team spins remaining")

        if not player_state.current_league_id:
            raise ValueError("No league selected")

        # Get teams from current league. Already scoped by the league FK
        # (a league belongs to exactly one edition); the edition predicate is
        # defense-in-depth so a stale/cross-edition league id cannot leak.
        edition_id = SpinService._room_edition_id(session, player_state)
        statement = select(FifaTeam).where(
            FifaTeam.league_id == player_state.current_league_id,
            FifaTeam.edition_id == edition_id,
        )
        teams = list(session.exec(statement).all())

        # Exclude teams already used in this round (by either player)
        _, round_used_teams = SpinService._get_round_used_ids(session, player_state)
        if round_used_teams:
            available = [t for t in teams if str(t.id) not in round_used_teams]
            if available:
                teams = available
            # Fallback: every team in the league was already used this round
            # (very small league) — allow reuse rather than breaking the game.

        if not teams:
            raise ValueError("No teams available in selected league")

        # Pick random team
        team = random.choice(teams)

        # Track this team as used (own history only; exclusion above uses the
        # round-wide set so neither player repeats a team in the match)
        own_used_teams = set(player_state.used_team_ids or [])
        player_state.used_team_ids = list(own_used_teams | {str(team.id)})

        # Update player state
        player_state.current_team_id = team.id
        player_state.team_spins_remaining -= 1

        # Auto-lock if this was the last spin
        auto_locked = False
        if player_state.team_spins_remaining == 0:
            SpinService.lock_team(session, player_state)
            auto_locked = True

        session.add(player_state)
        session.commit()
        session.refresh(player_state)

        return {
            "team": team,
            "spins_remaining": player_state.team_spins_remaining,
            "auto_locked": auto_locked,
        }

    @staticmethod
    def lock_team(session: Session, player_state: FifotecaPlayerState) -> None:
        """Lock current team.

        Args:
            session: Database session.
            player_state: The player state to lock.
        """
        player_state.team_locked = True
        player_state.phase = PlayerSpinPhase.TEAM_LOCKED

        session.add(player_state)
        session.commit()

    @staticmethod
    def determine_next_turn(
        session: Session, room: FifotecaRoom, acting_player_id: uuid.UUID
    ) -> FifotecaPlayer | None:
        """Determine who goes next based on turn interleaving rules.

        Args:
            session: Database session.
            room: The room object.
            acting_player_id: The UUID of the player who just acted.

        Returns:
            The FifotecaPlayer who should act next, or None if both done.
        """
        # Get other player
        if room.player1_id == acting_player_id:
            other_player_id = room.player2_id
        else:
            other_player_id = room.player1_id

        if not other_player_id:
            return None

        # Get player states for current round
        acting_state = session.exec(
            select(FifotecaPlayerState).where(
                FifotecaPlayerState.player_id == acting_player_id,
                FifotecaPlayerState.room_id == room.id,
                FifotecaPlayerState.round_number == room.round_number,
            )
        ).first()

        other_state = session.exec(
            select(FifotecaPlayerState).where(
                FifotecaPlayerState.player_id == other_player_id,
                FifotecaPlayerState.room_id == room.id,
                FifotecaPlayerState.round_number == room.round_number,
            )
        ).first()

        if not acting_state or not other_state:
            return None

        # Determine based on room status and interleaving rules
        if room.status == RoomStatus.SPINNING_LEAGUES:
            # If other player has locked league, acting player keeps turn
            if other_state.league_locked:
                # Return acting player as they continue spinning
                return session.get(FifotecaPlayer, acting_player_id)
            else:
                # Alternate to other player
                return session.get(FifotecaPlayer, other_player_id)

        elif room.status == RoomStatus.SPINNING_TEAMS:
            # If other player has locked team, acting player keeps turn
            if other_state.team_locked:
                # Return acting player as they continue spinning
                return session.get(FifotecaPlayer, acting_player_id)
            else:
                # Alternate to other player
                return session.get(FifotecaPlayer, other_player_id)

        elif room.status == RoomStatus.RATING_REVIEW:
            # During rating review, both players can act (ready_to_play, special spins).
            # If other player hasn't readied yet, pass turn to them.
            if other_state.phase != PlayerSpinPhase.READY_TO_PLAY:
                return session.get(FifotecaPlayer, other_player_id)
            # If both have readied (or only acting player left), no turn needed
            return None

        return None

    @staticmethod
    def check_phase_transition(session: Session, room: FifotecaRoom) -> bool:
        """Check if room status should transition and update if needed.

        Args:
            session: Database session.
            room: The room object to check.

        Returns:
            True if phase transition occurred, False otherwise.
        """
        # Get all player states for current round
        statement = select(FifotecaPlayerState).where(
            FifotecaPlayerState.room_id == room.id,
            FifotecaPlayerState.round_number == room.round_number,
        )
        player_states = session.exec(statement).all()

        if len(player_states) < 2:
            return False

        # Check league phase transition
        if room.status == RoomStatus.SPINNING_LEAGUES:
            all_locked = all(state.league_locked for state in player_states)
            if all_locked:
                room.status = RoomStatus.SPINNING_TEAMS
                session.add(room)
                session.commit()
                session.refresh(room)
                return True

        # Check team phase transition
        elif room.status == RoomStatus.SPINNING_TEAMS:
            all_locked = all(state.team_locked for state in player_states)
            if all_locked:
                room.status = RoomStatus.RATING_REVIEW
                session.add(room)
                session.commit()
                session.refresh(room)
                return True

        return False

    @staticmethod
    def execute_superspin(
        session: Session, player_state: FifotecaPlayerState, opponent_rating: int | None
    ) -> dict:
        """Execute superspin: find team within ±5 rating of opponent.

        Args:
            session: Database session.
            player_state: The player state executing superspin.
            opponent_rating: The opponent's team overall rating.

        Returns:
            Dictionary with:
                - team: FifaTeam (selected team)
                - was_fallback: bool (always False for superspin)

        Raises:
            SpecialSpinError: If no qualifying teams or opponent rating unavailable.
        """
        if opponent_rating is None:
            raise SpecialSpinError(
                "Cannot execute superspin: opponent rating unavailable"
            )

        # Find teams where overall_rating is within ±5 of opponent_rating,
        # restricted to the room's edition.
        edition_id = SpinService._room_edition_id(session, player_state)
        statement = select(FifaTeam).where(
            FifaTeam.edition_id == edition_id,
            (FifaTeam.overall_rating >= opponent_rating - 5)
            & (FifaTeam.overall_rating <= opponent_rating + 5),
        )
        candidates = list(session.exec(statement).all())

        if not candidates:
            raise SpecialSpinError(
                f"No teams found within ±5 rating of opponent ({opponent_rating})"
            )

        # Exclude teams already used in this round (by either player) so
        # superspins never land on a repeated team within the same match.
        _, used = SpinService._get_round_used_ids(session, player_state)
        available = [t for t in candidates if str(t.id) not in used]
        if available:
            candidates = available
        # Fallback: all in-range teams were already used — allow reuse rather
        # than failing the superspin.

        # Randomly select one candidate
        selected_team = random.choice(candidates)

        # Track this team and its league as used in this round
        player_state.used_team_ids = list(
            set(player_state.used_team_ids or []) | {str(selected_team.id)}
        )
        player_state.used_league_ids = list(
            set(player_state.used_league_ids or []) | {str(selected_team.league_id)}
        )

        # Update player state
        player_state.current_team_id = selected_team.id
        player_state.team_locked = True
        player_state.phase = PlayerSpinPhase.TEAM_LOCKED
        player_state.superspin_used = True

        # Update current_league_id if different league
        if player_state.current_league_id != selected_team.league_id:
            player_state.current_league_id = selected_team.league_id

        session.add(player_state)
        session.commit()
        session.refresh(player_state)

        return {
            "team": selected_team,
            "was_fallback": False,  # Superspin doesn't have fallback logic
        }

    @staticmethod
    def execute_parity_spin(
        session: Session, player_state: FifotecaPlayerState, opponent_rating: int | None
    ) -> dict:
        """Execute parity spin: find team within ±29 rating (same league first).

        Args:
            session: Database session.
            player_state: The player state executing parity spin.
            opponent_rating: The opponent's team overall rating.

        Returns:
            Dictionary with:
                - team: FifaTeam (selected team)
                - was_fallback: bool (True if used fallback across all leagues)

        Raises:
            SpecialSpinError: If no qualifying teams or opponent rating unavailable.
        """
        if opponent_rating is None:
            raise SpecialSpinError(
                "Cannot execute parity spin: opponent rating unavailable"
            )

        was_fallback = False
        selected_team = None

        edition_id = SpinService._room_edition_id(session, player_state)

        # First, try same league (already edition-scoped via the league FK;
        # edition predicate kept for defense-in-depth)
        if player_state.current_league_id:
            statement = select(FifaTeam).where(
                FifaTeam.edition_id == edition_id,
                (FifaTeam.league_id == player_state.current_league_id)
                & (FifaTeam.overall_rating >= opponent_rating - 29)
                & (FifaTeam.overall_rating <= opponent_rating + 29),
            )
            same_league_candidates = list(session.exec(statement).all())

            # Exclude teams already used in this round (by either player)
            _, used = SpinService._get_round_used_ids(session, player_state)
            if used:
                filtered = [t for t in same_league_candidates if str(t.id) not in used]
                if filtered:
                    same_league_candidates = filtered

            if same_league_candidates:
                selected_team = random.choice(same_league_candidates)
                was_fallback = False

        # Fallback to all leagues (of the room's edition) if no same-league
        # candidate exists
        if selected_team is None:
            statement = select(FifaTeam).where(
                FifaTeam.edition_id == edition_id,
                (FifaTeam.overall_rating >= opponent_rating - 29)
                & (FifaTeam.overall_rating <= opponent_rating + 29),
            )
            all_candidates = list(session.exec(statement).all())

            if not all_candidates:
                raise SpecialSpinError(
                    f"No teams found within ±29 rating of opponent ({opponent_rating})"
                )

            # Exclude teams already used in this round (by either player)
            _, used = SpinService._get_round_used_ids(session, player_state)
            if used:
                filtered = [t for t in all_candidates if str(t.id) not in used]
                if filtered:
                    all_candidates = filtered
                # Fallback: all in-range teams were already used — allow reuse

            selected_team = random.choice(all_candidates)
            was_fallback = True

        # Track this team and its league as used in this round
        player_state.used_team_ids = list(
            set(player_state.used_team_ids or []) | {str(selected_team.id)}
        )
        player_state.used_league_ids = list(
            set(player_state.used_league_ids or []) | {str(selected_team.league_id)}
        )

        # Update player state
        player_state.current_team_id = selected_team.id
        player_state.team_locked = True
        player_state.phase = PlayerSpinPhase.TEAM_LOCKED
        player_state.parity_spin_used = True

        # Update current_league_id if different league (fallback scenario)
        if player_state.current_league_id != selected_team.league_id:
            player_state.current_league_id = selected_team.league_id

        session.add(player_state)
        session.commit()
        session.refresh(player_state)

        return {
            "team": selected_team,
            "was_fallback": was_fallback,
        }
