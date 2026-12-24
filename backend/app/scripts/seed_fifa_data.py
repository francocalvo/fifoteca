"""Seed FIFA reference data (leagues + teams) from CSV, scoped to an edition.

Two callers:

- ``app.core.db.init_db`` — the startup path, always **FC 26** and always from
  the bundled ``data/fifa_teams.csv`` (no pool, every league spin-eligible).
  It never touches another edition (PLAN F6).
- the manual ingest CLI for a new edition:

      python -m app.scripts.seed_fifa_data --edition fc27 --source sofifa \\
          --pool data/spin_pool_fc27.yaml --update data/sofifa_fc27_teams.csv

  which enforces the pool (D7), the rating-scale guard (F1) and the D8 freeze.

Rating scale (design.md §5): ``overall_rating`` is the **sum**
``attack + midfield + defense`` (range ~171-275). sofifa's own overall (40-90)
is stored separately in ``FifaTeam.ea_overall`` and is never used as
``overall_rating``. :func:`validate_rows` refuses any file that breaks this.
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlmodel import Session, col, func, select

from app.core.db import engine
from app.models import (
    FifaEdition,
    FifaLeague,
    FifaTeam,
    FifotecaMatch,
    FifotecaRoom,
)
from app.scripts.spin_pool import SpinPool, load_pool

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

#: Validation bands (PLAN E6 / F1).
RATING_MIN = 1
RATING_MAX = 99
OVERALL_SUM_MIN = 150
OVERALL_SUM_MAX = 300
EA_OVERALL_MIN = 40
EA_OVERALL_MAX = 99
#: A league with fewer teams than this is a truncated/misparsed page (E6).
MIN_TEAMS_PER_LEAGUE = 8
#: Column-swap spot check against the previous edition (E6).
SPOT_CHECK_TEAM = "Real Madrid"
SPOT_CHECK_TOLERANCE = 10


class IngestError(ValueError):
    """The CSV failed the ingest gate; nothing was written."""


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


# --------------------------------------------------------------------------- #
# Validation gate (E6, re-run server-side — never trust the CSV)
# --------------------------------------------------------------------------- #
def validate_rows(
    rows: list[dict[str, Any]],
    *,
    pool: SpinPool | None = None,
    min_teams_per_league: int | None = None,
    reference: dict[str, tuple[int, int, int]] | None = None,
    spot_check_team: str = SPOT_CHECK_TEAM,
    tolerance: int = SPOT_CHECK_TOLERANCE,
) -> None:
    """Fail the whole ingest if any E6 check trips.

    Raises:
        IngestError: listing every problem found (nothing is written).
    """
    problems: list[str] = []

    if not rows:
        raise IngestError("no rows to ingest")

    # 1. Rating bands, per row.
    per_league: dict[tuple[str, str], int] = {}
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        label = f"{row['league_name']} ({row['country']})/{row['team_name']}"

        for field in ("attack_rating", "midfield_rating", "defense_rating"):
            value = row[field]
            if not isinstance(value, int) or not RATING_MIN <= value <= RATING_MAX:
                problems.append(
                    f"{label}: {field}={value!r} outside {RATING_MIN}..{RATING_MAX}"
                )

        overall = row["attack_rating"] + row["midfield_rating"] + row["defense_rating"]
        if not OVERALL_SUM_MIN <= overall <= OVERALL_SUM_MAX:
            problems.append(
                f"{label}: attack+midfield+defense={overall} outside"
                f" {OVERALL_SUM_MIN}..{OVERALL_SUM_MAX} — this looks like EA's"
                " 40-90 overall instead of the derived sum (design.md §5)"
            )

        ea_overall = row.get("ea_overall")
        if (
            ea_overall is not None
            and not EA_OVERALL_MIN <= ea_overall <= EA_OVERALL_MAX
        ):
            problems.append(
                f"{label}: EA_Overall={ea_overall} outside"
                f" {EA_OVERALL_MIN}..{EA_OVERALL_MAX}"
            )

        key = (row["league_name"], row["country"], row["team_name"])
        if key in seen:
            problems.append(f"{label}: duplicate (league, team) row in the CSV")
        seen.add(key)

        league_key = (row["league_name"], row["country"])
        per_league[league_key] = per_league.get(league_key, 0) + 1

    # 2. League sizes (catches a truncated page).
    if min_teams_per_league is not None:
        for (league_name, country), count in sorted(per_league.items()):
            if count < min_teams_per_league:
                problems.append(
                    f"{league_name} ({country}): only {count} teams (expected at"
                    f" least {min_teams_per_league}; truncated page?)"
                )

    # 3. Pool gate (D7): nothing outside the curated pool gets in.
    if pool is not None:
        for row in rows:
            entry = pool.lookup(
                sofifa_league_id=row.get("sofifa_league_id"),
                name=row["league_name"],
                country=row["country"],
            )
            if entry is None:
                problems.append(
                    f"{row['league_name']} ({row['country']}): league is not in the"
                    " pool file — refusing to ingest (D7)"
                )

    # 4. Column-swap spot check against the previous edition.
    if reference:
        expected = reference.get(spot_check_team)
        if expected is not None:
            matches = [row for row in rows if row["team_name"] == spot_check_team]
            for row in matches:
                actual = (
                    row["attack_rating"],
                    row["midfield_rating"],
                    row["defense_rating"],
                )
                deltas = [abs(a - e) for a, e in zip(actual, expected, strict=True)]
                if max(deltas) > tolerance:
                    problems.append(
                        f"{row['league_name']}/{spot_check_team}:"
                        f" attack/midfield/defense {actual} differs from the previous"
                        f" edition {expected} by more than ±{tolerance}"
                        " (swapped columns?)"
                    )

    if problems:
        raise IngestError(
            "ingest validation failed with "
            f"{len(problems)} problem(s):\n  - " + "\n  - ".join(problems)
        )


def previous_edition_reference(
    session: Session, edition: FifaEdition, team_name: str = SPOT_CHECK_TEAM
) -> dict[str, tuple[int, int, int]]:
    """The same team's ratings in another edition (the current one if possible).

    Used for the E6 column-swap spot check. Returns ``{}`` when there is no
    other edition with that team (e.g. bootstrapping the very first edition).
    """
    statement = (
        select(FifaTeam)
        .where(FifaTeam.name == team_name, FifaTeam.edition_id != edition.id)
        .limit(1)
    )
    current = session.exec(
        select(FifaEdition).where(col(FifaEdition.is_current).is_(True))
    ).first()
    if current is not None and current.id != edition.id:
        preferred = session.exec(
            select(FifaTeam)
            .where(FifaTeam.name == team_name, FifaTeam.edition_id == current.id)
            .limit(1)
        ).first()
        if preferred is not None:
            return {
                team_name: (
                    preferred.attack_rating,
                    preferred.midfield_rating,
                    preferred.defense_rating,
                )
            }

    found = session.exec(statement).first()
    if found is None:
        return {}
    return {
        team_name: (
            found.attack_rating,
            found.midfield_rating,
            found.defense_rating,
        )
    }


def edition_usage(session: Session, edition: FifaEdition) -> tuple[int, int]:
    """(rooms, matches) referencing an edition — the D8 freeze check."""
    rooms = session.exec(
        select(func.count())
        .select_from(FifotecaRoom)
        .where(FifotecaRoom.edition_id == edition.id)
    ).one()
    matches = session.exec(
        select(func.count())
        .select_from(FifotecaMatch)
        .where(FifotecaMatch.edition_id == edition.id)
    ).one()
    return int(rooms), int(matches)


# --------------------------------------------------------------------------- #
# Seeding
# --------------------------------------------------------------------------- #
def seed_fifa_data(
    session: Session,
    rows: list[dict[str, Any]],
    *,
    edition: FifaEdition,
    pool: SpinPool | None = None,
    update: bool = False,
    source: str | None = None,
    commit: bool = True,
) -> dict[str, int]:
    """Seed FifaLeague / FifaTeam from parsed rows, scoped to ``edition``.

    Every lookup is scoped to ``edition`` (PLAN C6/F6): the same league name can
    legitimately exist in two editions, and this must never touch another
    edition's reference data.

    League identity depends on ``pool``:

    - ``pool is None`` (the FC 26 / ``init_db`` path): leagues are keyed by
      **name only**, exactly like the pre-edition seed. The first row for a name
      wins its country, so the two real ``Pro League`` entries (Belgium and
      Saudi Arabia) collapse into a single league — that is what production has
      today (12 leagues / 273 teams) and FC 26 history must keep resolving
      against it (PLAN F2).
    - ``pool`` given (the FC 27+ ingest path): identity is the pool entry
      (``sofifa_league_id`` when present, otherwise name+country), every row's
      league must be in the pool (D7), and ``is_spin_eligible`` / ``tier`` come
      from the pool.

    Args:
        session: SQLAlchemy session
        rows: parsed CSV rows
        edition: the edition every written row belongs to
        pool: curated pool, or ``None`` for the name-only FC 26 behaviour
        update: upsert ratings for teams that already exist instead of skipping
        source: provenance written to the edition row (``manual`` / ``sofifa``)
        commit: ``False`` rolls the whole run back (``--dry-run``)

    Returns:
        Counters: leagues_created, leagues_updated, leagues_skipped,
        teams_created, teams_updated, teams_skipped, teams_removed.
    """
    pool_mode = pool is not None

    if update:
        rooms, matches = edition_usage(session, edition)
        if rooms or matches:
            raise IngestError(
                f"Edition {edition.code} is in use ({rooms} rooms, {matches} matches);"
                " ratings are frozen (D8)"
            )

    validate_rows(
        rows,
        pool=pool,
        min_teams_per_league=MIN_TEAMS_PER_LEAGUE if pool_mode else None,
        reference=previous_edition_reference(session, edition) if pool_mode else None,
    )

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
    leagues_updated = 0
    leagues_skipped = 0

    def pool_entry(row: dict[str, Any]) -> Any:
        """The pool entry for a row, or raise (D7: nothing outside the pool)."""
        assert pool is not None
        entry = pool.lookup(
            sofifa_league_id=row.get("sofifa_league_id"),
            name=row["league_name"],
            country=row["country"],
        )
        if entry is None:
            raise IngestError(
                f"{row['league_name']} ({row['country']}): league is not in the pool"
                " file — refusing to ingest (D7)"
            )
        return entry

    def league_key(row: dict[str, Any]) -> object:
        """Identity used to dedupe rows into a single league."""
        if not pool_mode:
            return row["league_name"]
        entry = pool_entry(row)
        if entry.sofifa_league_id is not None:
            return ("sofifa", entry.sofifa_league_id)
        return ("name_country", entry.name, entry.country)

    def resolve_league(row: dict[str, Any]) -> FifaLeague | None:
        if not pool_mode:
            return league_by_name.get(row["league_name"])
        entry = pool_entry(row)
        if entry.sofifa_league_id is not None:
            found = league_by_sofifa.get(entry.sofifa_league_id)
            if found is not None:
                return found
        return league_by_name_country.get((entry.name, entry.country))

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
        existing = resolve_league(row)
        if pool_mode:
            entry = pool_entry(row)
            name, country = entry.name, entry.country
            sofifa_league_id = entry.sofifa_league_id
            spin_eligible = entry.spin_eligible
            tier = entry.tier
        else:
            name, country = row["league_name"], row["country"]
            sofifa_league_id = row.get("sofifa_league_id")
            spin_eligible = True
            tier = 1

        if existing is not None:
            # Existing rows are skipped unless --update was asked for (Part F.5):
            # without it the run is additive-only, so it can never mutate an
            # edition that is already in use (D8).
            changed = False
            if update:
                for field, value in (
                    ("is_spin_eligible", spin_eligible),
                    ("tier", tier),
                    ("sofifa_league_id", sofifa_league_id),
                    ("country", country),
                ):
                    if getattr(existing, field) != value:
                        setattr(existing, field, value)
                        changed = True
            if changed:
                session.add(existing)
                register_league(existing)
                leagues_updated += 1
            else:
                leagues_skipped += 1
            continue

        league = FifaLeague(
            name=name,
            country=country,
            edition_id=edition.id,
            sofifa_league_id=sofifa_league_id,
            tier=tier,
            is_spin_eligible=spin_eligible,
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
    teams_updated = 0
    teams_skipped = 0
    csv_team_ids: set[Any] = set()

    def find_existing_team(
        row: dict[str, Any], team_league: FifaLeague
    ) -> FifaTeam | None:
        sofifa_team_id = row.get("sofifa_team_id")
        if sofifa_team_id is not None:
            found = team_by_sofifa.get(sofifa_team_id)
            if found is not None:
                return found
        return team_by_league_name.get((team_league.id, row["team_name"]))

    for row in rows:
        team_name = row["team_name"]
        team_league = resolve_league(row)
        if team_league is None:
            raise IngestError(
                f"League not found in edition {edition.code}: {row['league_name']}"
            )
        if team_league.edition_id != edition.id:  # pragma: no cover - defensive
            raise IngestError(
                f"League {team_league.name} belongs to edition"
                f" {team_league.edition_id}, not {edition.id}"
            )

        overall_rating = (
            row["attack_rating"] + row["midfield_rating"] + row["defense_rating"]
        )
        existing_team = find_existing_team(row, team_league)
        if existing_team is not None:
            csv_team_ids.add(existing_team.id)
            if not update:
                teams_skipped += 1
                continue

            changed = False
            for field, value in (
                ("attack_rating", row["attack_rating"]),
                ("midfield_rating", row["midfield_rating"]),
                ("defense_rating", row["defense_rating"]),
                ("overall_rating", overall_rating),
                ("ea_overall", row.get("ea_overall")),
                ("sofifa_team_id", row.get("sofifa_team_id")),
            ):
                if getattr(existing_team, field) != value:
                    setattr(existing_team, field, value)
                    changed = True
            if changed:
                session.add(existing_team)
                teams_updated += 1
            else:
                teams_skipped += 1
            if existing_team.sofifa_team_id is not None:
                team_by_sofifa[existing_team.sofifa_team_id] = existing_team
            continue

        team = FifaTeam(
            name=team_name,
            league_id=team_league.id,
            edition_id=edition.id,
            attack_rating=row["attack_rating"],
            midfield_rating=row["midfield_rating"],
            defense_rating=row["defense_rating"],
            overall_rating=overall_rating,
            sofifa_team_id=row.get("sofifa_team_id"),
            ea_overall=row.get("ea_overall"),
        )
        session.add(team)
        teams_created += 1
        if team.sofifa_team_id is not None:
            team_by_sofifa[team.sofifa_team_id] = team
        team_by_league_name[(team_league.id, team_name)] = team

    session.flush()

    # Present in the DB for this edition but absent from the CSV: reported,
    # never deleted (a team can drop out of a league without the data being bad).
    removed = 0
    for team in existing_teams:
        if team.id not in csv_team_ids:
            # Teams created in this run are not in `existing_teams`, so anything
            # left over here really is missing from the CSV.
            removed += 1

    _record_provenance(edition, rows, source=source)

    if commit:
        session.commit()
    else:
        session.rollback()
        logger.info("--dry-run: rolled back, nothing was written")

    return {
        "leagues_created": leagues_created,
        "leagues_updated": leagues_updated,
        "leagues_skipped": leagues_skipped,
        "teams_created": teams_created,
        "teams_updated": teams_updated,
        "teams_skipped": teams_skipped,
        "teams_removed": removed,
    }


def _record_provenance(
    edition: FifaEdition,
    rows: list[dict[str, Any]],
    *,
    source: str | None,
) -> None:
    """Record where the edition's ratings came from (PLAN F10)."""
    if source:
        edition.source = source

    version_ids = {
        row["version_id"] for row in rows if row.get("version_id") is not None
    }
    if len(version_ids) > 1:
        raise IngestError(
            f"CSV rows disagree on VersionId: {sorted(version_ids)} — refusing to"
            " guess which roster version this is"
        )
    if version_ids:
        edition.source_version_id = version_ids.pop()

    timestamps = [
        parsed
        for parsed in (_parse_timestamp(row.get("scraped_at")) for row in rows)
        if parsed is not None
    ]
    if timestamps:
        edition.source_scraped_at = max(timestamps)


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def resolve_or_create_edition(
    session: Session, code: str, *, source: str = "manual"
) -> FifaEdition:
    """Find the edition by code, creating it as non-current if absent (Part F.1)."""
    edition = session.exec(select(FifaEdition).where(FifaEdition.code == code)).first()
    if edition is not None:
        return edition

    digits = code[2:] if code.startswith("fc") else ""
    if not digits.isdigit():
        raise IngestError(
            f"unknown edition {code!r}: create it with a migration (an edition row"
            " needs a name and a season year)"
        )

    max_sort = session.exec(select(func.max(FifaEdition.sort_order))).one() or 0
    edition = FifaEdition(
        code=code,
        name=f"EA Sports FC {digits}",
        season_year=2000 + int(digits),
        is_current=False,  # never create the current edition implicitly
        sort_order=int(max_sort) + 1,
        source=source,
    )
    session.add(edition)
    session.flush()
    logger.info(f"Created edition {code} (not current)")
    return edition


