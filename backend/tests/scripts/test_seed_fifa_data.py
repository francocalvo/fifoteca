import csv
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlmodel import Session, delete, select

from app.models import (
    FifaEdition,
    FifaLeague,
    FifaTeam,
    FifotecaPlayer,
    FifotecaRoom,
    User,
)
from app.scripts import seed_fifa_data
from app.scripts.spin_pool import parse_pool

FC26_CSV = Path(__file__).resolve().parents[2] / "data" / "fifa_teams.csv"

#: FC 26's league set with the Pro League split fixed (F2): 13 entries, 12
#: spin-eligible. ids 101..113 follow the order below.
FC27_LEAGUES = [
    ("La Liga", "Spain"),
    ("Premier League", "England"),
    ("Bundesliga", "Germany"),
    ("Serie A", "Italy"),
    ("Ligue 1", "France"),
    ("Eredivisie", "Netherlands"),
    ("Primeira Liga", "Portugal"),
    ("Major League Soccer", "USA"),
    ("Liga Profesional de Fútbol", "Argentina"),
    ("International", "National Team"),
    ("Various", "Other Teams"),
    ("Pro League", "Belgium"),
    ("Pro League", "Saudi Arabia"),
]
SAUDI_PRO_LEAGUE_ID = 113
BELGIAN_PRO_LEAGUE_ID = 112
FC27_TEAMS_PER_LEAGUE = 8


@pytest.fixture
def fc26_edition(db: Session) -> FifaEdition:
    """The migration-seeded FC 26 edition."""
    edition = db.exec(select(FifaEdition).where(FifaEdition.code == "fc26")).first()
    assert edition is not None, "fc26 edition missing — run the migrations"
    return edition


@pytest.fixture
def clean_fifa_db(db: Session) -> Generator[Session]:
    """Clean up Fifoteca data before and after each test."""
    # Clean up before test
    db.exec(delete(FifaTeam))
    db.exec(delete(FifaLeague))
    db.commit()

    yield db

    # Clean up after test
    db.exec(delete(FifaTeam))
    db.exec(delete(FifaLeague))
    db.commit()


@pytest.fixture
def sample_csv_content() -> str:
    """Sample CSV content with multiple leagues and teams."""
    return """Country,Team,League,Attack,Midfield,Defence
Spain,Real Madrid,La Liga,90,88,85
Spain,Barcelona,La Liga,89,87,84
England,Manchester City,Premier League,91,89,86
England,Liverpool,Premier League,88,86,83
Germany,Bayern Munich,Bundesliga,87,85,82
Germany,Borussia Dortmund,Bundesliga,86,84,81
"""


@pytest.fixture
def sample_csv_file(tmp_path: Path, sample_csv_content: str) -> Path:
    """Create a temporary CSV file with sample data."""
    csv_file = tmp_path / "sample_teams.csv"
    csv_file.write_text(sample_csv_content)
    return csv_file


@pytest.fixture
def duplicate_league_csv() -> str:
    """CSV with repeated league names to test deduplication."""
    return """Country,Team,League,Attack,Midfield,Defence
CountryX,Team A,League X,80,80,80
CountryX,Team B,League X,75,75,75
CountryX,Team C,League X,70,70,70
CountryY,Team D,League Y,85,85,85
CountryY,Team E,League Y,82,82,82
"""


def test_parse_csv_valid_structure(sample_csv_file: Path) -> None:
    """Test that CSV parsing works with valid structure."""
    rows = seed_fifa_data.parse_csv(sample_csv_file)

    assert len(rows) == 6
    assert rows[0]["team_name"] == "Real Madrid"
    assert rows[0]["league_name"] == "La Liga"
    assert rows[0]["attack_rating"] == 90
    assert rows[0]["midfield_rating"] == 88
    assert rows[0]["defense_rating"] == 85


def test_parse_csv_missing_file(tmp_path: Path) -> None:
    """Test that FileNotFoundError is raised for missing file."""
    non_existent = tmp_path / "non_existent.csv"

    with pytest.raises(FileNotFoundError):
        seed_fifa_data.parse_csv(non_existent)


