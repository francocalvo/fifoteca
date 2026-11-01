import csv
import logging
import sys
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.core.db import engine
from app.models import FifaEdition, FifaLeague, FifaTeam

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


HEADER_ALIASES: dict[str, str] = {
    # Lowercase short form (task spec format: team,league,att,mid,def)
    "team": "team",
    "league": "league",
    "att": "attack",
    "mid": "midfield",
    "def": "defense",
    # Title-case long form (bundled CSV format: Team,League,Attack,Midfield,Defence)
    "Team": "team",
    "League": "league",
    "Attack": "attack",
    "Midfield": "midfield",
    "Defence": "defense",
    # Optional columns
    "country": "country",
    "Country": "country",
    # Optional sofifa / ingest columns (PLAN E5)
    "EA_Overall": "ea_overall",
    "ea_overall": "ea_overall",
    "Players": "players",
    "SofifaTeamId": "sofifa_team_id",
    "sofifa_team_id": "sofifa_team_id",
    "SofifaLeagueId": "sofifa_league_id",
    "sofifa_league_id": "sofifa_league_id",
    "Edition": "edition",
    "edition": "edition",
    "VersionId": "version_id",
    "version_id": "version_id",
    "ScrapedAt": "scraped_at",
    "scraped_at": "scraped_at",
}

REQUIRED_CANONICAL = {"team", "league", "attack", "midfield", "defense"}

OPTIONAL_INT_COLUMNS = ("ea_overall", "players", "sofifa_team_id", "sofifa_league_id")


def _normalize_headers(fieldnames: list[str]) -> dict[str, str]:
    """Map raw CSV column names to canonical internal names.

    Returns a dict mapping raw column name -> canonical name for all
    recognized columns.

    Raises ValueError if required canonical columns are missing.
    """
    mapping: dict[str, str] = {}
    for raw in fieldnames:
        canonical = HEADER_ALIASES.get(raw)
        if canonical is not None:
            mapping[raw] = canonical

    found_canonical = set(mapping.values())
    missing = REQUIRED_CANONICAL - found_canonical
    if missing:
        raise ValueError(f"CSV missing required columns: {missing}")

    return mapping


