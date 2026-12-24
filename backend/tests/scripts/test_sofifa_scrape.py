"""Offline tests for the sofifa scraper (PLAN Part E).

Everything here runs without network and without a browser: the parser is fed
saved/synthetic HTML with sofifa's documented markup, and the pipeline is
exercised through the `--from-cache` path (the fallback that stays available
when Cloudflare blocks the live fetch).
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from app.scripts import seed_fifa_data
from app.scripts import sofifa_scrape as scrape_mod
from app.scripts.sofifa_scrape import (
    CSV_COLUMNS,
    EditionOption,
    LeagueFetch,
    ParseError,
    ScrapedTeam,
    ScrapeError,
    SofifaSession,
    TeamRecord,
    ValidationError,
    build_records,
    cache_path,
    find_edition,
    is_challenge_page,
    parse_edition_options,
    parse_league_catalog,
    parse_next_page_href,
    parse_teams_page,
    parse_version_ids,
    scrape,
    select_pool_leagues,
    teams_url,
    validate_records,
    write_csv,
)
from app.scripts.spin_pool import PoolLeague, parse_pool

EDITION_HTML = """<html><head><title>Sofifa</title></head><body>
<header><section><p>
  <select name="v">
    <option value="/?v=26">FC 26</option>
    <option value="/?v=27" selected>FC 27</option>
  </select>
  <select name="r">
    <option value="/?r=270034">Squad update 2</option>
    <option value="/?r=270011">Launch</option>
  </select>
</p></section></header>
</body></html>"""

EDITION_HTML_NO_FC27 = """<html><body>
<header><section><p>
  <select name="v">
    <option value="/?v=25">FC 25</option>
    <option value="/?v=26">FC 26</option>
  </select>
  <select name="r"><option value="/?r=260001">Launch</option></select>
</p></section></header>
</body></html>"""

CATALOG_PAYLOAD: dict[str, Any] = {
    "data": [
        {
            "id": 0,
            "childs": [
                {"id": 13, "nationName": "England", "value": "Premier League"},
                {"id": 53, "nationName": "Spain", "value": "La Liga"},
            ],
        },
        {
            "id": 1,
            "childs": [
                {"id": 63, "nationName": "Belgium", "value": "Pro League"},
                {"id": 64, "nationName": "Saudi Arabia", "value": "Pro League"},
            ],
        },
    ]
}


def team_row(rank: int, name: str, team_id: int, **cells: str) -> str:
    """One `<tr>` in sofifa's shape: rank, then the team link, then data-col cells."""
    defaults = {"oa": "85", "at": "80", "md": "75", "df": "70", "ps": "26"}
    defaults.update(cells)
    tds = "".join(
        f'<td data-col="{col}">{value}</td>'
        for col, value in defaults.items()
        if value is not None
    )
    slug = name.lower().replace(" ", "-")
    return (
        f"<tr><td>{rank}</td>"
        f'<td><a href="/team/{team_id}/{slug}/">{name}</a></td>{tds}</tr>'
    )


def teams_page(rows: list[str]) -> str:
    return (
        "<html><body><table><tbody>" + "".join(rows) + "</tbody></table></body></html>"
    )