def test_parse_csv_missing_columns(tmp_path: Path) -> None:
    """Test that ValueError is raised for missing required columns."""
    csv_file = tmp_path / "bad_columns.csv"
    csv_file.write_text("Team,League,Attack,Midfield\nTeam A,League X,80,80")

    with pytest.raises(ValueError, match="CSV missing required columns"):
        seed_fifa_data.parse_csv(csv_file)


def test_parse_csv_invalid_ratings(tmp_path: Path) -> None:
    """Test that ValueError is raised for invalid rating values."""
    csv_file = tmp_path / "bad_ratings.csv"
    csv_file.write_text(
        "Country,Team,League,Attack,Midfield,Defence\nX,Team A,League X,invalid,80,80"
    )

    with pytest.raises(ValueError, match="Row 2"):
        seed_fifa_data.parse_csv(csv_file)


def test_parse_csv_negative_ratings(tmp_path: Path) -> None:
    """Test that ValueError is raised for negative ratings."""
    csv_file = tmp_path / "negative_ratings.csv"
    csv_file.write_text(
        "Country,Team,League,Attack,Midfield,Defence\nX,Team A,League X,-10,80,80"
    )

    with pytest.raises(ValueError, match="Row 2"):
        seed_fifa_data.parse_csv(csv_file)


def test_parse_csv_ratings_over_100(tmp_path: Path) -> None:
    """Test that ValueError is raised for ratings over 100."""
    csv_file = tmp_path / "high_ratings.csv"
    csv_file.write_text(
        "Country,Team,League,Attack,Midfield,Defence\nX,Team A,League X,101,80,80"
    )

    with pytest.raises(ValueError, match="Row 2"):
        seed_fifa_data.parse_csv(csv_file)


def test_seed_fifa_data_creates_leagues(
    fc26_edition: FifaEdition, clean_fifa_db: Session, sample_csv_file: Path
) -> None:
    """Test that leagues are created correctly from CSV."""
    rows = seed_fifa_data.parse_csv(sample_csv_file)
    stats = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    assert stats["leagues_created"] == 3
    assert stats["leagues_skipped"] == 0

    # Verify leagues in database
    leagues = clean_fifa_db.exec(select(FifaLeague)).all()
    assert len(leagues) == 3

    league_names = {league.name for league in leagues}
    assert league_names == {"La Liga", "Premier League", "Bundesliga"}

    # Verify country is set from CSV Country column
    league_countries = {league.name: league.country for league in leagues}
    assert league_countries["La Liga"] == "Spain"
    assert league_countries["Premier League"] == "England"
    assert league_countries["Bundesliga"] == "Germany"


def test_seed_fifa_data_league_deduplication(
    fc26_edition: FifaEdition,
    clean_fifa_db: Session,
    tmp_path: Path,
    duplicate_league_csv: str,
) -> None:
    """Test that duplicate league names are handled correctly."""
    csv_file = tmp_path / "duplicate_leagues.csv"
    csv_file.write_text(duplicate_league_csv)

    rows = seed_fifa_data.parse_csv(csv_file)
    stats = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    # Should only create 2 unique leagues
    assert stats["leagues_created"] == 2
    assert stats["leagues_skipped"] == 0

    leagues = clean_fifa_db.exec(select(FifaLeague)).all()
    assert len(leagues) == 2


def test_seed_fifa_data_creates_teams(
    fc26_edition: FifaEdition, clean_fifa_db: Session, sample_csv_file: Path
) -> None:
    """Test that teams are created correctly from CSV."""
    rows = seed_fifa_data.parse_csv(sample_csv_file)
    stats = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    assert stats["teams_created"] == 6
    assert stats["teams_skipped"] == 0

    # Verify teams in database
    teams = clean_fifa_db.exec(select(FifaTeam)).all()
    assert len(teams) == 6

    # Check specific team
    real_madrid = clean_fifa_db.exec(
        select(FifaTeam).where(FifaTeam.name == "Real Madrid")
    ).first()
    assert real_madrid is not None
    assert real_madrid.attack_rating == 90
    assert real_madrid.midfield_rating == 88
    assert real_madrid.defense_rating == 85


