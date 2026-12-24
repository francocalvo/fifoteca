# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.40", "lxml>=5", "pyyaml>=6"]
# ///
"""Sofifa team scraper — browser + fetch + parse -> CSV. **No database access.**

    python -m app.scripts.sofifa_scrape --discover          # editions + roster
                                                            #  ids + league catalog
    python -m app.scripts.sofifa_scrape                    # full 12/13-league run
    python -m app.scripts.sofifa_scrape --from-cache       # parse cached HTML only

Pipeline (PLAN Part E):

    ~/.cache/sofifa/teams_<league_id>_<version_id>.html   (raw HTML cache)
            |  parse_teams_page (data-col based, loud on missing cells)
            v
    validation gate (E6)  --fail-->  no file written, exit non-zero
            |  pass
            v
    backend/data/sofifa_fc27_teams.csv  (written to .tmp, then renamed)

Why a separate process: it needs a browser, takes minutes, and must never block
app startup or a request. The CSV is the review artifact — `git diff` on it is
the audit log.

Browser facts this design is built on (verified, PLAN §1): sofifa.com is behind
Cloudflare, so plain `requests`/`httpx` gets a 403 challenge page. The scraper
therefore drives a real Chrome through Playwright with a **persistent profile**
so the clearance cookie survives across runs (one interactive solve keeps later
runs headless for days). Heavy imports (`playwright`, `lxml`) are done lazily so
`--help` and the pure parsers work without them.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.scripts.spin_pool import PoolError, PoolLeague, SpinPool, load_pool

BASE_URL = "https://sofifa.com"
TEAMS_URL = f"{BASE_URL}/teams"
LEAGUE_CATALOG_ENDPOINT = "/api/league"

BACKEND_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BACKEND_DIR / "data"
FC26_CSV_PATH = DATA_DIR / "fifa_teams.csv"
DEFAULT_OUT_PATH = DATA_DIR / "sofifa_fc27_teams.csv"

CACHE_DIR = Path(
    os.environ.get("SOFIFA_CACHE_DIR") or Path.home() / ".cache" / "sofifa"
)
PROFILE_DIR = Path(
    os.environ.get("SOFIFA_PROFILE_DIR") or Path.home() / ".cache" / "sofifa-profile"
)

#: Edition we scrape. sofifa selects editions with `?v=<n>`; FC 27 is `v=27`.
EDITION_CODE = "fc27"
EDITION_VERSION_PARAM = 27

#: Columns requested via `showCol[]` — only what the ingest needs (E2 step 3).
COLUMNS_FOR_REQUEST = ("oa", "at", "md", "df", "ps")

#: sofifa `data-col` -> our field name (E2 step 4).
DATA_COLS = {
    "at": "attack",
    "md": "midfield",
    "df": "defense",
    "oa": "ea_overall",
    "ps": "players",
}

CSV_COLUMNS = (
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

#: Etiquette: sofifa asks for ~60 req/min; we use 1 req/s (PLAN §9 / E4).
REQUEST_DELAY_SECONDS = 1.0
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 5.0
CHALLENGE_TIMEOUT_MS = 60_000
NAV_TIMEOUT_MS = 60_000

#: A pool league that comes back with fewer teams than this is a broken page.
MIN_TEAMS_PER_LEAGUE = 8
#: sofifa paginates at 100 rows; a full page means "follow the next link".
PAGINATION_PAGE_SIZE = 100
MAX_PAGINATION_PAGES = 5

#: Validation bands (E6 / design.md §5).
RATING_MIN = 1
RATING_MAX = 99
OVERALL_SUM_MIN = 150
OVERALL_SUM_MAX = 300
EA_OVERALL_MIN = 40
EA_OVERALL_MAX = 99

#: Spot-check: catches a swapped/renamed column (E6).
SPOT_CHECK_TEAM = "Real Madrid"
SPOT_CHECK_TOLERANCE = 10

CHALLENGE_TITLE_MARKERS = (
    "just a moment",
    "attention required",
    "checking your browser",
    "performing security verification",
)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class ScrapeError(RuntimeError):
    """Base class for scraper failures."""


class ParseError(ScrapeError):
    """The page markup did not contain what the parser requires."""


class ChallengeError(ScrapeError):
    """Cloudflare challenged us (or hard-blocked us); abort, never hammer."""


class ValidationError(ScrapeError):
    """The validation gate rejected the scrape; no CSV is written."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__(
            "validation gate failed with "
            f"{len(self.problems)} problem(s):\n  - " + "\n  - ".join(self.problems)
        )


def say(message: str = "") -> None:
    """Write a line to stdout (ruff's T201 forbids bare print statements)."""
    sys.stdout.write(message + "\n")


def fail(message: str) -> None:
    """Write a line to stderr."""
    sys.stderr.write(message + "\n")


# --------------------------------------------------------------------------- #
# HTML plumbing
# --------------------------------------------------------------------------- #
def _tree(html: str) -> Any:
    """Parse HTML into an lxml tree (no network, no entity resolution)."""
    from lxml import etree  # type: ignore[import-untyped]
    from lxml import html as lxml_html

    parser = etree.HTMLParser(
        no_network=True,
        huge_tree=False,
        remove_comments=True,
    )
    try:
        return lxml_html.fromstring(html, parser=parser)
    except Exception as exc:  # pragma: no cover - defensive
        raise ParseError(f"unparseable HTML: {exc}") from exc


