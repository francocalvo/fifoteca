"""Tests for the curated spin-pool loader (PLAN Part D / D2 / D7)."""

from pathlib import Path

import pytest
import yaml

from app.scripts.spin_pool import (
    EXPECTED_POOL_LEAGUES,
    EXPECTED_SPIN_ELIGIBLE,
    PoolError,
    load_pool,
    parse_pool,
)

# The FC 26 league set with the Pro League split fixed (F2): 13 entries,
# 12 spin-eligible.
FC27_LEAGUES = [
    ("Bundesliga", "Germany", True),
    ("Eredivisie", "Netherlands", True),
    ("International", "National Team", True),
    ("La Liga", "Spain", True),
    ("Liga Profesional de Fútbol", "Argentina", True),
    ("Ligue 1", "France", True),
    ("Major League Soccer", "USA", True),
    ("Premier League", "England", True),
    ("Primeira Liga", "Portugal", True),
    ("Pro League", "Belgium", True),
    ("Pro League", "Saudi Arabia", False),
    ("Serie A", "Italy", True),
    ("Various", "Other Teams", True),
]


def pool_dict(leagues: list[dict] | None = None) -> dict:
    if leagues is None:
        leagues = [
            {
                "sofifa_league_id": 53 + index,
                "name": name,
                "country": country,
                "spin_eligible": spin_eligible,
            }
            for index, (name, country, spin_eligible) in enumerate(FC27_LEAGUES)
        ]
    return {"edition": "fc27", "leagues": leagues}


def test_parse_pool_accepts_the_curated_13() -> None:
    pool = parse_pool(pool_dict())

    assert pool.edition == "fc27"
    assert len(pool.leagues) == EXPECTED_POOL_LEAGUES
    assert sum(1 for league in pool.leagues if league.spin_eligible) == (
        EXPECTED_SPIN_ELIGIBLE
    )
    assert len(pool.fetchable()) == 13


def test_parse_pool_keeps_both_pro_leagues_apart() -> None:
    """F2: Belgium (spin) and Saudi Arabia (no spin) coexist, keyed by id."""
    pool = parse_pool(pool_dict())

    belgium = pool.lookup(sofifa_league_id=None, name="Pro League", country="Belgium")
    saudi = pool.lookup(
        sofifa_league_id=None, name="Pro League", country="Saudi Arabia"
    )

    assert belgium is not None and belgium.spin_eligible is True
    assert saudi is not None and saudi.spin_eligible is False
    assert belgium.key != saudi.key
    assert len({league.sofifa_league_id for league in pool.leagues}) == 13


def test_lookup_prefers_the_sofifa_league_id() -> None:
    pool = parse_pool(pool_dict())

    found = pool.lookup(sofifa_league_id=63, name="Pro League", country="Belgium")

    assert found is not None
    assert found.country == "Saudi Arabia"  # id 63 is the 11th entry
    assert pool.lookup(sofifa_league_id=999, name="Nope", country="Nowhere") is None


def test_parse_pool_requires_manual_entries_without_id_to_be_marked_manual() -> None:
    leagues = pool_dict()["leagues"]
    leagues[2] = {
        "sofifa_league_id": None,
        "name": "International",
        "country": "National Team",
        "spin_eligible": True,
    }

    with pytest.raises(PoolError, match="requires an integer"):
        parse_pool(pool_dict(leagues))


def test_parse_pool_allows_manual_entries_without_id() -> None:
    leagues = pool_dict()["leagues"]
    leagues[2] = {
        "sofifa_league_id": None,
        "source": "manual",
        "name": "International",
        "country": "National Team",
        "spin_eligible": True,
    }

    pool = parse_pool(pool_dict(leagues))

    assert len(pool.fetchable()) == 12
    assert (
        pool.lookup(
            sofifa_league_id=None, name="International", country="National Team"
        )
        is not None
    )


def test_parse_pool_rejects_wrong_league_count() -> None:
    leagues = pool_dict()["leagues"][:-1]

    with pytest.raises(PoolError, match="expected exactly 13"):
        parse_pool(pool_dict(leagues))


def test_parse_pool_rejects_wrong_spin_eligible_count() -> None:
    leagues = pool_dict()["leagues"]
    leagues[10]["spin_eligible"] = True  # Saudi Pro League must stay ineligible

    with pytest.raises(PoolError, match="expected exactly 12 spin-eligible"):
        parse_pool(pool_dict(leagues))


def test_parse_pool_rejects_duplicate_sofifa_ids() -> None:
    leagues = pool_dict()["leagues"]
    leagues[1]["sofifa_league_id"] = leagues[0]["sofifa_league_id"]

    with pytest.raises(PoolError, match="duplicate sofifa_league_id"):
        parse_pool(pool_dict(leagues))


def test_parse_pool_rejects_duplicate_name_country() -> None:
    leagues = pool_dict()["leagues"]
    leagues[1]["name"] = leagues[0]["name"]
    leagues[1]["country"] = leagues[0]["country"]

    with pytest.raises(PoolError, match="duplicate \\(name, country\\)"):
        parse_pool(pool_dict(leagues))


def test_parse_pool_rejects_unknown_keys() -> None:
    leagues = pool_dict()["leagues"]
    leagues[0]["spin_eligable"] = True  # typo

    with pytest.raises(PoolError, match="unknown keys"):
        parse_pool(pool_dict(leagues))


def test_parse_pool_rejects_non_boolean_spin_eligible() -> None:
    leagues = pool_dict()["leagues"]
    leagues[0]["spin_eligible"] = "yes"

    with pytest.raises(PoolError, match="spin_eligible must be true/false"):
        parse_pool(pool_dict(leagues))


def test_load_pool_reads_and_validates_yaml(tmp_path: Path) -> None:
    pool_path = tmp_path / "spin_pool_fc27.yaml"
    pool_path.write_text(yaml.safe_dump(pool_dict()), encoding="utf-8")

    pool = load_pool(pool_path)

    assert pool.edition == "fc27"
    assert pool.source_path == pool_path
    assert len(pool.leagues) == 13


def test_load_pool_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PoolError, match="pool file not found"):
        load_pool(tmp_path / "nope.yaml")


def test_load_pool_invalid_yaml(tmp_path: Path) -> None:
    pool_path = tmp_path / "broken.yaml"
    pool_path.write_text("edition: fc27\nleagues: [unclosed\n", encoding="utf-8")

    with pytest.raises(PoolError, match="invalid YAML"):
        load_pool(pool_path)
