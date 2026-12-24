"""Curated spin-pool loader shared by the scraper and the ingest (PLAN Part D).

The pool file (``backend/data/spin_pool_fc27.yaml``) is the single source of
truth for:

- **which** sofifa leagues the scraper fetches (D7 — nothing else is scraped),
- **which** leagues the ingest accepts, keyed by ``sofifa_league_id``,
- whether a league is spin-eligible (D2 — 12 of 13 entries; Saudi ``Pro League``
  is ingested for manual matches but is not spin-eligible, which fixes F2).

The loader is deliberately strict: a typo in the pool file must fail loudly
before a scrape or an ingest rather than silently widening the league pool.
"""

from pathlib import Path
from typing import Any

EXPECTED_POOL_LEAGUES = 13
EXPECTED_SPIN_ELIGIBLE = 12

VALID_SOURCES = ("sofifa", "manual")
ALLOWED_KEYS = frozenset(
    {"sofifa_league_id", "name", "country", "spin_eligible", "source", "tier", "note"}
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_POOL_PATH = BACKEND_DIR / "data" / "spin_pool_fc27.yaml"


class PoolError(ValueError):
    """Raised when the spin-pool file is missing, malformed, or incomplete."""


class PoolLeague:
    """One curated league entry."""

    __slots__ = (
        "country",
        "name",
        "note",
        "sofifa_league_id",
        "source",
        "spin_eligible",
        "tier",
    )

    def __init__(
        self,
        *,
        name: str,
        country: str,
        spin_eligible: bool,
        sofifa_league_id: int | None = None,
        source: str = "sofifa",
        tier: int = 1,
        note: str | None = None,
    ) -> None:
        self.name = name
        self.country = country
        self.spin_eligible = spin_eligible
        self.sofifa_league_id = sofifa_league_id
        self.source = source
        self.tier = tier
        self.note = note

    @property
    def key(self) -> tuple[str, str]:
        """(name, country) identity — never name alone (F2: two Pro Leagues)."""
        return (self.name, self.country)

    def __repr__(self) -> str:
        return (
            f"PoolLeague(name={self.name!r}, country={self.country!r}, "
            f"sofifa_league_id={self.sofifa_league_id!r}, "
            f"spin_eligible={self.spin_eligible!r}, source={self.source!r})"
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PoolLeague):
            return NotImplemented
        return (self.name, self.country, self.spin_eligible, self.sofifa_league_id) == (
            other.name,
            other.country,
            other.spin_eligible,
            other.sofifa_league_id,
        )

    def __hash__(self) -> int:
        return hash((self.name, self.country, self.sofifa_league_id))


class SpinPool:
    """A validated pool: the edition plus its curated leagues."""

    def __init__(
        self, edition: str, leagues: list[PoolLeague], source_path: Path | None = None
    ) -> None:
        self.edition = edition
        self.leagues = list(leagues)
        self.source_path = source_path

    def fetchable(self) -> list[PoolLeague]:
        """Leagues the scraper may fetch (those with a sofifa id)."""
        return [
            league for league in self.leagues if league.sofifa_league_id is not None
        ]

    def by_sofifa_id(self) -> dict[int, PoolLeague]:
        return {
            league.sofifa_league_id: league
            for league in self.leagues
            if league.sofifa_league_id is not None
        }

    def by_key(self) -> dict[tuple[str, str], PoolLeague]:
        return {league.key: league for league in self.leagues}

    def lookup(
        self,
        *,
        sofifa_league_id: int | None,
        name: str | None,
        country: str | None,
    ) -> PoolLeague | None:
        """Resolve a CSV/DB row to its pool entry (D7 ingest gate).

        ``sofifa_league_id`` wins when present; otherwise ``(name, country)``
        matches the leg of the pool authored by hand (``source: manual``).
        """
        if sofifa_league_id is not None:
            found = self.by_sofifa_id().get(sofifa_league_id)
            if found is not None:
                return found
        if name is not None and country is not None:
            return self.by_key().get((name, country))
        return None


def _require_bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise PoolError(f"{where}: spin_eligible must be true/false, got {value!r}")
    return value


def _require_str(value: Any, where: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PoolError(f"{where}: {field} must be a non-empty string, got {value!r}")
    return value.strip()


def _optional_int(value: Any, where: str, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise PoolError(f"{where}: {field} must be an integer or null, got {value!r}")
    return int(value)


def parse_pool(data: Any, *, source_path: Path | None = None) -> SpinPool:
    """Validate an already-loaded pool mapping (see PLAN D2)."""
    if not isinstance(data, dict):
        raise PoolError(f"pool must be a mapping, got {type(data).__name__}")

    edition = _require_str(data.get("edition"), "pool", "edition")
    raw_leagues = data.get("leagues")
    if not isinstance(raw_leagues, list):
        raise PoolError("pool: leagues must be a list")

    leagues: list[PoolLeague] = []
    for index, raw in enumerate(raw_leagues, start=1):
        where = f"leagues[{index}]"
        if not isinstance(raw, dict):
            raise PoolError(
                f"{where}: entry must be a mapping, got {type(raw).__name__}"
            )

        unknown = set(raw) - ALLOWED_KEYS
        if unknown:
            raise PoolError(f"{where}: unknown keys {sorted(unknown)}")

        name = _require_str(raw.get("name"), where, "name")
        country = _require_str(raw.get("country"), where, "country")
        spin_eligible = _require_bool(raw.get("spin_eligible"), where)
        source = _require_str(raw.get("source", "sofifa"), where, "source")
        if source not in VALID_SOURCES:
            raise PoolError(
                f"{where}: source must be one of {VALID_SOURCES}, got {source!r}"
            )

        sofifa_league_id = _optional_int(
            raw.get("sofifa_league_id"), where, "sofifa_league_id"
        )
        if source != "manual" and sofifa_league_id is None:
            raise PoolError(
                f"{where} ({name}, {country}): source {source!r} requires an integer"
                " sofifa_league_id — run `sofifa_scrape.py --discover` and fill it in"
                " (do not guess ids)"
            )

        tier = _optional_int(raw.get("tier"), where, "tier")
        note = raw.get("note")
        if note is not None and not isinstance(note, str):
            raise PoolError(f"{where}: note must be a string, got {note!r}")

        leagues.append(
            PoolLeague(
                name=name,
                country=country,
                spin_eligible=spin_eligible,
                sofifa_league_id=sofifa_league_id,
                source=source,
                tier=tier if tier is not None else 1,
                note=note,
            )
        )

    ids = [
        league.sofifa_league_id
        for league in leagues
        if league.sofifa_league_id is not None
    ]
    duplicates = _duplicates(ids)
    if duplicates:
        raise PoolError(f"pool: duplicate sofifa_league_id values {sorted(duplicates)}")

    keys = [league.key for league in leagues]
    duplicate_keys = _duplicates(keys)
    if duplicate_keys:
        raise PoolError(
            f"pool: duplicate (name, country) entries {sorted(duplicate_keys)}"
        )

    if len(leagues) != EXPECTED_POOL_LEAGUES:
        raise PoolError(
            f"pool: expected exactly {EXPECTED_POOL_LEAGUES} league entries,"
            f" got {len(leagues)}"
        )

    eligible = sum(1 for league in leagues if league.spin_eligible)
    if eligible != EXPECTED_SPIN_ELIGIBLE:
        raise PoolError(
            f"pool: expected exactly {EXPECTED_SPIN_ELIGIBLE} spin-eligible leagues,"
            f" got {eligible}"
        )

    return SpinPool(edition=edition, leagues=leagues, source_path=source_path)


def _duplicates(items: list[Any]) -> set[Any]:
    seen: set[Any] = set()
    duplicates: set[Any] = set()
    for item in items:
        if item in seen:
            duplicates.add(item)
        seen.add(item)
    return duplicates


def load_pool(path: Path | None = None) -> SpinPool:
    """Load and validate the pool YAML file.

    Raises:
        PoolError: if the file is missing, unreadable, or fails validation.
    """
    pool_path = Path(path) if path is not None else DEFAULT_POOL_PATH
    if not pool_path.exists():
        raise PoolError(f"pool file not found: {pool_path}")

    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover - pyyaml ships with uvicorn
        raise PoolError("PyYAML is required to read the pool file") from exc

    try:
        data: Any = yaml.safe_load(pool_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PoolError(f"{pool_path}: invalid YAML: {exc}") from exc

    return parse_pool(data, source_path=pool_path)