def test_seed_fifa_data_team_league_linkage(
    fc26_edition: FifaEdition, clean_fifa_db: Session, sample_csv_file: Path
) -> None:
    """Test that teams are linked to correct leagues."""
    rows = seed_fifa_data.parse_csv(sample_csv_file)
    seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    # Get La Liga
    la_liga = clean_fifa_db.exec(
        select(FifaLeague).where(FifaLeague.name == "La Liga")
    ).first()
    assert la_liga is not None

    # Get teams in La Liga
    la_liga_teams = clean_fifa_db.exec(
        select(FifaTeam).where(FifaTeam.league_id == la_liga.id)
    ).all()

    assert len(la_liga_teams) == 2
    team_names = {t.name for t in la_liga_teams}
    assert team_names == {"Real Madrid", "Barcelona"}

    # Verify league relationship
    for team in la_liga_teams:
        assert team.league_id == la_liga.id


def test_seed_fifa_data_overall_rating_calculation(
    fc26_edition: FifaEdition, clean_fifa_db: Session, sample_csv_file: Path
) -> None:
    """Test that overall_rating is computed correctly (att + mid + def)."""
    rows = seed_fifa_data.parse_csv(sample_csv_file)
    seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    # Check Real Madrid: 90 + 88 + 85 = 263
    real_madrid = clean_fifa_db.exec(
        select(FifaTeam).where(FifaTeam.name == "Real Madrid")
    ).first()
    assert real_madrid is not None
    assert real_madrid.overall_rating == 263

    # Check Barcelona: 89 + 87 + 84 = 260
    barcelona = clean_fifa_db.exec(
        select(FifaTeam).where(FifaTeam.name == "Barcelona")
    ).first()
    assert barcelona is not None
    assert barcelona.overall_rating == 260

    # Check Manchester City: 91 + 89 + 86 = 266
    man_city = clean_fifa_db.exec(
        select(FifaTeam).where(FifaTeam.name == "Manchester City")
    ).first()
    assert man_city is not None
    assert man_city.overall_rating == 266


def test_seed_fifa_data_idempotency(
    fc26_edition: FifaEdition, clean_fifa_db: Session, sample_csv_file: Path
) -> None:
    """Test that running import twice is safe (no duplicates)."""
    rows = seed_fifa_data.parse_csv(sample_csv_file)

    # First import
    stats1 = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)
    assert stats1["leagues_created"] == 3
    assert stats1["leagues_skipped"] == 0
    assert stats1["teams_created"] == 6
    assert stats1["teams_skipped"] == 0

    # Count after first import
    leagues_after_first = len(clean_fifa_db.exec(select(FifaLeague)).all())
    teams_after_first = len(clean_fifa_db.exec(select(FifaTeam)).all())
    assert leagues_after_first == 3
    assert teams_after_first == 6

    # Second import (should skip everything)
    stats2 = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)
    assert stats2["leagues_created"] == 0
    assert stats2["leagues_skipped"] == 3
    assert stats2["teams_created"] == 0
    assert stats2["teams_skipped"] == 6

    # Count after second import (should be the same)
    leagues_after_second = len(clean_fifa_db.exec(select(FifaLeague)).all())
    teams_after_second = len(clean_fifa_db.exec(select(FifaTeam)).all())
    assert leagues_after_second == leagues_after_first
    assert teams_after_second == teams_after_first


def test_parse_csv_lowercase_short_headers(tmp_path: Path) -> None:
    """Test that CSV with lowercase short headers (team,league,att,mid,def) is accepted."""
    csv_file = tmp_path / "short_headers.csv"
    csv_file.write_text(
        "team,league,att,mid,def\n"
        "Real Madrid,La Liga,90,88,85\n"
        "Barcelona,La Liga,89,87,84\n"
    )

    rows = seed_fifa_data.parse_csv(csv_file)

    assert len(rows) == 2
    assert rows[0]["team_name"] == "Real Madrid"
    assert rows[0]["league_name"] == "La Liga"
    assert rows[0]["attack_rating"] == 90
    assert rows[0]["midfield_rating"] == 88
    assert rows[0]["defense_rating"] == 85
    # Country falls back to league name when no country column
    assert rows[0]["country"] == "La Liga"


