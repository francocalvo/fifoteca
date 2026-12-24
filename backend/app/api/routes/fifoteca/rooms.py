"""Room management endpoints for Fifoteca."""

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, status
from sqlmodel import and_, col, or_, select

from app.api.deps import CurrentUser, SessionDep
from app.crud import get_player_by_user_id
from app.models import (
    FifaEdition,
    FifotecaPlayerState,
    FifotecaRoom,
    FifotecaRoomPublic,
    FifotecaRoomWithStatesPublic,
    RoomStatus,
)
from app.services.edition_service import resolve_edition
from app.services.game_service import GameService

router = APIRouter(prefix="/rooms", tags=["rooms"])


def check_room_expiry(room: FifotecaRoom, session: SessionDep) -> None:
    """Check if room is expired and handle accordingly.

    If room is expired:
    - Mark room status as COMPLETED if not already
    - Raise HTTPException with 410 Gone

    Args:
        room: The room to check.
        session: Database session.

    Raises:
        HTTPException: 410 Gone if room has expired.
    """
    now = datetime.now(UTC)
    if room.expires_at < now:
        # Mark as completed if not already
        if room.status != RoomStatus.COMPLETED:
            room.status = RoomStatus.COMPLETED
            session.add(room)
            session.commit()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Room has expired",
        )


# Charset for room codes (removed ambiguous characters: I, O, 0, 1)
ROOM_CODE_CHARSET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ROOM_CODE_LENGTH = 6


def generate_room_code() -> str:
    """Generate a random 6-character room code."""
    return "".join(secrets.choice(ROOM_CODE_CHARSET) for _ in range(ROOM_CODE_LENGTH))


@router.post("", response_model=FifotecaRoomPublic)
def create_room(
    session: SessionDep,
    current_user: CurrentUser,
    ruleset: str = "homebrew",
    edition_code: str | None = None,
) -> FifotecaRoom:
    """
    Create a new game room.

    Generates a unique 6-character room code and initializes the room
    in WAITING status. Room expires after 60 minutes.

    The room is pinned to one FIFA edition: ``edition_code`` when given,
    otherwise the edition flagged ``is_current``, otherwise
    ``settings.DEFAULT_EDITION_CODE`` (design §6). Every spin inside the room
    is scoped to that edition.
    """
    # Ensure player profile exists
    player = get_player_by_user_id(session=session, user_id=current_user.id)
    if not player:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Player profile not found. Create a profile first.",
        )

    # Resolve the room's edition for NEW rooms (defaults to current/fallback)
    edition = resolve_edition(session, edition_code=edition_code)

    # Generate unique code
    while True:
        code = generate_room_code()
        # Check if code exists among active (non-expired) rooms
        now = datetime.now(UTC)
        statement = select(FifotecaRoom).where(
            and_(FifotecaRoom.code == code, col(FifotecaRoom.expires_at) > now)
        )
        existing_room = session.exec(statement).first()

        if not existing_room:
            break  # Found unique code

    # Create room
    room = FifotecaRoom(
        code=code,
        ruleset=ruleset,
        status=RoomStatus.WAITING,
        edition_id=edition.id,
        player1_id=player.id,
        expires_at=datetime.now(UTC) + timedelta(minutes=60),
    )
    session.add(room)
    session.commit()
    session.refresh(room)

    return room


@router.get("/my-active", response_model=list[FifotecaRoomPublic])
def list_my_active_rooms(
    session: SessionDep,
    current_user: CurrentUser,
) -> list[FifotecaRoom]:
    """List the current player's active (resumable) rooms.

    Returns non-expired rooms the player participates in that are not
    COMPLETED, so the frontend can offer a "resume game" entry point.
    """
    player = get_player_by_user_id(session=session, user_id=current_user.id)
    if not player:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Player profile not found. Create a profile first.",
        )

    now = datetime.now(UTC)
    statement = select(FifotecaRoom).where(
        and_(
            col(FifotecaRoom.expires_at) > now,
            FifotecaRoom.status != RoomStatus.COMPLETED,
            or_(
                FifotecaRoom.player1_id == player.id,
                FifotecaRoom.player2_id == player.id,
            ),
        )
    )
    statement = statement.order_by(col(FifotecaRoom.created_at).desc())
    return list(session.exec(statement).all())


@router.post("/join/{code}", response_model=FifotecaRoomPublic)
def join_room(
    code: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> FifotecaRoom:
    """
    Join an existing game room.

    Validates that the room exists, is in WAITING status, is not full,
    and the player is not trying to join their own room.
    On successful join, initializes player states for both players.
    """
    # Ensure player profile exists
    player = get_player_by_user_id(session=session, user_id=current_user.id)
    if not player:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Player profile not found. Create a profile first.",
        )

    # Get room
    statement = select(FifotecaRoom).where(FifotecaRoom.code == code)
    room = session.exec(statement).first()

    if not room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Room not found"
        )

    # Check if room has expired (returns 410 if expired)
    check_room_expiry(room, session)

    # Rejoin: if this player is already a participant, let them back in
    # regardless of the room status (e.g. they left mid-game and want to
    # resume, or their app restarted).
    if room.player1_id == player.id or room.player2_id == player.id:
        return room

    # Check for self-join (player1 trying to join their own room)
    if room.player1_id == player.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot join your own room",
        )

    # Check room status
    if room.status != RoomStatus.WAITING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Room is not accepting joins. Status: {room.status}",
        )

    # Check if room is full
    if room.player2_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room is already full",
        )

    # Join player to room (shared logic with invite accept)
    room = GameService.join_player_to_room(session, room, player)
    return room


@router.get("/{code}", response_model=FifotecaRoomWithStatesPublic)
def get_room(
    code: str,
    session: SessionDep,
) -> dict:
    """
    Get room state including player states.

    Used for reconnection and state synchronization.
    Returns 404 if room doesn't exist, 410 if room has expired.
    """
    # Get room
    statement = select(FifotecaRoom).where(FifotecaRoom.code == code)
    room = session.exec(statement).first()

    if not room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Room not found"
        )

    # Check if room has expired (returns 410 if expired)
    check_room_expiry(room, session)

    # Get player states if they exist
    statement = select(FifotecaPlayerState).where(
        and_(
            FifotecaPlayerState.room_id == room.id,
            FifotecaPlayerState.round_number == room.round_number,
        )
    )
    player_states = session.exec(statement).all()

    # Build response
    room_edition = session.get(FifaEdition, room.edition_id)
    room_dict = {
        "id": room.id,
        "edition_id": room.edition_id,
        "edition_code": room_edition.code if room_edition else None,
        "edition_name": room_edition.name if room_edition else None,
        "code": room.code,
        "ruleset": room.ruleset,
        "status": room.status,
        "player1_id": room.player1_id,
        "player2_id": room.player2_id,
        "current_turn_player_id": room.current_turn_player_id,
        "first_player_id": room.first_player_id,
        "round_number": room.round_number,
        "mutual_superspin_active": room.mutual_superspin_active,
        "expires_at": room.expires_at,
        "created_at": room.created_at,
        "player_states": player_states,
    }

    return room_dict