def _optional_int(value: str | None) -> int | None:
    """Parse an optional integer CSV cell, tolerating blanks."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        return int(stripped)
    except ValueError as exc:
        raise ValueError(f"Expected an integer, got {stripped!r}") from exc


def parse_csv(csv_path: Path) -> list[dict[str, Any]]:
    """
    Parse CSV file and validate structure.

    Accepts two header formats:
    - Short lowercase: team,league,att,mid,def
    - Title-case long: Team,League,Attack,Midfield,Defence

    Optional ``Country``/``country`` and sofifa columns (``EA_Overall``,
    ``SofifaTeamId``, ``SofifaLeagueId``, ...) are used when present.

    Args:
        csv_path: Path to CSV file

    Returns:
        List of row dictionaries

    Raises:
        ValueError: If CSV structure is invalid
        FileNotFoundError: If CSV file doesn't exist
    """
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    with csv_path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)

        if not reader.fieldnames:
            raise ValueError("CSV file is empty")

        header_map = _normalize_headers(list(reader.fieldnames))

        # Build reverse lookup: canonical -> raw column name
        canonical_to_raw: dict[str, str] = {}
        for raw, canonical in header_map.items():
            canonical_to_raw.setdefault(canonical, raw)

        team_col = canonical_to_raw["team"]
        league_col = canonical_to_raw["league"]
        attack_col = canonical_to_raw["attack"]
        midfield_col = canonical_to_raw["midfield"]
        defense_col = canonical_to_raw["defense"]
        country_col = canonical_to_raw.get("country")

        rows: list[dict[str, Any]] = []
        for row_num, row in enumerate(reader, start=2):
            try:
                att = int(row[attack_col])
                mid = int(row[midfield_col])
                defense = int(row[defense_col])

                if att < 0 or mid < 0 or defense < 0:
                    raise ValueError("Ratings must be non-negative")

                if att > 100 or mid > 100 or defense > 100:
                    raise ValueError("Ratings must be <= 100")

                league_name = row[league_col].strip()
                country = (
                    row[country_col].strip()
                    if country_col and row.get(country_col)
                    else league_name
                )

                parsed: dict[str, Any] = {
                    "team_name": row[team_col].strip(),
                    "league_name": league_name,
                    "country": country,
                    "attack_rating": att,
                    "midfield_rating": mid,
                    "defense_rating": defense,
                }

                for column in OPTIONAL_INT_COLUMNS:
                    raw_col = canonical_to_raw.get(column)
                    parsed[column] = (
                        _optional_int(row.get(raw_col)) if raw_col else None
                    )

                parsed["version_id"] = (
                    _optional_int(row.get(canonical_to_raw["version_id"]))
                    if "version_id" in canonical_to_raw
                    else None
                )
                parsed["scraped_at"] = (
                    row.get(canonical_to_raw["scraped_at"])
                    if "scraped_at" in canonical_to_raw
                    else None
                )

                rows.append(parsed)
            except ValueError as e:
                raise ValueError(f"Row {row_num}: {e}")

    return rows


def seed_fifa_data(
    session: Session,
    rows: list[dict[str, Any]],
    *,
    edition: FifaEdition,
    pool: object | None = None,
) -> dict[str, int]:
    """
    Seed FifaLeague and FifaTeam data from parsed CSV rows, scoped to an edition.

    Every lookup is scoped to ``edition`` (PLAN C6/F6): the same league name can
    legitimately exist in two editions, and the startup seed must never touch
    another edition's reference data.

    League identity depends on ``pool``:

    - ``pool is None`` (the FC 26 / ``init_db`` path): leagues are keyed by
      **name only**, exactly like the pre-edition seed. The first row for a name
      wins its country, so the two real ``Pro League`` entries (Belgium and
      Saudi Arabia) collapse into a single league. That is what production has
      today — 12 leagues / 273 teams — and FC 26 history must keep resolving
      against it (PLAN F2).
    - ``pool`` given (the FC 27+ ingest path): identity is ``sofifa_league_id``
      when present, otherwise ``(name, country)``. This keeps the Belgian and
      Saudi ``Pro League`` distinct (PLAN F2/D7).

    Args:
        session: SQLAlchemy session
        rows: List of parsed row dictionaries
        edition: The edition all inserted rows belong to
        pool: The ingest pool; ``None`` selects the name-only FC 26 behaviour

    Returns:
        Dictionary with counters:
            leagues_created, leagues_skipped, teams_created, teams_skipped
    """
    pool_mode = pool is not None

    # Preload leagues for this edition only.
    existing_leagues = session.exec(
        select(FifaLeague).where(FifaLeague.edition_id == edition.id)
    ).all()
    league_by_name: dict[str, FifaLeague] = {
        league.name: league for league in existing_leagues
    }
    league_by_sofifa: dict[int, FifaLeague] = {
        league.sofifa_league_id: league
        for league in existing_leagues
        if league.sofifa_league_id is not None
    }
    league_by_name_country: dict[tuple[str, str], FifaLeague] = {
        (league.name, league.country): league for league in existing_leagues
    }

    leagues_created = 0
    leagues_skipped = 0

    def league_key(row: dict[str, Any]) -> object:
        """Identity used to dedupe rows into a single league."""
        if not pool_mode:
            return row["league_name"]
        sofifa_league_id = row.get("sofifa_league_id")
        if sofifa_league_id is not None:
            return ("sofifa", sofifa_league_id)
        return ("name_country", row["league_name"], row["country"])

    def resolve_league(row: dict[str, Any]) -> FifaLeague | None:
        if not pool_mode:
            return league_by_name.get(row["league_name"])
        sofifa_league_id = row.get("sofifa_league_id")
        if sofifa_league_id is not None:
            found = league_by_sofifa.get(sofifa_league_id)
            if found is not None:
                return found
        return league_by_name_country.get((row["league_name"], row["country"]))

    def register_league(league: FifaLeague) -> None:
        """Make a league (new or loaded) resolvable for the rest of the run."""
        league_by_name[league.name] = league
        league_by_name_country[(league.name, league.country)] = league
        if league.sofifa_league_id is not None:
            league_by_sofifa[league.sofifa_league_id] = league

    # Create missing leagues. One row per distinct league identity; the first
    # row for that identity supplies the country ("first row wins").
    league_rows: dict[object, dict[str, Any]] = {}
    for row in rows:
        league_rows.setdefault(league_key(row), row)

    for row in league_rows.values():
        if resolve_league(row) is not None:
            leagues_skipped += 1
            continue

        league = FifaLeague(
            name=row["league_name"],
            country=row["country"],
            edition_id=edition.id,
            sofifa_league_id=row.get("sofifa_league_id"),
        )
        session.add(league)
        register_league(league)
        leagues_created += 1

    # Flush so newly created leagues have ids for team keys.
    session.flush()

    # Preload teams for this edition only.
    existing_teams = session.exec(
        select(FifaTeam).where(FifaTeam.edition_id == edition.id)
    ).all()
    team_by_sofifa: dict[int, FifaTeam] = {
        team.sofifa_team_id: team
        for team in existing_teams
        if team.sofifa_team_id is not None
    }
    team_by_league_name: dict[tuple[Any, str], FifaTeam] = {
        (team.league_id, team.name): team for team in existing_teams
    }

    teams_created = 0
    teams_skipped = 0

    for row in rows:
        team_name = row["team_name"]
        team_league = resolve_league(row)
        if team_league is None:
            raise ValueError(
                f"League not found in edition {edition.code}: {row['league_name']}"
            )

        sofifa_team_id = row.get("sofifa_team_id")
        existing_team = (
            team_by_sofifa.get(sofifa_team_id) if sofifa_team_id is not None else None
        )
        if existing_team is None:
            existing_team = team_by_league_name.get((team_league.id, team_name))

        if existing_team is not None:
            teams_skipped += 1
            continue

        overall_rating = (
            row["attack_rating"] + row["midfield_rating"] + row["defense_rating"]
        )

        team = FifaTeam(
            name=team_name,
            league_id=team_league.id,
            edition_id=edition.id,
            attack_rating=row["attack_rating"],
            midfield_rating=row["midfield_rating"],
            defense_rating=row["defense_rating"],
            overall_rating=overall_rating,
            sofifa_team_id=sofifa_team_id,
            ea_overall=row.get("ea_overall"),
        )
        session.add(team)
        teams_created += 1
        if team.sofifa_team_id is not None:
            team_by_sofifa[team.sofifa_team_id] = team
        team_by_league_name[(team_league.id, team_name)] = team

    session.commit()

    return {
        "leagues_created": leagues_created,
        "leagues_skipped": leagues_skipped,
        "teams_created": teams_created,
        "teams_skipped": teams_skipped,
    }


def main() -> None:
    """CLI entry point for seeding FIFA data from CSV."""
    if len(sys.argv) != 2:
        logger.error("Usage: python -m app.scripts.seed_fifa_data <path/to/csv>")
        sys.exit(1)

    csv_path = Path(sys.argv[1])

    logger.info(f"Parsing CSV file: {csv_path}")
    rows = parse_csv(csv_path)
    logger.info(f"Parsed {len(rows)} rows")

    logger.info("Seeding database...")
    with Session(engine) as session:
        edition = session.exec(
            select(FifaEdition).where(FifaEdition.code == "fc26")
        ).first()
        if edition is None:
            logger.error("Edition fc26 not found — run the migrations first")
            sys.exit(1)
        stats = seed_fifa_data(session, rows, edition=edition)

    logger.info("Seeding complete!")
    logger.info(
        f"Leagues: {stats['leagues_created']} created, {stats['leagues_skipped']} skipped"
    )
    logger.info(
        f"Teams: {stats['teams_created']} created, {stats['teams_skipped']} skipped"
    )


if __name__ == "__main__":
    main()