def test_parse_csv_lowercase_short_headers_missing_column(tmp_path: Path) -> None:
    """Test that lowercase CSV with missing required column raises ValueError."""
    csv_file = tmp_path / "short_missing.csv"
    csv_file.write_text("team,league,att,mid\nTeam A,League X,80,80\n")

    with pytest.raises(ValueError, match="CSV missing required columns"):
        seed_fifa_data.parse_csv(csv_file)


def test_parse_csv_lowercase_short_headers_overall_rating(
    fc26_edition: FifaEdition, clean_fifa_db: Session, tmp_path: Path
) -> None:
    """Test overall_rating computed correctly from lowercase short-header CSV."""
    csv_file = tmp_path / "short_rating.csv"
    csv_file.write_text("team,league,att,mid,def\nTest Team,Test League,80,75,70\n")

    rows = seed_fifa_data.parse_csv(csv_file)
    stats = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    assert stats["teams_created"] == 1
    team = clean_fifa_db.exec(
        select(FifaTeam).where(FifaTeam.name == "Test Team")
    ).first()
    assert team is not None
    assert team.overall_rating == 225  # 80 + 75 + 70


def test_seed_fifa_data_team_deduplication_same_name_different_league(
    fc26_edition: FifaEdition, clean_fifa_db: Session, tmp_path: Path
) -> None:
    """Test that teams with same name in different leagues are both created."""
    csv_content = """Country,Team,League,Attack,Midfield,Defence
Spain,Athletic Club,La Liga,80,78,76
England,Athletic Club,Premier League,82,80,78
"""
    csv_file = tmp_path / "same_name_teams.csv"
    csv_file.write_text(csv_content)

    rows = seed_fifa_data.parse_csv(csv_file)
    stats = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    # Both teams should be created (different leagues)
    assert stats["teams_created"] == 2
    assert stats["teams_skipped"] == 0

    teams = clean_fifa_db.exec(
        select(FifaTeam).where(FifaTeam.name == "Athletic Club")
    ).all()
    assert len(teams) == 2

    # Verify they're in different leagues
    league_ids = {t.league_id for t in teams}
    assert len(league_ids) == 2


# =========================================================================== #
# FC 27 ingest (PLAN Part F) — pool, upsert, D8 guard, provenance, CLI
# =========================================================================== #
def fc27_pool_dict() -> dict[str, Any]:
    return {
        "edition": "fc27",
        "leagues": [
            {
                "sofifa_league_id": 100 + index,
                "name": name,
                "country": country,
                # Saudi Pro League is ingested for manual matches only (F2/D2).
                "spin_eligible": country != "Saudi Arabia",
            }
            for index, (name, country) in enumerate(FC27_LEAGUES, start=1)
        ],
    }


def fc27_pool() -> Any:
    return parse_pool(fc27_pool_dict())


def fc27_rows(
    *,
    attack: int = 80,
    midfield: int = 75,
    defense: int = 70,
    teams_per_league: int = FC27_TEAMS_PER_LEAGUE,
    real_madrid: tuple[int, int, int] = (88, 86, 83),
    version_id: int | None = 270034,
    scraped_at: str | None = "2026-11-01T18:20:00Z",
) -> list[dict[str, Any]]:
    """Rows shaped exactly like the scraper CSV (E5) for the 13 pool leagues."""
    rows: list[dict[str, Any]] = []
    for index, (name, country) in enumerate(FC27_LEAGUES, start=1):
        league_id = 100 + index
        for team_index in range(1, teams_per_league + 1):
            is_real_madrid = name == "La Liga" and team_index == 1
            team_name = "Real Madrid" if is_real_madrid else f"{name} Team {team_index}"
            a, m, d = real_madrid if is_real_madrid else (attack, midfield, defense)
            rows.append(
                {
                    "team_name": team_name,
                    "league_name": name,
                    "country": country,
                    "attack_rating": a,
                    "midfield_rating": m,
                    "defense_rating": d,
                    "ea_overall": 80,
                    "players": 25,
                    "sofifa_team_id": league_id * 1000 + team_index,
                    "sofifa_league_id": league_id,
                    "version_id": version_id,
                    "scraped_at": scraped_at,
                }
            )
    return rows