def _editorial_selects(tree: Any) -> list[Any]:
    """The two header `<select>`s: edition selector, then roster selector.

    Primary selector is the documented one (`//header/section/p/select`, E2
    step 1); the looser ones are fallbacks in case sofifa reshuffles the header
    wrapper. Both selects must exist for the element to be considered the pair.
    """
    for xpath in (
        "//header/section/p/select",
        "//header//select",
        "//select",
    ):
        nodes = tree.xpath(xpath)
        if len(nodes) >= 2:
            return list(nodes[:2])
    return list(tree.xpath("//select"))


def is_challenge_page(html: str | None = None, title: str | None = None) -> bool:
    """True when the response is a Cloudflare interstitial rather than sofifa."""
    lowered_title = (title or "").strip().lower()
    if any(marker in lowered_title for marker in CHALLENGE_TITLE_MARKERS):
        return True
    lowered_html = (html or "")[:8000].lower()
    if any(marker in lowered_html for marker in CHALLENGE_TITLE_MARKERS):
        return True
    # `<title>Just a moment...` plus the CF challenge script.
    return "cf-challenge" in lowered_html or "challenge-platform" in lowered_html


# --------------------------------------------------------------------------- #
# Pure parsers
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EditionOption:
    """One `<option>` of the edition selector (`?v=27`)."""

    label: str
    version_param: int | None
    url: str


@dataclass(frozen=True)
class LeagueEntry:
    """One league of sofifa's catalog (`/api/league`)."""

    sofifa_league_id: int
    name: str
    country: str


@dataclass(frozen=True)
class ScrapedTeam:
    """One parsed `<tr>` of a league page."""

    name: str
    sofifa_team_id: int | None
    attack: int | None
    midfield: int | None
    defense: int | None
    ea_overall: int | None
    players: int | None


def parse_edition_options(html: str) -> list[EditionOption]:
    """Parse the edition selector: `FC 27` -> `/?v=27` (E2 step 1)."""
    tree = _tree(html)
    selects = _editorial_selects(tree)
    if not selects:
        return []

    options: list[EditionOption] = []
    for node in selects[0].xpath("./option"):
        label = (node.text or "").strip()
        url = (node.get("value") or "").strip()
        if not label and not url:
            continue
        match = re.search(r"[?&]v=(\d+)", url)
        options.append(
            EditionOption(
                label=label,
                version_param=int(match.group(1)) if match else None,
                url=url,
            )
        )
    return options


def parse_version_ids(html: str) -> list[int]:
    """Parse the roster-version selector (`?r=270034`) into version ids."""
    tree = _tree(html)
    selects = _editorial_selects(tree)
    if len(selects) < 2:
        return []

    version_ids: list[int] = []
    for node in selects[1].xpath("./option"):
        match = re.search(r"[?&]r=(\d+)", node.get("value") or "")
        if match:
            version_ids.append(int(match.group(1)))
    return version_ids


def parse_league_catalog(payload: Any) -> list[LeagueEntry]:
    """Flatten `/api/league` (`data[].childs[]`) into league entries."""
    if not isinstance(payload, dict):
        raise ParseError(
            f"league catalog: expected an object, got {type(payload).__name__}"
        )

    entries: list[LeagueEntry] = []
    for group in payload.get("data") or []:
        if not isinstance(group, dict):
            continue
        for child in group.get("childs") or []:
            if not isinstance(child, dict):
                continue
            league_id = child.get("id")
            name = child.get("value")
            country = child.get("nationName")
            if league_id is None or not name:
                continue
            try:
                league_id = int(league_id)
            except (TypeError, ValueError):
                continue
            entries.append(
                LeagueEntry(
                    sofifa_league_id=league_id,
                    name=str(name).strip(),
                    country=str(country or "").strip(),
                )
            )
    if not entries:
        raise ParseError("league catalog: no leagues found in /api/league payload")
    return entries


def _cell_text(row: Any, data_col: str) -> str:
    return "".join(row.xpath(f".//td[@data-col='{data_col}']//text()")).strip()


def _maybe_int(text: str) -> int | None:
    return int(text) if text.isdigit() else None


def parse_teams_page(html: str) -> list[ScrapedTeam]:
    """Parse a `/teams?...` page's rows, keyed by `data-col` (E2 step 4).

    ``data-col`` survives column reordering, and a missing rating cell raises
    :class:`ParseError` instead of silently shifting columns (R3/R4).

    Raises:
        ParseError: if a row's team link or a required rating cell is missing.
    """
    tree = _tree(html)
    teams: list[ScrapedTeam] = []

    for row in tree.xpath("//table/tbody/tr"):
        links = row.xpath(".//td[2]//a")
        if not links:
            # Not a team row (spacer / empty-state row).
            continue
        link = links[0]
        name = "".join(link.itertext()).strip()
        if not name:
            continue

        href = link.get("href") or ""
        id_match = re.search(r"/team/(\d+)/", href)
        if id_match is None:
            raise ParseError(f"{name}: team row has no /team/<id>/ href ({href!r})")

        values: dict[str, int | None] = {}
        for data_col, field_name in DATA_COLS.items():
            values[field_name] = _maybe_int(_cell_text(row, data_col))

        for required in ("attack", "midfield", "defense"):
            if values[required] is None:
                raise ParseError(
                    f"{name}: missing {required} (data-col cell absent or not a number)"
                )

        teams.append(
            ScrapedTeam(
                name=name,
                sofifa_team_id=int(id_match.group(1)),
                attack=values["attack"],
                midfield=values["midfield"],
                defense=values["defense"],
                ea_overall=values["ea_overall"],
                players=values["players"],
            )
        )

    return teams