def format_summary(stats: dict[str, int]) -> str:
    """The one-line ingest summary (PLAN F.9)."""
    return (
        f"{stats['leagues_created']} leagues created,"
        f" {stats['leagues_updated']} leagues updated,"
        f" {stats['teams_created']} teams created,"
        f" {stats['teams_updated']} teams updated,"
        f" {stats['teams_skipped']} skipped,"
        f" {stats['teams_removed']} present-in-DB-but-absent-from-CSV"
        " (reported, not deleted)"
    )


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seed_fifa_data",
        description=(
            "Ingest FIFA league/team ratings from CSV into an edition."
            " overall_rating is always attack+midfield+defense."
        ),
    )
    parser.add_argument(
        "--edition",
        default="fc26",
        help="edition code to write into (default: fc26)",
    )
    parser.add_argument(
        "--source",
        choices=("manual", "sofifa"),
        default=None,
        help="provenance recorded on the edition row",
    )
    parser.add_argument(
        "--pool",
        default=None,
        help="curated pool YAML; required with --source sofifa (D7)",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="upsert ratings of teams that already exist (refused if the edition"
        " is in use, D8)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run the whole ingest and roll it back, printing the summary",
    )
    parser.add_argument(
        "csv",
        nargs="+",
        type=Path,
        help="one or more CSV files to ingest",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        pool: SpinPool | None = None
        if args.pool:
            pool = load_pool(Path(args.pool))
        elif args.source == "sofifa":
            raise IngestError("--source sofifa requires --pool (D7)")

        rows: list[dict[str, Any]] = []
        for csv_path in args.csv:
            logger.info(f"Parsing CSV file: {csv_path}")
            parsed = parse_csv(Path(csv_path))
            logger.info(f"  {len(parsed)} rows")
            rows.extend(parsed)

        with Session(engine) as session:
            edition = resolve_or_create_edition(
                session, args.edition, source=args.source or "manual"
            )

            stats = seed_fifa_data(
                session,
                rows,
                edition=edition,
                pool=pool,
                update=args.update,
                source=args.source,
                commit=not args.dry_run,
            )

        logger.info(format_summary(stats))
        return 0
    except (ValueError, OSError) as exc:  # PoolError/IngestError are ValueErrors
        logger.error(f"Ingest aborted: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