def write_fc27_csv(path: Path, rows: list[dict[str, Any]]) -> Path:
    """Write rows in the scraper's CSV schema (E5)."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "Country",
                "Team",
                "League",
                "Attack",
                "Midfield",
                "Defence",
                "EA_Overall",
                "Players",
                "SofifaTeamId",
                "SofifaLeagueId",
                "Edition",
                "VersionId",
                "ScrapedAt",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row["country"],
                    row["team_name"],
                    row["league_name"],
                    row["attack_rating"],
                    row["midfield_rating"],
                    row["defense_rating"],
                    row["ea_overall"],
                    row["players"],
                    row["sofifa_team_id"],
                    row["sofifa_league_id"],
                    "fc27",
                    row["version_id"] or "",
                    row["scraped_at"] or "",
                ]
            )
    return path


@pytest.fixture
def fc27_edition(db: Session) -> FifaEdition:
    """The migration-seeded FC 27 edition (not current: FC 26 is)."""
    edition = db.exec(select(FifaEdition).where(FifaEdition.code == "fc27")).first()
    assert edition is not None, "fc27 edition missing — run the migrations"
    return edition


@pytest.fixture
def seeded_fc26(fc26_edition: FifaEdition, clean_fifa_db: Session) -> Session:
    """Seed the real FC 26 CSV (273 teams) — the baseline FC 27 must not touch."""
    rows = seed_fifa_data.parse_csv(FC26_CSV)
    seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)
    return clean_fifa_db


def fc27_teams(session: Session, edition: FifaEdition) -> list[FifaTeam]:
    return list(
        session.exec(select(FifaTeam).where(FifaTeam.edition_id == edition.id)).all()
    )


def test_seed_fc27_pool_ingest_creates_13_leagues_and_12_spin_eligible(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26

    stats = seed_fifa_data.seed_fifa_data(
        db, fc27_rows(), edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )

    assert stats["leagues_created"] == 13
    assert stats["teams_created"] == 13 * FC27_TEAMS_PER_LEAGUE
    assert stats["teams_updated"] == 0

    leagues = db.exec(
        select(FifaLeague).where(FifaLeague.edition_id == fc27_edition.id)
    ).all()
    assert len(leagues) == 13
    assert len([league for league in leagues if league.is_spin_eligible]) == 12

    spin_by_key = {
        (league.name, league.country): league.is_spin_eligible for league in leagues
    }
    assert spin_by_key[("Pro League", "Belgium")] is True
    assert spin_by_key[("Pro League", "Saudi Arabia")] is False

    # Overall is always the derived sum, never EA's 40-90 scale (F1).
    teams = fc27_teams(db, fc27_edition)
    assert len(teams) == 13 * FC27_TEAMS_PER_LEAGUE
    for team in teams:
        assert team.overall_rating == (
            team.attack_rating + team.midfield_rating + team.defense_rating
        )
        league = db.get(FifaLeague, team.league_id)
        assert league is not None
        assert team.edition_id == league.edition_id == fc27_edition.id
        assert team.ea_overall == 80

    # FC 26 must not move by a single row.
    fc26_teams = db.exec(
        select(FifaTeam).where(FifaTeam.edition_id != fc27_edition.id)
    ).all()
    assert len(fc26_teams) == 273


def test_seed_fc27_is_idempotent(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26
    rows = fc27_rows()
    seed_fifa_data.seed_fifa_data(
        db, rows, edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )
    count_before = len(fc27_teams(db, fc27_edition))

    stats = seed_fifa_data.seed_fifa_data(
        db, rows, edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )

    assert stats["leagues_created"] == 0
    assert stats["leagues_updated"] == 0
    assert stats["teams_created"] == 0
    assert stats["teams_updated"] == 0
    assert stats["teams_skipped"] == 13 * FC27_TEAMS_PER_LEAGUE
    assert len(fc27_teams(db, fc27_edition)) == count_before


def test_seed_fc27_update_upserts_ratings_of_only_that_edition(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26
    seed_fifa_data.seed_fifa_data(
        db, fc27_rows(), edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )
    fc26_real_madrid = db.exec(
        select(FifaTeam).where(
            FifaTeam.name == "Real Madrid", FifaTeam.edition_id != fc27_edition.id
        )
    ).first()
    assert fc26_real_madrid is not None
    fc26_ratings = (
        fc26_real_madrid.attack_rating,
        fc26_real_madrid.midfield_rating,
        fc26_real_madrid.defense_rating,
    )

    stats = seed_fifa_data.seed_fifa_data(
        db,
        fc27_rows(defense=71),
        edition=fc27_edition,
        pool=fc27_pool(),
        update=True,
        source="sofifa",
    )

    assert stats["teams_created"] == 0
    # Every team except the unchanged Real Madrid spot-check row.
    assert stats["teams_updated"] == 13 * FC27_TEAMS_PER_LEAGUE - 1
    assert stats["teams_skipped"] == 1

    updated = db.exec(
        select(FifaTeam).where(
            FifaTeam.name == "Premier League Team 1",
            FifaTeam.edition_id == fc27_edition.id,
        )
    ).first()
    assert updated is not None
    assert updated.defense_rating == 71
    assert updated.overall_rating == 80 + 75 + 71

    db.refresh(fc26_real_madrid)
    assert (
        fc26_real_madrid.attack_rating,
        fc26_real_madrid.midfield_rating,
        fc26_real_madrid.defense_rating,
    ) == fc26_ratings


def test_seed_fc27_update_is_refused_when_the_edition_is_in_use(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    """D8: ratings are frozen once a room or match references the edition."""
    db = seeded_fc26
    seed_fifa_data.seed_fifa_data(
        db, fc27_rows(), edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )

    user = User(email="d8-freeze@example.com", hashed_password="x")
    db.add(user)
    db.flush()
    player = FifotecaPlayer(user_id=user.id, display_name="D8 Player")
    db.add(player)
    db.flush()
    room = FifotecaRoom(
        edition_id=fc27_edition.id,
        code="D8FREE",
        player1_id=player.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(room)
    db.commit()

    with pytest.raises(seed_fifa_data.IngestError, match="ratings are frozen"):
        seed_fifa_data.seed_fifa_data(
            db,
            fc27_rows(defense=71),
            edition=fc27_edition,
            pool=fc27_pool(),
            update=True,
            source="sofifa",
        )

    unchanged = db.exec(
        select(FifaTeam).where(
            FifaTeam.name == "Premier League Team 1",
            FifaTeam.edition_id == fc27_edition.id,
        )
    ).first()
    assert unchanged is not None
    assert unchanged.defense_rating == 70


def test_seed_fc27_rejects_a_league_outside_the_pool(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26
    rows = fc27_rows()
    for row in rows:
        if row["league_name"] == "Serie A":
            row["league_name"] = "Serie B"
            row["sofifa_league_id"] = 777

    with pytest.raises(seed_fifa_data.IngestError, match="not in the pool file"):
        seed_fifa_data.seed_fifa_data(
            db, rows, edition=fc27_edition, pool=fc27_pool(), source="sofifa"
        )

    assert fc27_teams(db, fc27_edition) == []


def test_seed_fc27_rejects_ea_overall_used_as_overall_rating(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    """F1: a 40-90 scale rating set must abort the ingest."""
    db = seeded_fc26
    rows = fc27_rows(attack=45, midfield=45, defense=45)

    with pytest.raises(seed_fifa_data.IngestError, match="looks like EA's"):
        seed_fifa_data.seed_fifa_data(
            db, rows, edition=fc27_edition, pool=fc27_pool(), source="sofifa"
        )

    assert fc27_teams(db, fc27_edition) == []


def test_seed_fc27_rejects_a_truncated_league(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26
    rows = [
        row for row in fc27_rows(teams_per_league=3) if row["league_name"] != "Serie A"
    ]

    with pytest.raises(seed_fifa_data.IngestError, match="only 3 teams"):
        seed_fifa_data.seed_fifa_data(
            db, rows, edition=fc27_edition, pool=fc27_pool(), source="sofifa"
        )

    assert fc27_teams(db, fc27_edition) == []


def test_seed_fc27_reports_teams_absent_from_the_csv_without_deleting_them(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26
    seed_fifa_data.seed_fifa_data(
        db, fc27_rows(), edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )
    serie_a = db.exec(
        select(FifaLeague).where(
            FifaLeague.name == "Serie A", FifaLeague.edition_id == fc27_edition.id
        )
    ).one()
    db.add(
        FifaTeam(
            name="Ghost FC",
            league_id=serie_a.id,
            edition_id=fc27_edition.id,
            attack_rating=70,
            midfield_rating=70,
            defense_rating=70,
            overall_rating=210,
            sofifa_team_id=999999,
        )
    )
    db.commit()

    stats = seed_fifa_data.seed_fifa_data(
        db, fc27_rows(), edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )

    assert stats["teams_removed"] == 1
    assert (
        db.exec(
            select(FifaTeam).where(
                FifaTeam.name == "Ghost FC", FifaTeam.edition_id == fc27_edition.id
            )
        ).first()
        is not None
    )


def test_seed_fc27_records_provenance_on_the_edition(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26

    seed_fifa_data.seed_fifa_data(
        db,
        fc27_rows(version_id=270099, scraped_at="2026-11-02T09:30:00Z"),
        edition=fc27_edition,
        pool=fc27_pool(),
        source="sofifa",
    )

    db.refresh(fc27_edition)
    assert fc27_edition.source == "sofifa"
    assert fc27_edition.source_version_id == 270099
    assert fc27_edition.source_scraped_at is not None
    assert fc27_edition.source_scraped_at.year == 2026
    assert fc27_edition.is_current is False  # ingest never flips the current edition


def test_seed_fc27_dry_run_writes_nothing(
    seeded_fc26: Session, fc27_edition: FifaEdition
) -> None:
    db = seeded_fc26

    stats = seed_fifa_data.seed_fifa_data(
        db,
        fc27_rows(),
        edition=fc27_edition,
        pool=fc27_pool(),
        source="sofifa",
        commit=False,
    )

    assert stats["teams_created"] == 13 * FC27_TEAMS_PER_LEAGUE
    assert fc27_teams(db, fc27_edition) == []


def test_seed_fc26_path_keeps_the_merged_pro_league(
    clean_fifa_db: Session, fc26_edition: FifaEdition
) -> None:
    """FC 26 history must keep resolving against the merged league (F2)."""
    rows = seed_fifa_data.parse_csv(FC26_CSV)

    stats = seed_fifa_data.seed_fifa_data(clean_fifa_db, rows, edition=fc26_edition)

    assert stats["leagues_created"] == 12
    assert stats["teams_created"] == 273
    pro_leagues = clean_fifa_db.exec(
        select(FifaLeague).where(
            FifaLeague.name == "Pro League", FifaLeague.edition_id == fc26_edition.id
        )
    ).all()
    assert len(pro_leagues) == 1


def test_resolve_or_create_edition_creates_a_non_current_edition(db: Session) -> None:
    edition = seed_fifa_data.resolve_or_create_edition(db, "fc28", source="sofifa")
    db.commit()

    assert edition.code == "fc28"
    assert edition.season_year == 2028
    assert edition.name == "EA Sports FC 28"
    assert edition.is_current is False

    with pytest.raises(seed_fifa_data.IngestError, match="unknown edition"):
        seed_fifa_data.resolve_or_create_edition(db, "not-a-code")


def test_cli_ingests_a_fc27_csv_through_the_pool(
    seeded_fc26: Session,
    fc27_edition: FifaEdition,
    tmp_path: Path,
) -> None:
    db = seeded_fc26
    pool_path = tmp_path / "spin_pool_fc27.yaml"
    pool_path.write_text(yaml.safe_dump(fc27_pool_dict()), encoding="utf-8")
    csv_path = write_fc27_csv(tmp_path / "sofifa_fc27_teams.csv", fc27_rows())

    exit_code = seed_fifa_data.main(
        [
            "--edition",
            "fc27",
            "--source",
            "sofifa",
            "--pool",
            str(pool_path),
            str(csv_path),
        ]
    )

    assert exit_code == 0
    assert len(fc27_teams(db, fc27_edition)) == 13 * FC27_TEAMS_PER_LEAGUE
    # The startup-seeded FC 26 rows are untouched.
    assert (
        len(
            db.exec(
                select(FifaTeam).where(FifaTeam.edition_id != fc27_edition.id)
            ).all()
        )
        == 273
    )


def test_cli_dry_run_reports_but_writes_nothing(
    seeded_fc26: Session,
    fc27_edition: FifaEdition,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = seeded_fc26
    pool_path = tmp_path / "spin_pool_fc27.yaml"
    pool_path.write_text(yaml.safe_dump(fc27_pool_dict()), encoding="utf-8")
    csv_path = write_fc27_csv(tmp_path / "sofifa_fc27_teams.csv", fc27_rows())

    with caplog.at_level("INFO"):
        exit_code = seed_fifa_data.main(
            [
                "--edition",
                "fc27",
                "--source",
                "sofifa",
                "--pool",
                str(pool_path),
                "--dry-run",
                str(csv_path),
            ]
        )

    assert exit_code == 0
    assert "104 teams created" in caplog.text
    assert fc27_teams(db, fc27_edition) == []


def test_cli_requires_a_pool_for_the_sofifa_source(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    csv_path = write_fc27_csv(tmp_path / "sofifa_fc27_teams.csv", fc27_rows())

    with caplog.at_level("ERROR"):
        exit_code = seed_fifa_data.main(
            ["--edition", "fc27", "--source", "sofifa", str(csv_path)]
        )

    assert exit_code == 1
    assert "requires --pool" in caplog.text


def test_cli_update_is_refused_when_the_edition_is_in_use(
    seeded_fc26: Session,
    fc27_edition: FifaEdition,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = seeded_fc26
    pool_path = tmp_path / "spin_pool_fc27.yaml"
    pool_path.write_text(yaml.safe_dump(fc27_pool_dict()), encoding="utf-8")
    csv_path = write_fc27_csv(tmp_path / "sofifa_fc27_teams.csv", fc27_rows())
    seed_fifa_data.seed_fifa_data(
        db, fc27_rows(), edition=fc27_edition, pool=fc27_pool(), source="sofifa"
    )

    user = User(email="d8-cli@example.com", hashed_password="x")
    db.add(user)
    db.flush()
    player = FifotecaPlayer(user_id=user.id, display_name="D8 CLI Player")
    db.add(player)
    db.flush()
    db.add(
        FifotecaRoom(
            edition_id=fc27_edition.id,
            code="D8CLIU",
            player1_id=player.id,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    db.commit()

    with caplog.at_level("ERROR"):
        exit_code = seed_fifa_data.main(
            [
                "--edition",
                "fc27",
                "--source",
                "sofifa",
                "--pool",
                str(pool_path),
                "--update",
                str(csv_path),
            ]
        )

    assert exit_code == 1
    assert "ratings are frozen (D8)" in caplog.text


def test_format_summary_lists_all_counters() -> None:
    summary = seed_fifa_data.format_summary(
        {
            "leagues_created": 13,
            "leagues_updated": 0,
            "leagues_skipped": 0,
            "teams_created": 104,
            "teams_updated": 0,
            "teams_skipped": 0,
            "teams_removed": 2,
        }
    )

    assert "13 leagues created" in summary
    assert "104 teams created" in summary
    assert "2 present-in-DB-but-absent-from-CSV (reported, not deleted)" in summary


def test_validate_rows_flags_duplicate_league_team() -> None:
    rows = fc27_rows()
    rows.append(dict(rows[0]))

    with pytest.raises(
        seed_fifa_data.IngestError, match="duplicate \\(league, team\\)"
    ):
        seed_fifa_data.validate_rows(rows, pool=fc27_pool(), min_teams_per_league=8)