def parse_next_page_href(html: str) -> str | None:
    """Return the `.pagination` next-page href, if the page is paginated."""
    tree = _tree(html)
    anchors = tree.xpath(
        "//*[contains(concat(' ', normalize-space(@class), ' '), ' pagination ')]//a"
    )
    for anchor in anchors:
        rel = (anchor.get("rel") or "").lower()
        text = "".join(anchor.itertext()).strip().lower()
        href = (anchor.get("href") or "").strip()
        if not href or "teams" not in href:
            continue
        if rel == "next" or text in {"next", "next ›", "next »", ">"}:
            return href if href.startswith("http") else f"{BASE_URL}{href}"
    return None


# --------------------------------------------------------------------------- #
# Records + validation (E5/E6)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class TeamRecord:
    """One CSV row."""

    country: str
    team: str
    league: str
    attack: int | None
    midfield: int | None
    defense: int | None
    ea_overall: int | None
    players: int | None
    sofifa_team_id: int | None
    sofifa_league_id: int | None
    edition: str
    version_id: int | None
    scraped_at: str

    @property
    def overall_rating(self) -> int | None:
        """Derived sum — the canonical gameplay scale (design.md §5)."""
        if self.attack is None or self.midfield is None or self.defense is None:
            return None
        return self.attack + self.midfield + self.defense

    def csv_row(self) -> list[str]:
        def cell(value: object) -> str:
            return "" if value is None else str(value)

        return [
            cell(self.country),
            cell(self.team),
            cell(self.league),
            cell(self.attack),
            cell(self.midfield),
            cell(self.defense),
            cell(self.ea_overall),
            cell(self.players),
            cell(self.sofifa_team_id),
            cell(self.sofifa_league_id),
            cell(self.edition),
            cell(self.version_id),
            cell(self.scraped_at),
        ]


@dataclass
class LeagueFetch:
    """Everything parsed for one pool league (one or more paginated pages)."""

    pool_league: PoolLeague
    teams: list[ScrapedTeam]


def build_records(
    fetches: Sequence[LeagueFetch],
    *,
    edition: str,
    version_id: int | None,
    scraped_at: str,
) -> list[TeamRecord]:
    """Flatten fetches into CSV records (league identity comes from the pool)."""
    records: list[TeamRecord] = []
    for fetch in fetches:
        league = fetch.pool_league
        for team in fetch.teams:
            records.append(
                TeamRecord(
                    country=league.country,
                    team=team.name,
                    league=league.name,
                    attack=team.attack,
                    midfield=team.midfield,
                    defense=team.defense,
                    ea_overall=team.ea_overall,
                    players=team.players,
                    sofifa_team_id=team.sofifa_team_id,
                    sofifa_league_id=league.sofifa_league_id,
                    edition=edition,
                    version_id=version_id,
                    scraped_at=scraped_at,
                )
            )
    return records


