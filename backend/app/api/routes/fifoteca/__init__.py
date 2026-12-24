"""Fifoteca API routes for leagues and teams."""

from fastapi import APIRouter

from app.api.routes.fifoteca import (
    editions,
    global_ws,
    leagues,
    manual_matches,
    matches,
    players,
    rooms,
    teams,
    ws,
)

router = APIRouter(prefix="/fifoteca", tags=["fifoteca"])
router.include_router(editions.router)
router.include_router(leagues.router)
router.include_router(manual_matches.router)
router.include_router(matches.router)
router.include_router(players.router)
router.include_router(rooms.router)
router.include_router(teams.router)
router.include_router(global_ws.router)
router.include_router(ws.router)