def league_page(league_prefix: str, count: int = 10, **overrides: str) -> str:
    return teams_page(
        [
            team_row(
                index,
                f"{league_prefix} Team {index}",
                team_id=1000 + index,
                **overrides,
            )
            for index in range(1, count + 1)
        ]
    )


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def pool_dict() -> dict[str, Any]:
    """13 curated leagues / 12 spin-eligible, ids 101..113 (101 = La Liga)."""
    names = [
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
    return {
        "edition": "fc27",
        "leagues": [
            {
                "sofifa_league_id": 100 + index,
                "name": name,
                "country": country,
                "spin_eligible": index != 13,  # Saudi Pro League: manual matches only
            }
            for index, (name, country) in enumerate(names, start=1)
        ],
    }


@pytest.fixture
def pool(pool_dict: dict[str, Any]) -> Any:
    return parse_pool(pool_dict)


@pytest.fixture
def fake_session() -> Any:
    """A tiny stand-in for SofifaSession: serves canned HTML/JSON, no browser."""

    class FakeSession:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def fetch_html(self, url: str) -> str:
            self.urls.append(url)
            if url.rstrip("/") == "https://sofifa.com":
                return EDITION_HTML
            if "v=27" in url:
                return EDITION_HTML
            raise AssertionError(f"unexpected url {url}")

        def fetch_json_in_page(self, path: str) -> Any:
            self.urls.append(path)
            assert path == "/api/league"
            return CATALOG_PAYLOAD

        def throttle(self) -> None:
            pass

    return FakeSession()


# --------------------------------------------------------------------------- #
# Edition / version / catalog parsers (E2 steps 1-2)
# --------------------------------------------------------------------------- #
def test_parse_edition_options_reads_the_edition_selector() -> None:
    options = parse_edition_options(EDITION_HTML)

    assert [option.label for option in options] == ["FC 26", "FC 27"]
    assert [option.version_param for option in options] == [26, 27]
    assert options[1].url == "/?v=27"


def test_parse_version_ids_reads_the_roster_selector() -> None:
    assert parse_version_ids(EDITION_HTML) == [270034, 270011]


def test_parse_version_ids_without_a_second_select() -> None:
    html = "<html><body><header><section><p><select><option>/</option></select>"
    assert parse_version_ids(html) == []


def test_find_edition_picks_fc27() -> None:
    editions = parse_edition_options(EDITION_HTML)

    found = find_edition(editions, 27)

    assert found is not None
    assert found.label == "FC 27"
    assert find_edition(editions, 28) is None


def test_parse_league_catalog_flattens_groups() -> None:
    entries = parse_league_catalog(CATALOG_PAYLOAD)

    assert [
        (entry.sofifa_league_id, entry.name, entry.country) for entry in entries
    ] == [
        (13, "Premier League", "England"),
        (53, "La Liga", "Spain"),
        (63, "Pro League", "Belgium"),
        (64, "Pro League", "Saudi Arabia"),
    ]


def test_parse_league_catalog_rejects_an_empty_payload() -> None:
    with pytest.raises(ParseError, match="no leagues found"):
        parse_league_catalog({"data": []})


def test_parse_league_catalog_rejects_a_non_object_payload() -> None:
    with pytest.raises(ParseError, match="expected an object"):
        parse_league_catalog(["nope"])


# --------------------------------------------------------------------------- #
# Teams parser (E2 step 4) — the data-col contract
# --------------------------------------------------------------------------- #
def test_parse_teams_page_reads_ratings_by_data_col() -> None:
    html = teams_page(
        [team_row(1, "Real Madrid", 243, oa="85", at="88", md="86", df="83", ps="26")]
    )

    teams = parse_teams_page(html)

    assert len(teams) == 1
    team = teams[0]
    assert team.name == "Real Madrid"
    assert team.sofifa_team_id == 243
    assert (team.attack, team.midfield, team.defense) == (88, 86, 83)
    assert team.ea_overall == 85
    assert team.players == 26


def test_parse_teams_page_is_immune_to_column_reordering() -> None:
    """`data-col` survives reordering — the whole reason for not using positions."""
    row = (
        "<tr><td>1</td>"
        '<td><a href="/team/243/real-madrid/">Real Madrid</a></td>'
        '<td data-col="df">83</td>'
        '<td data-col="ps">26</td>'
        '<td data-col="oa">85</td>'
        '<td data-col="md">86</td>'
        '<td data-col="at">88</td>'
        "</tr>"
    )

    team = parse_teams_page(teams_page([row]))[0]

    assert (team.attack, team.midfield, team.defense) == (88, 86, 83)


def test_parse_teams_page_reads_text_inside_nested_markup() -> None:
    row = (
        "<tr><td>1</td>"
        '<td><a href="/team/243/real-madrid/"><span>Real</span> Madrid</a></td>'
        '<td data-col="oa"><span class="pill">85</span></td>'
        '<td data-col="at">88</td><td data-col="md">86</td><td data-col="df">83</td>'
        "</tr>"
    )

    team = parse_teams_page(teams_page([row]))[0]

    assert team.name == "Real Madrid"
    assert team.ea_overall == 85
    assert team.attack == 88


def test_parse_teams_page_raises_when_a_rating_cell_is_missing() -> None:
    html = teams_page([team_row(1, "Real Madrid", 243, at=None)])

    with pytest.raises(ParseError, match="Real Madrid: missing attack"):
        parse_teams_page(html)


def test_parse_teams_page_raises_on_a_non_numeric_rating() -> None:
    html = teams_page([team_row(1, "Real Madrid", 243, md="-")])

    with pytest.raises(ParseError, match="missing midfield"):
        parse_teams_page(html)


def test_parse_teams_page_raises_when_the_team_id_href_is_absent() -> None:
    row = (
        '<tr><td>1</td><td><a href="/teams?lg=53">Real Madrid</a></td>'
        '<td data-col="at">88</td><td data-col="md">86</td><td data-col="df">83</td></tr>'
    )

    with pytest.raises(ParseError, match="no /team/<id>/ href"):
        parse_teams_page(teams_page([row]))


def test_parse_teams_page_skips_rows_without_a_team_link() -> None:
    html = teams_page(
        [
            "<tr><td colspan='7'>No teams found</td></tr>",
            team_row(1, "Real Madrid", 243),
        ]
    )

    teams = parse_teams_page(html)

    assert [team.name for team in teams] == ["Real Madrid"]


def test_parse_teams_page_returns_nothing_for_an_empty_table() -> None:
    assert (
        parse_teams_page("<html><body><table><tbody></tbody></table></body></html>")
        == []
    )


# --------------------------------------------------------------------------- #
# Pagination guard + challenge detection
# --------------------------------------------------------------------------- #
def test_parse_next_page_href_absent_on_a_single_page() -> None:
    assert parse_next_page_href(league_page("La Liga")) is None


def test_parse_next_page_href_follows_a_pagination_link() -> None:
    html = (
        "<html><body><table><tbody></tbody></table>"
        '<ul class="pagination"><li><a rel="next" href="/teams?lg=53&r=1&page=2">Next</a>'
        "</li></ul></body></html>"
    )

    assert parse_next_page_href(html) == "https://sofifa.com/teams?lg=53&r=1&page=2"


def test_is_challenge_page_detects_the_cloudflare_interstitial() -> None:
    assert is_challenge_page(
        "<html><head><title>Just a moment...</title></head></html>"
    )
    assert is_challenge_page(
        "<html><body>Performing security verification</body></html>", "Just a moment..."
    )
    assert is_challenge_page(
        "<html><body>Attention Required! | Cloudflare</body></html>"
    )
    assert not is_challenge_page(EDITION_HTML, "Sofifa")


# --------------------------------------------------------------------------- #
# Validation gate (E6)
# --------------------------------------------------------------------------- #
def make_record(**overrides: Any) -> TeamRecord:
    values: dict[str, Any] = {
        "country": "Spain",
        "team": "Team A",
        "league": "La Liga",
        "attack": 80,
        "midfield": 75,
        "defense": 70,
        "ea_overall": 80,
        "players": 25,
        "sofifa_team_id": 1,
        "sofifa_league_id": 101,
        "edition": "fc27",
        "version_id": 270034,
        "scraped_at": "2026-11-01T18:20:00Z",
    }
    values.update(overrides)
    return TeamRecord(**values)


def good_records() -> list[TeamRecord]:
    """9 teams in La Liga (league 101) including the Real Madrid spot check."""
    records = [
        make_record(
            team="Real Madrid",
            attack=88,
            midfield=86,
            defense=83,
            sofifa_team_id=243,
        )
    ]
    records += [
        make_record(team=f"Team {index}", sofifa_team_id=100 + index)
        for index in range(1, 9)
    ]
    return records


def test_validate_records_accepts_a_complete_scrape(pool: Any) -> None:
    validate_records(good_records(), pool=pool, fetched_league_ids=[101])


def test_validate_records_rejects_ea_overall_scale_used_as_overall(pool: Any) -> None:
    """F1: `overall_rating = ea_overall` must fail loudly, not ship."""
    records = [
        make_record(team="Team A", attack=45, midfield=45, defense=45, sofifa_team_id=1)
    ]
    records += [
        make_record(team=f"Team {index}", sofifa_team_id=100 + index)
        for index in range(1, 9)
    ]

    with pytest.raises(ValidationError, match="attack\\+midfield\\+defense=135"):
        validate_records(
            records,
            pool=pool,
            fetched_league_ids=[101],
            reference={},
        )


def test_validate_records_rejects_out_of_range_ratings(pool: Any) -> None:
    records = good_records()
    records[2] = make_record(team="Team 2", attack=120, sofifa_team_id=102)

    with pytest.raises(ValidationError, match="attack=120 outside"):
        validate_records(records, pool=pool, fetched_league_ids=[101])


def test_validate_records_rejects_out_of_range_ea_overall(pool: Any) -> None:
    records = good_records()
    records[2] = make_record(team="Team 2", ea_overall=20, sofifa_team_id=102)

    with pytest.raises(ValidationError, match="ea_overall=20 outside 40..99"):
        validate_records(records, pool=pool, fetched_league_ids=[101])


def test_validate_records_rejects_a_truncated_league(pool: Any) -> None:
    records = good_records()[:3]

    with pytest.raises(ValidationError, match="only 3 teams"):
        validate_records(records, pool=pool, fetched_league_ids=[101])


def test_validate_records_rejects_a_fetched_league_with_no_teams(pool: Any) -> None:
    with pytest.raises(ValidationError, match="fetched league produced no teams"):
        validate_records(good_records(), pool=pool, fetched_league_ids=[101, 102])


def test_validate_records_rejects_a_league_outside_the_pool(pool: Any) -> None:
    records = good_records()
    records.append(
        make_record(team="Unwanted FC", sofifa_league_id=999, sofifa_team_id=999)
    )

    with pytest.raises(ValidationError, match="not in the pool file"):
        validate_records(records, pool=pool, fetched_league_ids=[101])


def test_validate_records_rejects_duplicate_league_team(pool: Any) -> None:
    records = good_records()
    records.append(make_record(team="Team 1", sofifa_team_id=555))

    with pytest.raises(ValidationError, match="duplicate \\(league, team\\)"):
        validate_records(records, pool=pool, fetched_league_ids=[101])


def test_validate_records_rejects_duplicate_sofifa_team_id(pool: Any) -> None:
    records = good_records()
    records.append(make_record(team="Impostor FC", sofifa_team_id=243))

    with pytest.raises(ValidationError, match="duplicate sofifa_team_id 243"):
        validate_records(records, pool=pool, fetched_league_ids=[101])


def test_validate_records_spot_check_catches_swapped_columns(pool: Any) -> None:
    """A column swap (or a bad mapping) moves a rating well past ±10."""
    records = good_records()
    records[0] = make_record(
        team="Real Madrid", attack=86, midfield=88, defense=60, sofifa_team_id=243
    )

    with pytest.raises(ValidationError, match="spot check: La Liga/Real Madrid"):
        validate_records(
            records,
            pool=pool,
            fetched_league_ids=[101],
            reference={"Real Madrid": (88, 86, 83)},
        )


def test_validate_records_spot_check_requires_real_madrid_when_la_liga_is_fetched(
    pool: Any,
) -> None:
    records = [
        make_record(team=f"Team {index}", sofifa_team_id=100 + index)
        for index in range(1, 10)
    ]

    with pytest.raises(ValidationError, match="spot check: Real Madrid missing"):
        validate_records(
            records,
            pool=pool,
            fetched_league_ids=[101],
            reference={"Real Madrid": (88, 86, 83)},
        )


def test_validate_records_rejects_an_empty_scrape(pool: Any) -> None:
    with pytest.raises(ValidationError, match="no team rows"):
        validate_records([], pool=pool, fetched_league_ids=[101])


def test_build_records_carries_the_pool_league_identity(pool: Any) -> None:
    la_liga = pool.by_sofifa_id()[101]
    fetches = [
        LeagueFetch(
            pool_league=la_liga,
            teams=[ScrapedTeam("Real Madrid", 243, 88, 86, 83, 85, 26)],
        )
    ]

    records = build_records(
        fetches, edition="fc27", version_id=270034, scraped_at="2026-11-01T18:20:00Z"
    )

    assert len(records) == 1
    record = records[0]
    assert (record.country, record.league) == ("Spain", "La Liga")
    assert record.overall_rating == 257  # sum, never EA's 85
    assert record.ea_overall == 85
    assert record.csv_row() == [
        "Spain",
        "Real Madrid",
        "La Liga",
        "88",
        "86",
        "83",
        "85",
        "26",
        "243",
        "101",
        "fc27",
        "270034",
        "2026-11-01T18:20:00Z",
    ]


def test_build_records_tolerates_missing_dates_and_players() -> None:
    league = PoolLeague(
        name="La Liga", country="Spain", spin_eligible=True, sofifa_league_id=1
    )
    fetches = [LeagueFetch(league, [ScrapedTeam("Team A", 1, 80, 75, 70, None, None)])]

    record = build_records(fetches, edition="fc27", version_id=None, scraped_at="now")[
        0
    ]

    assert record.csv_row()[6:8] == ["", ""]  # EA_Overall, Players


# --------------------------------------------------------------------------- #
# CSV output: schema (E5) + atomic write
# --------------------------------------------------------------------------- #
def test_write_csv_uses_the_documented_schema_and_leaves_no_tmp(tmp_path: Path) -> None:
    out_path = tmp_path / "sofifa_fc27_teams.csv"

    write_csv(good_records(), out_path)

    lines = out_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == ",".join(CSV_COLUMNS)
    assert CSV_COLUMNS == (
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
    )
    assert len(lines) == 10  # header + 9 teams
    assert lines[1].startswith("Spain,Real Madrid,La Liga,88,86,83,80,25,243,101,fc27,")
    assert not list(tmp_path.glob("*.tmp"))


def test_write_csv_keeps_the_old_csv_intact_when_writing_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    out_path.write_text("previous,good,data\n", encoding="utf-8")

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(scrape_mod.os, "replace", boom)

    with pytest.raises(OSError):
        write_csv(good_records(), out_path)

    assert out_path.read_text(encoding="utf-8") == "previous,good,data\n"
    assert not list(tmp_path.glob("*.tmp"))


def test_csv_output_round_trips_through_the_seed_parser(tmp_path: Path) -> None:
    """E5: the CSV is a superset of what `seed_fifa_data.parse_csv` accepts."""
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    write_csv(good_records(), out_path)

    rows = seed_fifa_data.parse_csv(out_path)

    assert len(rows) == 9
    real_madrid = next(row for row in rows if row["team_name"] == "Real Madrid")
    assert real_madrid["league_name"] == "La Liga"
    assert real_madrid["country"] == "Spain"
    assert (real_madrid["attack_rating"], real_madrid["midfield_rating"]) == (88, 86)
    assert real_madrid["defense_rating"] == 83
    assert real_madrid["ea_overall"] == 80
    assert real_madrid["sofifa_team_id"] == 243
    assert real_madrid["sofifa_league_id"] == 101
    assert real_madrid["version_id"] == 270034
    assert real_madrid["scraped_at"] == "2026-11-01T18:20:00Z"


# --------------------------------------------------------------------------- #
# Cache + pipeline (`--from-cache` is the Cloudflare-proof path)
# --------------------------------------------------------------------------- #
def test_teams_url_requests_only_the_needed_columns() -> None:
    url = teams_url(53, 270034)

    assert url.startswith("https://sofifa.com/teams?lg=53&r=270034&set=true")
    for column in ("oa", "at", "md", "df", "ps"):
        assert f"showCol[]={column}" in url


def test_cache_path_shape(tmp_path: Path) -> None:
    assert cache_path(tmp_path, 53, 270034) == tmp_path / "teams_53_270034.html"


def write_cache(
    cache_dir: Path, pool: Any, version_id: int = 270034, teams: int = 10
) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    for league in pool.fetchable():
        league_id = league.sofifa_league_id
        if league.name == "La Liga":
            rows = [
                team_row(
                    1, "Real Madrid", 243, oa="85", at="88", md="86", df="83", ps="26"
                ),
                *[
                    team_row(
                        index,
                        f"{league.name} Team {index} ({league.country})",
                        team_id=league_id * 100 + index,
                    )
                    for index in range(2, teams + 1)
                ],
            ]
        else:
            rows = [
                team_row(
                    index,
                    f"{league.name} Team {index} ({league.country})",
                    team_id=league_id * 100 + index,
                )
                for index in range(1, teams + 1)
            ]
        cache_path(cache_dir, league_id, version_id).write_text(
            teams_page(rows), encoding="utf-8"
        )


def test_scrape_from_cache_produces_a_validated_csv(tmp_path: Path, pool: Any) -> None:
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    write_cache(cache_dir, pool)

    records = scrape(
        pool=pool,
        version_id=270034,
        out_path=out_path,
        cache_dir=cache_dir,
        session=None,
        from_cache=True,
    )

    assert out_path.exists()
    assert len(records) == 13 * 10
    rows = seed_fifa_data.parse_csv(out_path)
    assert {row["league_name"] for row in rows} == {
        league.name for league in pool.leagues
    }
    real_madrid = next(row for row in rows if row["team_name"] == "Real Madrid")
    assert real_madrid["sofifa_team_id"] == 243
    assert real_madrid["version_id"] == 270034


def test_scrape_from_cache_does_not_write_a_csv_when_a_league_is_missing(
    tmp_path: Path, pool: Any
) -> None:
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    out_path.write_text("previous,good,data\n", encoding="utf-8")
    write_cache(cache_dir, pool)
    for league in pool.fetchable():
        if league.name == "Serie A":
            cache_path(cache_dir, league.sofifa_league_id, 270034).unlink()

    with pytest.raises(ScrapeError, match="missing cached page"):
        scrape(
            pool=pool,
            version_id=270034,
            out_path=out_path,
            cache_dir=cache_dir,
            session=None,
            from_cache=True,
        )

    assert out_path.read_text(encoding="utf-8") == "previous,good,data\n"


def test_scrape_from_cache_never_ships_a_partial_csv(tmp_path: Path, pool: Any) -> None:
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    write_cache(cache_dir, pool)
    # Truncate one league to 3 teams: validation must reject the whole run.
    serie_a = pool.by_sofifa_id()[104]
    cache_path(cache_dir, serie_a.sofifa_league_id, 270034).write_text(
        teams_page(
            [
                team_row(index, f"Seria A Team {index}", team_id=10400 + index)
                for index in range(1, 4)
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="only 3 teams"):
        scrape(
            pool=pool,
            version_id=270034,
            out_path=out_path,
            cache_dir=cache_dir,
            session=None,
            from_cache=True,
        )

    assert not out_path.exists()


def test_scrape_from_cache_rejects_a_challenge_page_in_the_cache(
    tmp_path: Path, pool: Any
) -> None:
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    write_cache(cache_dir, pool)
    league = pool.by_sofifa_id()[102]
    cache_path(cache_dir, league.sofifa_league_id, 270034).write_text(
        "<html><head><title>Just a moment...</title></head></html>", encoding="utf-8"
    )

    with pytest.raises(ScrapeError, match="Cloudflare challenge page"):
        scrape(
            pool=pool,
            version_id=270034,
            out_path=out_path,
            cache_dir=cache_dir,
            session=None,
            from_cache=True,
        )

    assert not out_path.exists()


# --------------------------------------------------------------------------- #
# League selection (D7)
# --------------------------------------------------------------------------- #
def test_select_pool_leagues_defaults_to_every_fetchable_league(pool: Any) -> None:
    assert len(select_pool_leagues(pool)) == 13


def test_select_pool_leagues_rejects_ids_outside_the_pool(pool: Any) -> None:
    with pytest.raises(ScrapeError, match="not in the pool file"):
        select_pool_leagues(pool, [101, 999])


def test_select_pool_leagues_honours_a_subset(pool: Any) -> None:
    selected = select_pool_leagues(pool, [101])

    assert [league.name for league in selected] == ["La Liga"]


def test_infer_version_id_reads_the_cache_filenames(tmp_path: Path, pool: Any) -> None:
    write_cache(tmp_path, pool, version_id=270099)

    assert scrape_mod.infer_version_id(tmp_path, pool.fetchable()) == 270099


def test_infer_version_id_errors_when_ambiguous(tmp_path: Path, pool: Any) -> None:
    write_cache(tmp_path, pool, version_id=270099)
    write_cache(tmp_path, pool, version_id=270100)

    with pytest.raises(ScrapeError, match="several cached versions"):
        scrape_mod.infer_version_id(tmp_path, pool.fetchable())


# --------------------------------------------------------------------------- #
# Discovery (E2 steps 1-2) with a stubbed session
# --------------------------------------------------------------------------- #
def test_discover_writes_the_catalog_json(tmp_path: Path, fake_session: Any) -> None:
    payload = scrape_mod.discover(session=fake_session, cache_dir=tmp_path)

    assert payload["edition_code"] == "fc27"
    assert payload["edition_label"] == "FC 27"
    assert payload["version_id"] == 270034
    assert payload["version_ids"] == [270034, 270011]
    assert {
        "sofifa_league_id": 63,
        "name": "Pro League",
        "country": "Belgium",
    } in payload["leagues"]
    catalog_path = tmp_path / "catalog_270034.json"
    assert catalog_path.exists()
    assert payload["catalog_path"] == str(catalog_path)


def test_discover_refuses_when_sofifa_has_no_fc27_edition(tmp_path: Path) -> None:
    """No FC 27 on sofifa -> loud failure, never fabricated data."""

    class OlderOnlySession:
        def fetch_html(self, url: str) -> str:
            return EDITION_HTML_NO_FC27

        def fetch_json_in_page(self, path: str) -> Any:  # pragma: no cover
            raise AssertionError("catalog must not be fetched without an edition")

        def throttle(self) -> None:
            pass

    with pytest.raises(ScrapeError, match="does not offer the fc27 edition"):
        scrape_mod.discover(session=OlderOnlySession(), cache_dir=tmp_path)

    assert not list(tmp_path.glob("catalog_*.json"))


def test_discover_version_ids_raises_without_roster_options() -> None:
    class NoRosterSession:
        def fetch_html(self, url: str) -> str:
            return (
                "<html><body><header><section><p><select>"
                '<option value="/?v=27">FC 27</option></select>'
                "<select></select></p></section></header></body></html>"
            )

        def throttle(self) -> None:
            pass

    with pytest.raises(ParseError, match="no roster versions found"):
        scrape_mod.discover_version_ids(
            session=NoRosterSession(), edition=EditionOption("FC 27", 27, "/?v=27")
        )


# --------------------------------------------------------------------------- #
# CLI (no network: --from-cache)
# --------------------------------------------------------------------------- #
def test_cli_from_cache_writes_the_csv(
    tmp_path: Path, pool_dict: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    pool_path = tmp_path / "spin_pool_fc27.yaml"
    pool_path.write_text(yaml.safe_dump(pool_dict), encoding="utf-8")
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    write_cache(cache_dir, parse_pool(pool_dict))

    exit_code = scrape_mod.main(
        [
            "--from-cache",
            "--pool",
            str(pool_path),
            "--out",
            str(out_path),
            "--cache-dir",
            str(cache_dir),
        ]
    )

    assert exit_code == 0
    assert out_path.exists()
    captured = capsys.readouterr()
    assert "Parsing cached pages for roster version 270034" in captured.out
    assert "Wrote 130 teams in 13 leagues" in captured.out
    # The two real "Pro League" entries are reported separately (F2).
    assert "Pro League (Belgium): 10 teams" in captured.out
    assert "Pro League (Saudi Arabia): 10 teams" in captured.out


def test_cli_reports_a_validation_failure_with_exit_code_2(
    tmp_path: Path, pool_dict: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    pool_path = tmp_path / "spin_pool_fc27.yaml"
    pool_path.write_text(yaml.safe_dump(pool_dict), encoding="utf-8")
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "sofifa_fc27_teams.csv"
    write_cache(cache_dir, parse_pool(pool_dict), teams=2)  # truncated: <8 teams

    exit_code = scrape_mod.main(
        [
            "--from-cache",
            "--pool",
            str(pool_path),
            "--out",
            str(out_path),
            "--cache-dir",
            str(cache_dir),
            "--leagues",
            "101",
        ]
    )

    assert exit_code == 2
    assert not out_path.exists()
    assert "ERROR" in capsys.readouterr().err


def test_cli_reports_a_missing_pool_file_with_exit_code_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = scrape_mod.main(
        [
            "--from-cache",
            "--pool",
            str(tmp_path / "nope.yaml"),
            "--out",
            str(tmp_path / "out.csv"),
        ]
    )

    assert exit_code == 1
    assert "pool file not found" in capsys.readouterr().err


def test_cli_rejects_league_ids_outside_the_pool(
    tmp_path: Path, pool_dict: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    pool_path = tmp_path / "spin_pool_fc27.yaml"
    pool_path.write_text(yaml.safe_dump(pool_dict), encoding="utf-8")

    exit_code = scrape_mod.main(
        [
            "--from-cache",
            "--pool",
            str(pool_path),
            "--out",
            str(tmp_path / "out.csv"),
            "--cache-dir",
            str(tmp_path / "cache"),
            "--leagues",
            "999",
        ]
    )

    assert exit_code == 1
    assert "not in the pool file" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Browser session: no browser in tests, so only the guard rails
# --------------------------------------------------------------------------- #
def test_session_without_playwright_raises_a_documented_error() -> None:
    session = SofifaSession(headless=True)

    with pytest.raises(ScrapeError, match="playwright is not installed"):
        session.start()


def test_throttle_is_a_noop_with_zero_delay() -> None:
    session = SofifaSession(delay_seconds=0)

    session.throttle()  # must not block or require a browser