def load_reference_ratings(
    csv_path: Path = FC26_CSV_PATH,
) -> dict[str, tuple[int, int, int]]:
    """Previous-edition (FC 26) ratings, used for the column-swap spot check."""
    reference: dict[str, tuple[int, int, int]] = {}
    if not csv_path.exists():
        return reference
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            team = (row.get("Team") or "").strip()
            if not team:
                continue
            try:
                reference[team] = (
                    int(row["Attack"]),
                    int(row["Midfield"]),
                    int(row["Defence"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
    return reference


def validate_records(
    records: Sequence[TeamRecord],
    *,
    pool: SpinPool,
    fetched_league_ids: Iterable[int],
    reference: dict[str, tuple[int, int, int]] | None = None,
) -> None:
    """The E6 validation gate. Raises :class:`ValidationError` listing every problem.

    Nothing is written unless this passes.
    """
    problems: list[str] = []
    fetched_ids = set(fetched_league_ids)
    pool_by_id = pool.by_sofifa_id()

    if not records:
        raise ValidationError(["scrape produced no team rows"])

    if reference is None:
        reference = load_reference_ratings()

    # Per-row rating bands (F1: sums, never EA's 40..90 scale).
    for record in records:
        label = f"{record.league}/{record.team}"
        for field_name in ("attack", "midfield", "defense"):
            value = getattr(record, field_name)
            if value is None:
                problems.append(f"{label}: {field_name} missing")
            elif not RATING_MIN <= value <= RATING_MAX:
                problems.append(
                    f"{label}: {field_name}={value} outside {RATING_MIN}..{RATING_MAX}"
                )

        overall = record.overall_rating
        if overall is not None and not OVERALL_SUM_MIN <= overall <= OVERALL_SUM_MAX:
            problems.append(
                f"{label}: attack+midfield+defense={overall} outside"
                f" {OVERALL_SUM_MIN}..{OVERALL_SUM_MAX} (rating-scale guard, design §5)"
            )

        if record.ea_overall is not None and not (
            EA_OVERALL_MIN <= record.ea_overall <= EA_OVERALL_MAX
        ):
            problems.append(
                f"{label}: ea_overall={record.ea_overall} outside"
                f" {EA_OVERALL_MIN}..{EA_OVERALL_MAX}"
            )

        if record.sofifa_team_id is None:
            problems.append(f"{label}: sofifa_team_id missing")
        if record.sofifa_league_id is None:
            problems.append(
                f"{label}: sofifa_league_id missing (league not in the pool)"
            )
        elif record.sofifa_league_id not in pool_by_id:
            problems.append(
                f"{label}: sofifa_league_id={record.sofifa_league_id} is not in the pool"
                " file (D7: only curated leagues are ingested)"
            )

    # League coverage: every fetched league must be present, and nothing else.
    counts: dict[int, int] = {}
    for record in records:
        if record.sofifa_league_id is not None:
            counts[record.sofifa_league_id] = counts.get(record.sofifa_league_id, 0) + 1

    for league_id in sorted(fetched_ids):
        count = counts.get(league_id, 0)
        league = pool_by_id.get(league_id)
        label = f"{league.name} ({league.country})" if league else f"league {league_id}"
        if count == 0:
            problems.append(f"{label}: fetched league produced no teams")
        elif count < MIN_TEAMS_PER_LEAGUE:
            problems.append(
                f"{label}: only {count} teams (expected at least"
                f" {MIN_TEAMS_PER_LEAGUE}; truncated page?)"
            )

    unexpected = set(counts) - fetched_ids
    for league_id in sorted(unexpected):
        problems.append(
            f"league {league_id}: teams present but the league was not fetched"
        )

    # Duplicates: (league, team) and sofifa team id must both be unique.
    seen_pairs: set[tuple[str, str]] = set()
    seen_team_ids: set[int] = set()
    for record in records:
        pair = (record.league, record.team)
        if pair in seen_pairs:
            problems.append(
                f"{record.league}/{record.team}: duplicate (league, team) row"
            )
        seen_pairs.add(pair)

        if record.sofifa_team_id is not None:
            if record.sofifa_team_id in seen_team_ids:
                problems.append(
                    f"{record.league}/{record.team}: duplicate sofifa_team_id"
                    f" {record.sofifa_team_id}"
                )
            seen_team_ids.add(record.sofifa_team_id)

    # Spot check a known team against the previous edition (catches swaps).
    problems.extend(
        _spot_check(
            records,
            reference=reference,
            fetched_league_names={
                pool_by_id[i].name for i in fetched_ids if i in pool_by_id
            },
        )
    )

    if problems:
        raise ValidationError(problems)


def _spot_check(
    records: Sequence[TeamRecord],
    *,
    reference: dict[str, tuple[int, int, int]],
    fetched_league_names: set[str],
    team: str = SPOT_CHECK_TEAM,
    tolerance: int = SPOT_CHECK_TOLERANCE,
) -> list[str]:
    expected = reference.get(team)
    if expected is None:
        return []  # no FC 26 reference available (fresh checkout without the CSV)

    matches = [record for record in records if record.team == team]
    if not matches:
        if any(name == "La Liga" for name in fetched_league_names):
            return [f"spot check: {team} missing from the scrape"]
        return []

    problems: list[str] = []
    for record in matches:
        if record.attack is None or record.midfield is None or record.defense is None:
            continue  # already reported as a missing rating / parse error
        actual = (record.attack, record.midfield, record.defense)
        deltas = [abs(a - e) for a, e in zip(actual, expected, strict=True)]
        if max(deltas) > tolerance:
            problems.append(
                f"spot check: {record.league}/{team} attack/midfield/defense"
                f" {actual} differs from the previous edition {expected} by more"
                f" than ±{tolerance} (swapped columns?)"
            )
    return problems


def write_csv(records: Sequence[TeamRecord], path: Path) -> Path:
    """Write the CSV atomically: `.tmp` first, rename only when complete."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(target.name + ".tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(CSV_COLUMNS)
            for record in records:
                writer.writerow(record.csv_row())
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


# --------------------------------------------------------------------------- #
# URLs + cache
# --------------------------------------------------------------------------- #
def teams_url(league_id: int, version_id: int) -> str:
    """`/teams?lg=..&r=..&set=true&showCol[]=..` (E2 step 3)."""
    columns = "&".join(f"showCol[]={column}" for column in COLUMNS_FOR_REQUEST)
    return f"{TEAMS_URL}?lg={league_id}&r={version_id}&set=true&{columns}"


def cache_path(cache_dir: Path, league_id: int, version_id: int) -> Path:
    """`~/.cache/sofifa/teams_<league_id>_<version_id>.html` (E4)."""
    return Path(cache_dir) / f"teams_{league_id}_{version_id}.html"


def cached_version_ids(cache_dir: Path, league_id: int) -> list[int]:
    """Version ids present in the cache for a league, newest-looking first."""
    pattern = re.compile(rf"^teams_{league_id}_(\d+)\.html$")
    found: list[int] = []
    if not Path(cache_dir).is_dir():
        return found
    for entry in Path(cache_dir).iterdir():
        match = pattern.match(entry.name)
        if match:
            found.append(int(match.group(1)))
    return sorted(found, reverse=True)


# --------------------------------------------------------------------------- #
# Browser session
# --------------------------------------------------------------------------- #
class SofifaSession:
    """Playwright session with a persistent Chrome profile (keeps `cf_clearance`).

    The persistent profile is the whole trick: Cloudflare's clearance cookie is
    long-lived, so **one** interactive solve (headed run) keeps later runs
    headless for days. Nothing is ever read from the screen (D6) — we only read
    the rendered DOM, which is how the browser-side challenge can be waited out.
    """

    def __init__(
        self,
        *,
        headless: bool = False,
        profile_dir: Path = PROFILE_DIR,
        delay_seconds: float = REQUEST_DELAY_SECONDS,
        cache_dir: Path | None = None,
    ) -> None:
        self.headless = headless
        self.profile_dir = Path(profile_dir)
        self.delay_seconds = delay_seconds
        self.cache_dir = Path(cache_dir) if cache_dir is not None else CACHE_DIR
        self._playwright: Any = None
        self._context: Any = None
        self._page: Any = None
        self._last_request_at = 0.0

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self) -> SofifaSession:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def start(self) -> None:
        try:
            from playwright.sync_api import (  # type: ignore[import-not-found]
                sync_playwright,
            )
        except ImportError as exc:  # pragma: no cover - documented setup step
            raise ScrapeError(
                "playwright is not installed. Run the scraper with its own"
                " environment: `uv run scripts/sofifa_scrape.py ...` (PEP 723"
                " metadata installs playwright/lxml/pyyaml), or"
                " `uv run --with playwright --with lxml --with pyyaml"
                " python -m app.scripts.sofifa_scrape ...`"
            ) from exc

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._playwright = sync_playwright().start()
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self.headless,
            channel="chrome",  # real Chrome, not bundled Chromium
            args=["--disable-blink-features=AutomationControlled"],
            locale="en-US",
            viewport={"width": 1440, "height": 900},
        )
        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()

    def close(self) -> None:
        for closer in (self._context, self._playwright):
            if closer is None:
                continue
            try:
                if hasattr(closer, "close"):
                    closer.close()
                elif hasattr(closer, "stop"):
                    closer.stop()
            except Exception:  # pragma: no cover - best effort teardown
                pass
        self._context = None
        self._playwright = None
        self._page = None

    # -- fetching ----------------------------------------------------------
    def throttle(self) -> None:
        """Keep the request rate at or below the documented ceiling (1 req/s)."""
        if self.delay_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self.delay_seconds:
            time.sleep(self.delay_seconds - elapsed)
        self._last_request_at = time.monotonic()

    def _wait_out_challenge(self, url: str) -> None:
        """Wait for the Cloudflare interstitial to resolve (max 60s)."""
        try:
            self._page.wait_for_function(
                "() => document.title && !document.title.includes('Just a moment')"
                " && !document.title.includes('Attention Required')",
                timeout=CHALLENGE_TIMEOUT_MS,
            )
        except Exception as exc:
            title = self._safe_title()
            raise ChallengeError(
                f"Cloudflare challenge did not clear for {url} (title={title!r})."
                " Run once with --headed (in a browser you can interact with) to"
                " obtain the clearance cookie in the persistent profile, or use"
                " the manual-export fallback: save each league page as"
                f" {self.cache_dir}/teams_<league_id>_<version_id>.html and run"
                " with --from-cache."
            ) from exc

        if is_challenge_page(self._safe_content(), self._safe_title()):
            raise ChallengeError(
                f"Cloudflare challenge page still served for {url}; aborting"
                " instead of hammering the site."
            )

    def _safe_title(self) -> str:
        try:
            return str(self._page.title())
        except Exception:  # pragma: no cover - defensive
            return ""

    def _safe_content(self) -> str:
        try:
            return str(self._page.content())
        except Exception:  # pragma: no cover - defensive
            return ""

    def fetch_html(self, url: str) -> str:
        """Navigate to ``url`` in the browser and return the rendered HTML."""
        from playwright.sync_api import Error as PlaywrightError

        last_error: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            self.throttle()
            try:
                response = self._page.goto(
                    url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS
                )
            except PlaywrightError as exc:  # network hiccup -> backoff retry
                last_error = exc
                if attempt < MAX_RETRIES:
                    time.sleep(RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1)))
                    continue
                raise ScrapeError(f"navigation failed for {url}: {exc}") from exc

            self._wait_out_challenge(url)

            status = getattr(response, "status", None) or 0
            if status in (403, 429, 503):
                last_error = ScrapeError(
                    f"GET {url} -> HTTP {status}"
                    + (" (rate limited)" if status == 429 else " (Cloudflare block)")
                )
                if attempt < MAX_RETRIES:
                    time.sleep(RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1)))
                    continue
                raise last_error
            if status >= 400:
                raise ScrapeError(f"GET {url} -> HTTP {status}")

            html = self._safe_content()
            if is_challenge_page(html, self._safe_title()):
                raise ChallengeError(
                    f"Cloudflare challenge served for {url}; aborting the run."
                )
            return html

        raise last_error or ScrapeError(f"could not fetch {url}")  # pragma: no cover

    def fetch_json_in_page(self, path: str) -> Any:
        """Fetch a JSON endpoint **from inside the page** (keeps CF clearance).

        `page.request` bypasses the browser network stack and gets challenged,
        so the request is issued by the page's own `fetch` (E2 step 2).
        """
        self.throttle()
        try:
            payload = self._page.evaluate(
                "async (path) => { const r = await fetch(path, {credentials: 'include'});"
                " return {status: r.status, text: await r.text()}; }",
                path,
            )
        except Exception as exc:
            raise ScrapeError(f"in-page fetch failed for {path}: {exc}") from exc

        status = int((payload or {}).get("status") or 0)
        text = str((payload or {}).get("text") or "")
        if status >= 400:
            raise ChallengeError(f"in-page fetch {path} -> HTTP {status}")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ParseError(f"{path} did not return JSON: {text[:200]!r}") from exc


# --------------------------------------------------------------------------- #
# Discovery (E2 steps 1-2)
# --------------------------------------------------------------------------- #
def discover_editions(session: SofifaSession) -> list[EditionOption]:
    """Fetch the homepage and list the editions sofifa offers."""
    html = session.fetch_html(f"{BASE_URL}/")
    editions = parse_edition_options(html)
    if not editions:
        raise ParseError(
            "could not find the edition selector on the sofifa homepage"
            " (//header/section/p/select[1]/option) — markup changed?"
        )
    return editions


def find_edition(
    editions: Sequence[EditionOption], version_param: int
) -> EditionOption | None:
    for edition in editions:
        if edition.version_param == version_param:
            return edition
    return None


def discover_version_ids(session: SofifaSession, edition: EditionOption) -> list[int]:
    """Load the edition page and read the roster `?r=<version_id>` options."""
    url = edition.url if edition.url.startswith("http") else f"{BASE_URL}{edition.url}"
    html = session.fetch_html(url)
    version_ids = parse_version_ids(html)
    if not version_ids:
        raise ParseError(
            f"no roster versions found for edition {edition.label!r} at {url}"
            " (//header/section/p/select[2]/option with ?r=<id>)"
        )
    return version_ids


def discover(
    *,
    session: SofifaSession,
    cache_dir: Path = CACHE_DIR,
    edition_code: str = EDITION_CODE,
    edition_version_param: int = EDITION_VERSION_PARAM,
) -> dict[str, Any]:
    """`--discover`: editions, roster version ids, and the league catalog."""
    editions = discover_editions(session)
    edition = find_edition(editions, edition_version_param)
    if edition is None:
        available = ", ".join(
            f"{option.label or '?'} (v={option.version_param})" for option in editions
        )
        raise ScrapeError(
            f"sofifa does not offer the {edition_code} edition (v={edition_version_param})"
            f" yet. Available editions: {available}. Nothing to scrape — do not"
            " fabricate FC 27 data."
        )

    version_ids = discover_version_ids(session, edition)
    version_id = version_ids[0]

    catalog = parse_league_catalog(session.fetch_json_in_page(LEAGUE_CATALOG_ENDPOINT))

    payload = {
        "edition_code": edition_code,
        "edition_label": edition.label,
        "edition_url": edition.url,
        "version_ids": version_ids,
        "version_id": version_id,
        "discovered_at": utc_now(),
        "leagues": [
            {
                "sofifa_league_id": entry.sofifa_league_id,
                "name": entry.name,
                "country": entry.country,
            }
            for entry in sorted(catalog, key=lambda item: (item.name, item.country))
        ],
    }

    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    catalog_path = cache_dir / f"catalog_{version_id}.json"
    catalog_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    payload["catalog_path"] = str(catalog_path)
    return payload


# --------------------------------------------------------------------------- #
# Collection + scrape
# --------------------------------------------------------------------------- #
def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def select_pool_leagues(
    pool: SpinPool, league_ids: Sequence[int] | None = None
) -> list[PoolLeague]:
    """Pool leagues to fetch; `--leagues` must be a subset of the pool (D7)."""
    fetchable = pool.fetchable()
    if not league_ids:
        return fetchable

    by_id = {league.sofifa_league_id: league for league in fetchable}
    unknown = [league_id for league_id in league_ids if league_id not in by_id]
    if unknown:
        raise ScrapeError(
            f"--leagues {sorted(unknown)} not in the pool file"
            f" ({sorted(k for k in by_id if k is not None)}) — the scraper only"
            " fetches curated leagues (D7)"
        )
    return [by_id[league_id] for league_id in dict.fromkeys(league_ids)]


def _read_cache(cache_dir: Path, league: PoolLeague, version_id: int) -> str:
    path = cache_path(cache_dir, int(league.sofifa_league_id or 0), version_id)
    if not path.exists():
        raise ScrapeError(
            f"--from-cache: missing cached page for {league.name} ({league.country}):"
            f" {path}. Save the league page there (Chrome: Cmd+S, 'HTML only') and"
            " re-run — the parser is identical."
        )
    return path.read_text(encoding="utf-8")


def collect_league(
    *,
    league: PoolLeague,
    version_id: int,
    cache_dir: Path,
    session: SofifaSession | None,
    from_cache: bool,
) -> list[str]:
    """Return the raw HTML pages for one league (cached or freshly fetched)."""
    league_id = int(league.sofifa_league_id or 0)
    if from_cache:
        html = _read_cache(cache_dir, league, version_id)
        pages = [html]
        # Cached exports may contain the following pages next to the first one.
        page_index = 2
        while True:
            extra = cache_path(cache_dir, league_id, version_id).with_name(
                f"teams_{league_id}_{version_id}_p{page_index}.html"
            )
            if not extra.exists():
                break
            pages.append(extra.read_text(encoding="utf-8"))
            page_index += 1
        return pages

    if session is None:  # pragma: no cover - defensive
        raise ScrapeError("no browser session available for a live fetch")

    fetched_pages: list[str] = []
    url: str | None = teams_url(league_id, version_id)
    page_number = 1
    while url is not None and page_number <= MAX_PAGINATION_PAGES:
        html = session.fetch_html(url)
        cache_dir.mkdir(parents=True, exist_ok=True)
        if page_number == 1:
            target = cache_path(cache_dir, league_id, version_id)
        else:
            target = cache_path(cache_dir, league_id, version_id).with_name(
                f"teams_{league_id}_{version_id}_p{page_number}.html"
            )
        target.write_text(html, encoding="utf-8")
        fetched_pages.append(html)

        parsed = parse_teams_page(html)
        if len(parsed) < PAGINATION_PAGE_SIZE:
            break  # single page (pool leagues are 15-32 teams)
        url = parse_next_page_href(html)
        page_number += 1
    return fetched_pages


def fetch_league_teams(
    *,
    league: PoolLeague,
    version_id: int,
    cache_dir: Path,
    session: SofifaSession | None,
    from_cache: bool,
) -> LeagueFetch:
    """Parse every page of one league and assemble its :class:`LeagueFetch`."""
    pages = collect_league(
        league=league,
        version_id=version_id,
        cache_dir=cache_dir,
        session=session,
        from_cache=from_cache,
    )

    teams: list[ScrapedTeam] = []
    seen: set[int] = set()
    for page_number, html in enumerate(pages, start=1):
        if is_challenge_page(html):
            raise ChallengeError(
                f"{league.name}: cached/fetched page {page_number} is a Cloudflare"
                " challenge page, not team data — re-export it by hand."
            )
        for team in parse_teams_page(html):
            if team.sofifa_team_id is not None:
                if team.sofifa_team_id in seen:
                    continue  # same team repeated across paginated pages
                seen.add(team.sofifa_team_id)
            teams.append(team)

    return LeagueFetch(pool_league=league, teams=teams)


def scrape(
    *,
    pool: SpinPool,
    version_id: int,
    out_path: Path = DEFAULT_OUT_PATH,
    cache_dir: Path = CACHE_DIR,
    session: SofifaSession | None = None,
    from_cache: bool = False,
    league_ids: Sequence[int] | None = None,
    edition_code: str = EDITION_CODE,
    scraped_at: str | None = None,
) -> list[TeamRecord]:
    """Fetch/parse -> validate -> write the CSV atomically.

    Never writes a partial CSV: any error (challenge, parse, validation) raises
    before the file is touched.
    """
    leagues = select_pool_leagues(pool, league_ids)
    if not leagues:
        raise ScrapeError("no pool leagues with a sofifa id to fetch — run --discover")

    fetches: list[LeagueFetch] = []
    for index, league in enumerate(leagues):
        if index and not from_cache and session is not None:
            session.throttle()
        fetches.append(
            fetch_league_teams(
                league=league,
                version_id=version_id,
                cache_dir=cache_dir,
                session=session,
                from_cache=from_cache,
            )
        )

    records = build_records(
        fetches,
        edition=edition_code,
        version_id=version_id,
        scraped_at=scraped_at or utc_now(),
    )

    validate_records(
        records,
        pool=pool,
        fetched_league_ids=[int(league.sofifa_league_id or 0) for league in leagues],
    )

    write_csv(records, out_path)
    return records


def infer_version_id(cache_dir: Path, leagues: Sequence[PoolLeague]) -> int:
    """`--from-cache` helper: read the version id out of the cached filenames."""
    found: set[int] = set()
    for league in leagues:
        if league.sofifa_league_id is None:
            continue
        found.update(cached_version_ids(cache_dir, league.sofifa_league_id))
    if not found:
        raise ScrapeError(
            f"--from-cache: no cached league pages under {cache_dir}"
            " (expected teams_<league_id>_<version_id>.html)"
        )
    if len(found) > 1:
        raise ScrapeError(
            f"--from-cache: several cached versions found {sorted(found)};"
            " pass --version-id to pick one"
        )
    return found.pop()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sofifa_scrape.py",
        description=(
            "Scrape EA FC club teams (attack/midfield/defence) from sofifa.com"
            " into backend/data/sofifa_fc27_teams.csv. No database access."
        ),
    )
    parser.add_argument(
        "--discover",
        action="store_true",
        help="only dump editions, roster version ids and the league catalog to JSON",
    )
    parser.add_argument(
        "--leagues",
        default=None,
        help="comma-separated sofifa league ids (must be a subset of the pool file)",
    )
    parser.add_argument(
        "--pool",
        default=None,
        help="pool YAML (default: backend/data/spin_pool_fc27.yaml)",
    )
    parser.add_argument(
        "--out",
        default=str(DEFAULT_OUT_PATH),
        help="output CSV path (default: backend/data/sofifa_fc27_teams.csv)",
    )
    parser.add_argument(
        "--cache-dir",
        default=str(CACHE_DIR),
        help="raw HTML / catalog cache directory (default: ~/.cache/sofifa)",
    )
    parser.add_argument(
        "--profile-dir",
        default=str(PROFILE_DIR),
        help="persistent Chrome profile (default: ~/.cache/sofifa-profile)",
    )
    parser.add_argument(
        "--version-id",
        type=int,
        default=None,
        help="sofifa roster version id (`r=`); required for --from-cache if ambiguous",
    )
    parser.add_argument(
        "--from-cache",
        action="store_true",
        help="parse cached HTML only, no network access",
    )
    parser.add_argument(
        "--headed",
        dest="headless",
        action="store_false",
        help="run a visible browser so a human can solve the Cloudflare challenge",
    )
    parser.add_argument(
        "--headless",
        dest="headless",
        action="store_true",
        help="run headless (after the clearance cookie is cached)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=REQUEST_DELAY_SECONDS,
        help="seconds between requests (default 1.0; do not lower below 1)",
    )
    parser.set_defaults(headless=False)
    return parser


def _parse_league_ids(raw: str | None) -> list[int] | None:
    if raw is None:
        return None
    ids: list[int] = []
    for chunk in raw.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            ids.append(int(chunk))
        except ValueError as exc:
            raise ScrapeError(
                f"--leagues: {chunk!r} is not a sofifa league id"
            ) from exc
    return ids


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cache_dir = Path(args.cache_dir)

    try:
        if args.discover:
            with SofifaSession(
                headless=args.headless,
                profile_dir=Path(args.profile_dir),
                delay_seconds=args.delay,
                cache_dir=cache_dir,
            ) as session:
                payload = discover(session=session, cache_dir=cache_dir)
            say(json.dumps(payload, indent=2))
            say(f"\nCatalog written to {payload['catalog_path']}")
            return 0

        pool = load_pool(Path(args.pool) if args.pool else None)
        league_ids = _parse_league_ids(args.leagues)
        leagues = select_pool_leagues(pool, league_ids)

        if args.from_cache:
            version_id = args.version_id or infer_version_id(cache_dir, leagues)
            say(f"Parsing cached pages for roster version {version_id} ...")
            records = scrape(
                pool=pool,
                version_id=version_id,
                out_path=Path(args.out),
                cache_dir=cache_dir,
                session=None,
                from_cache=True,
                league_ids=league_ids,
                edition_code=pool.edition,
            )
        else:
            with SofifaSession(
                headless=args.headless,
                profile_dir=Path(args.profile_dir),
                delay_seconds=args.delay,
                cache_dir=cache_dir,
            ) as session:
                editions = discover_editions(session)
                edition = find_edition(editions, EDITION_VERSION_PARAM)
                if edition is None:
                    available = ", ".join(
                        f"{option.label or '?'} (v={option.version_param})"
                        for option in editions
                    )
                    raise ScrapeError(
                        f"sofifa does not offer the {EDITION_CODE} edition"
                        f" (v={EDITION_VERSION_PARAM}) yet. Available editions:"
                        f" {available}. Nothing was scraped and no CSV was written"
                        " — do not fabricate FC 27 data."
                    )
                version_ids = discover_version_ids(session, edition)
                version_id = args.version_id or version_ids[0]
                say(
                    f"Edition {edition.label}: roster version {version_id}"
                    f" (available: {version_ids})"
                )
                records = scrape(
                    pool=pool,
                    version_id=version_id,
                    out_path=Path(args.out),
                    cache_dir=cache_dir,
                    session=session,
                    from_cache=False,
                    league_ids=league_ids,
                    edition_code=pool.edition,
                )

        # Group by (league, country): two real leagues are named "Pro League".
        per_league: dict[tuple[str, str], int] = {}
        for record in records:
            key = (record.league, record.country)
            per_league[key] = per_league.get(key, 0) + 1
        say(f"Wrote {len(records)} teams in {len(per_league)} leagues to {args.out}")
        for league_name, country in sorted(per_league):
            say(
                f"  {league_name} ({country}): {per_league[(league_name, country)]} teams"
            )
        return 0

    except ValidationError as exc:
        fail(f"ERROR: {exc}")
        fail("No CSV was written (the previous one, if any, is untouched).")
        return 2
    except (ScrapeError, PoolError) as exc:
        fail(f"ERROR: {exc}")
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
