# PLAN — Multi-Edition Support (EA FC 26 → EA FC 27) + Sofifa Team Ingest

Owner: francocalvo · Status: **reviewed — ready for implementation** (rev 2,
2026-11-01) · No code written yet · Target repo: `francocalvo/fifoteca` @
`master` (`13d8230`) · Related: `PLAN-manual-match.md` (the previous root
`PLAN.md`, renamed so it is not overwritten)

---

## How to use this document (implementing agent: read first)

- **§14 is the work order.** Tasks are grouped by rollout phase (§10). Do not
  start a phase until the previous phase's ship gate is green.
- **Decisions D1–D9 (§0) are locked.** Do not re-open them. If the code
  contradicts one, stop and report instead of improvising.
- **§15 open questions have defaults.** Implement the default unless the owner
  says otherwise.
- **Line numbers are from `13d8230`.** Re-verify each one before editing; if a
  location has moved, find it by the quoted code, not by the number.
- Each phase must leave the app fully playable. "Zero behaviour change" phases
  are checked by playing a full match on a dev stack, not just by tests.

---

## 0. Decision log

| #   | Decision | Consequence |
| --- | -------- | ----------- |
| D1  | **Only the latest edition is "the thing."** Exactly one current edition; users cannot pick one for new games. | No edition picker in the UI. Old editions are frozen reference data kept so history renders correctly. |
| D2  | **Keep the league pool** (the same 12 spin entries we spin today). | FC 27 has the same 12 spin-eligible entries as FC 26 (with the `Pro League` fix, §7). |
| D3  | **The scrape runs on the Mac.** | Playwright + real Chrome on macOS, run manually. Data reaches the server as a committed CSV. No browser in any container. |
| D4  | **Do not merge `feat/manual-add`.** | This work branches from `master`. The branch stays parked (R1). |
| D5  | **Sofifa must yield `attack`, `midfield`, `defence` per team.** | These three numbers are the point of the ingest. `overall` (`oa`) is a validation extra, not a substitute. |
| D6  | **No DIA, no screenshots, no vision.** | Scraping is DOM/attribute parsing only (`data-col` cells). |
| D7  | **Only the mapped leagues are ingested.** | Exactly the 13 leagues in the pool file (§7): 12 spin-eligible + Saudi `Pro League` (manual matches only). The scraper fetches only these; the ingest rejects any row outside the pool file. Nothing else from sofifa enters the DB. |
| D8  | **Ratings are frozen once an edition is in use.** | `seed_fifa_data --update` refuses to run when any room or match references the target edition. Historical ratings are therefore immutable by construction; no denormalized rating columns on matches. |
| D9  | **Superspin and parity rules are unchanged.** | The only change in those code paths is an edition filter, so editions never mix. No `is_spin_eligible` filter; ±5 / ±29 windows, same-league-first, and the all-teams fallback stay exactly as they are. Saudi `Pro League` teams remain reachable via superspin/parity, as they are today. |

---

## Revision history

**rev 2 (2026-11-01) — review fixes.** Every item below was a defect in rev 1;
each is fixed in the section named.

| #    | Defect in rev 1 | Fixed in |
| ---- | --------------- | -------- |
| RV1  | Phase 1 made `edition_id` NOT NULL on rooms/matches but the insert sites were not updated until Phase 4 → every room and match creation would fail after the Phase 1 deploy. | C0, §10 Phase 1 |
| RV2  | Startup seed (`init_db` → `seed_fifa_data`) runs on every deploy and was not in the plan. After FC 27 ingest it would either crash `prestart` (backend never starts) or seed FC 26 rows into FC 27 leagues. | F6, C6 |
| RV3  | Migration omitted `sofifa_league_id`, `tier`, `is_spin_eligible`, `sofifa_team_id`, `ea_overall`; NOT NULL columns had no server defaults. | Part B |
| RV4  | Migration dropped a `(name, league_id)` unique on `fifateam` that does not exist → migration error. | Part B |
| RV5  | `UNIQUE (edition_id, name)` on `fifaleague` makes it impossible to ingest Belgian and Saudi `Pro League` into the same edition. | A3, Part B |
| RV6  | Post-migration verification query multiplied team counts by rooms × matches (non-distinct count over a join fan-out). | Part B |
| RV7  | `/teams` current-edition filter broke historical match pages (`match.$matchId.tsx` loads teams by `league_id`). | F7, C2 |
| RV8  | `--update` mutated ratings in place, contradicting A1 and changing history; confirm recomputes from live team rows. | D8, Part F |
| RV9  | Import scope contradictory (D2 said "100+ leagues imported", E4/T2.6 said pool only). | D7, §7, Part E, Part F |
| RV10 | ~150 test constructor call sites would break on NOT NULL `edition_id`; not budgeted. | F8, Part H, Phase 1 |
| RV11 | Two pool tests were not implementable (teams have no country; FC 26 still has the merged league). | Part H |
| RV12 | Game spin reel (`/leagues`) would show the non-eligible Saudi league; manual-match dialog would show two identical `Pro League` entries. | C2, C4 |
| RV13 | `ondelete=CASCADE` from edition would let one `DELETE` wipe reference data. | A2–A6 (RESTRICT) |
| RV14 | No uniqueness on the sofifa team upsert key; no team/league edition consistency check. | A4, Part F |
| RV15 | Naming drift `so_fifa_team_id` vs `sofifa_team_id`; scraper snippets with a crash (`ctx.pages[0] or …`) and a Cloudflare-hostile API fetch. | A4, E2, E3 |
| RV16 | `is_current` flip as two statements can transiently violate the partial unique index. | §10 Phase 7 |
| RV17 | No backup step before a schema migration on the only copy of match history. | §10 Phase 0 |

---

## 1. Verified state of the world (checked, not assumed)

**Git / deployment**

- `master` = `origin/master` = `13d8230`, clean, on both the Mac checkout and
  the server.
- `feat/manual-add` = `180b36e`, pushed, **2 commits ahead** of `master`
  (`2eca3f1`, `180b36e`). `master` already has its own manual-match
  implementation (`267e37a`); the branch is a parallel implementation (R1).
- Server `~/fifoteca` had 144 root-owned files under `.git/objects`; fixed with
  `sudo chown -R muad:users .git` (already done).
- **Every deploy runs the seed.** `compose.yml` `prestart` runs
  `backend/scripts/prestart.sh` → `alembic upgrade head` →
  `python app/initial_data.py` → `init_db()` (`app/core/db.py`) →
  `seed_fifa_data()` on `backend/data/fifa_teams.csv`. `backend` depends on
  `prestart` with `condition: service_completed_successfully`
  (`compose.yml:68`). **Any exception in the seed means the backend does not
  start.**

**Data / schema**

- `backend/data/fifa_teams.csv` — 273 rows, 12 distinct league names, 13
  `(league, country)` pairs. No duplicate `(league, team)`; no team name appears
  in two leagues.
- `FifaTeam.overall_rating` = `attack + midfield + defense` (a **sum**, range
  171–275).
- Alembic head: `e5f6a7b8c9d0` (`add_used_league_team_ids_to_player_state`).
  Revision id `f1a2b3c4d5e6` is unused.
- Fifoteca uniqueness today: `fifaleague.name` (unnamed `UniqueConstraint` in
  `3a1295a2b5eb:30` → Postgres default name `fifaleague_name_key`),
  `fifotecaroom.code` (index), `fifotecaplayer.user_id`. **There is no unique
  constraint on `fifateam`.**
- Rooms expire 60 minutes after creation (`rooms.py:99`).

**Tests**

- `tests/conftest.py` `db` fixture (autouse) calls `init_db()` before every test
  and deletes `FifotecaPlayerState`, `FifotecaMatch`, `FifotecaRoom`,
  `FifotecaPlayer`, `FifaTeam`, `FifaLeague` after every test. It does not touch
  any edition table.
- The test DB is migrated by the same `prestart` container, so rows inserted by
  migrations (the `fifaedition` rows) exist during tests.
- ~150 direct constructor calls of `FifaLeague(` / `FifaTeam(` /
  `FifotecaRoom(` / `FifotecaMatch(` in `tests/api/routes/test_fifoteca.py`,
  `test_fifoteca_integration.py`, `test_fifoteca_ws.py`,
  `tests/services/test_spin_service.py`,
  `tests/services/test_game_service_action_handler.py`,
  `tests/scripts/test_seed_fifa_data.py`. None pass an edition.

**Production code that reads or writes reference data**

| Location | What it does |
| -------- | ------------ |
| `spin_service.py:85` | `select(FifaLeague)` — all leagues |
| `spin_service.py:170` | teams in `current_league_id` |
| `spin_service.py:369` | superspin ±5, all teams |
| `spin_service.py:448` | parity ±29, same league |
| `spin_service.py:468` | parity ±29 fallback, all teams |
| `game_service.py:177,190,195` | rating diff, protection `> 5`, parity grant `>= 30` |
| `game_service.py:238` / `:315` | `_create_match_for_current_round` inserts `FifotecaMatch` |
| `game_service.py:682` | `get_game_snapshot` — room payload for lobby and game page (WS) |
| `rooms.py:94` | inserts `FifotecaRoom` |
| `matches.py:418-427` | confirm **recomputes** rating diff + protection from live `FifaTeam` rows |
| `matches.py:490` | `list_matches` → `FifotecaMatchHistoryPublic` (`models.py:518`) |
| `manual_matches.py:128-137` | create request: loads both teams, computes diff |
| `manual_matches.py:502` | approval inserts `FifotecaMatch` |
| `leagues.py:19`, `teams.py:29` | unfiltered `GET /leagues`, `GET /teams` |
| `scripts/seed_fifa_data.py` | keys leagues by name, teams by `(name, league_id)`, skips existing |

**Frontend consumers of reference data**

| Location | Call | Purpose |
| -------- | ---- | ------- |
| `game.$roomCode.tsx:179-181` | `readLeagues()` | spin reel items (`:377-380`) |
| `game.$roomCode.tsx:219` | `readLeagueTeams({id})` | team reel |
| `ManualMatchDialog.tsx:66,74,82` | `readLeagues()`, `readTeams({leagueId})` | pickers; labels show `league.name` only (`:188`, `:229`) |
| `match.$matchId.tsx:62-74` | `readTeams({leagueId: match.playerN_league_id})` | resolves the match's teams by id from that list — **works for historical matches only if `/teams?league_id=` returns that league's teams regardless of edition** |
| `lobby.$roomCode.tsx:63`, game page | `gameState.room` | room data comes from the WS snapshot, not REST |
| `history.tsx`, `analytics.tsx` | `listMatches()` | ratings via `my_team_rating` / `opponent_team_rating` |

**Sofifa reachability** (measured from this machine)

| Request | Result |
| ------- | ------ |
| `GET https://sofifa.com/` (desktop Chrome UA) | `403` + Cloudflare "Just a moment..." challenge |
| `GET https://sofifa.com/api/league` (same UA) | `403`, identical challenge |
| Plain `curl` / `httpx` viable? | **No.** Every route is behind the challenge. |

A real browser context is mandatory — compatible with D3 and D6 (the browser
only provides the DOM; we parse attributes, never screenshots).

**Sofifa column contract** (from a maintained reference implementation)

```
GET /teams?lg={league_id}&r={version_id}&set=true
    &showCol[]=oa&showCol[]=at&showCol[]=md&showCol[]=df&showCol[]=ps
```

| sofifa `data-col` | Meaning | Our field |
| ----------------- | ------- | --------- |
| `at` | Attack | `FifaTeam.attack_rating` |
| `md` | Midfield | `FifaTeam.midfield_rating` |
| `df` | Defence | `FifaTeam.defense_rating` |
| `oa` | EA overall | `FifaTeam.ea_overall` (validation/display only) |
| `ps` | squad size | sanity check |

Team name: `//table/tbody/tr/td[2]//a`. Team id: the `/team/{id}/{slug}/` href.
(Confirm both against a cached page in T2.4 before relying on them.)

---

## 2. Findings that shape the plan

### F1 — `overall_rating` is a sum; gameplay thresholds are tuned to that scale

Sofifa's `oa` is EA's overall (≈40–90). If `overall_rating = oa`:

| Rule | Location | Threshold | Sum scale (171–275) | EA-OVR scale (40–90) |
| ---- | -------- | --------- | ------------------- | -------------------- |
| Protection awarded | `game_service.py:190` | `> 5` | occasional | almost always |
| Parity spin granted | `game_service.py:195` | `>= 30` | rare | **never** |
| Superspin window | `spin_service.py:369` | ±5 | meaningful | almost always satisfied |
| Parity window | `spin_service.py:448`, `:468` | ±29 | meaningful | always satisfied |

**Resolution:** `overall_rating` stays `attack + midfield + defense`; sofifa's
`oa` is stored separately as `ea_overall`. Zero gameplay threshold changes.

### F2 — The current pool merges two real leagues named `Pro League`

```
Pro League -> Belgium       (15 teams: Club Brugge, KRC Genk, Anderlecht, ...)
Pro League -> Saudi Arabia  (17 teams: Al Hilal, Al Nassr, Al Ittihad, ...)
```

`FifaLeague.name` is unique and the seed keys leagues by name with "first row
wins" for country, so all 32 teams sit in one league row with country
`Saudi Arabia` (the first `Pro League` row in the CSV, line 33, is Saudi). A
league spin can deal Club Brugge vs Al Hilal.

Sofifa models these as two leagues with distinct ids, so the FC 27 ingest
fixes it. Consequences for the schema: league identity within an edition is
`sofifa_league_id` when known, otherwise `(name, country)` — **never `name`
alone** (A3).

FC 26 keeps its merged row (history must keep resolving); only FC 27 is fixed.

### F3 — `GET /leagues` and `GET /teams` have no edition awareness

They return every row. With two editions, every picker would show each league
twice. The current-edition filter must be the default — but see F7 for the one
case where it must not apply.

### F4 — Three unfiltered reference-data scans in `spin_service.py`

| Line | Query | Edition-scoped today? | Change |
| ---- | ----- | --------------------- | ------ |
| 85 | `select(FifaLeague)` | **No** | edition + `is_spin_eligible` |
| 170 | teams in current league | Yes (league FK) | none |
| 369 | superspin ±5, all teams | **No** | edition only (D9) |
| 448 | parity ±29, same league | Yes (league FK) | none |
| 468 | parity ±29, all teams | **No** | edition only (D9) |

### F5 — The seed skips instead of upserting

An existing `(name, league_id)` team is `skipped`, so a re-scrape would be a
silent no-op. The ingest gains an explicit `--update`, which D8 restricts to
editions not yet in use.

### F6 — The startup seed will break after FC 27 is ingested

`init_db()` calls `seed_fifa_data()` with the FC 26 CSV on every deploy and
before every test. Today it is a no-op because every league/team already
exists. After the migration and an FC 27 ingest:

- `league_map = {league.name: league ...}` (`seed_fifa_data.py:153,180`) spans
  both editions; `"Premier League"` may resolve to the FC 27 row.
- FC 26 team names are then looked up under FC 27 league ids, miss, and are
  inserted. Without an edition the insert violates NOT NULL → `prestart` fails
  → **backend does not start**. With a defaulted edition, FC 26 rows silently
  land in FC 27 leagues → duplicated spin pool.

**Resolution (C6):** the seed is always edition-scoped; `init_db` seeds `fc26`
only, and only when `fc26` has zero teams. Otherwise it does nothing.

### F7 — Historical match pages load teams via `/teams?league_id=`

`match.$matchId.tsx:62-74` fetches `readTeams({leagueId: match.playerN_league_id})`
and picks the team by id. If `/teams` always applied the current-edition filter,
every FC 26 match page would render without teams after the cutover.

**Resolution (C2):** `/teams` applies the current-edition default **only when
`league_id` is absent**. A league belongs to exactly one edition, so
`league_id` already scopes the result.

### F8 — Tests construct models directly

~150 constructor calls in tests (§1) omit `edition_id`. Making it NOT NULL fails
them all with `IntegrityError`. Phase 1 includes a fixture plus a mechanical
sweep (Part H). This sweep is low-judgement and may be delegated.

---

## 3. Scope

**In scope**

1. A `FifaEdition` table with exactly one current edition (D1).
2. Edition-scoped league/team reference data; FC 26 frozen as history.
3. Edition pinned on rooms and matches.
4. A sofifa scraper (Mac, Playwright, DOM parsing) producing attack / midfield /
   defence for the 13 mapped FC 27 leagues (D5, D7).
5. An edition-aware ingest with validation, the pool file, and the D8 guard.
6. An edition-safe startup seed (F6).

**Out of scope**

- Choosing an edition for a new game (D1).
- Any gameplay threshold or superspin/parity rule change (F1, D9).
- Individual player ratings.
- Leagues outside the pool file (D7).
- Scheduled/automated scraping. The scraper is manual.
- Merging `feat/manual-add` (D4).
- UI changes beyond: edition badge, history/analytics edition column, league
  labels with country, spin reel showing eligible leagues only.

---

## 4. Part A — Data model

### A1. Guiding principle

> **An edition owns immutable reference-data snapshots. A match pins the
> snapshot it was played with.**

Each edition has its own `FifaLeague` / `FifaTeam` rows. `FifotecaMatch`
already references `fifateam.id`, so historical matches keep resolving to their
original rows and ratings. D8 guarantees those rows are never re-rated once an
edition is in use, so no denormalized rating columns and no historical
backfill are needed.

### A2. New table `fifaedition`

```python
class FifaEdition(SQLModel, table=True):
    __table_args__ = (
        Index(
            "uq_fifaedition_one_current",
            "is_current",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    code: str = Field(unique=True, index=True, max_length=16)   # "fc26" | "fc27"
    name: str = Field(max_length=64)                            # "EA Sports FC 27"
    season_year: int                                            # 2027
    is_current: bool = Field(default=False)                     # EXACTLY ONE row is True (D1)
    released_at: date | None = None
    sort_order: int = Field(default=0)                          # higher = newer
    # provenance, populated by the ingest
    source: str = Field(default="manual", max_length=16)         # "manual" | "sofifa"
    source_version_id: int | None = None                        # sofifa `r=` roster version
    source_scraped_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    created_at: datetime | None = Field(default_factory=get_datetime_utc, sa_type=DateTime(timezone=True))

class FifaEditionPublic(SQLModel):
    id: uuid.UUID
    code: str
    name: str
    season_year: int
    is_current: bool
```

The partial unique index makes "two current editions" a database error. Declare
it in `__table_args__` (as above) so the model and migration agree.

### A3. `FifaLeague`

```python
edition_id: uuid.UUID = Field(foreign_key="fifaedition.id", ondelete="RESTRICT", index=True)
name: str                                   # global unique REMOVED
country: str
sofifa_league_id: int | None = None         # authoritative identity when present
tier: int = Field(default=1, sa_column_kwargs={"server_default": "1"})
is_spin_eligible: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
edition: FifaEdition | None = Relationship()
# __table_args__:
#   UniqueConstraint("edition_id", "name", "country", name="uq_fifaleague_edition_name_country")
#   Index("uq_fifaleague_edition_sofifa", "edition_id", "sofifa_league_id",
#         unique=True, postgresql_where=text("sofifa_league_id IS NOT NULL"))
```

- `(edition_id, name, country)` — **not** `(edition_id, name)`: FC 27 holds
  both Belgian and Saudi `Pro League` (F2, RV5).
- `is_spin_eligible` defaults `True` at the model and DB level so existing FC 26
  rows, test fixtures, and the FC 26 seed keep today's behaviour. Only the
  `--pool` ingest path sets `False` (Part F).

### A4. `FifaTeam`

```python
edition_id: uuid.UUID = Field(foreign_key="fifaedition.id", ondelete="RESTRICT", index=True)
# Denormalized from league on purpose: superspin/parity filter teams by edition
# directly (spin_service.py:369, :468) without a join.
sofifa_team_id: int | None = None           # upsert key across re-scrapes
ea_overall: int | None = None               # sofifa `oa` — display + validation only (F1)
# __table_args__:
#   UniqueConstraint("edition_id", "league_id", "name", name="uq_fifateam_edition_league_name")
#   Index("uq_fifateam_edition_sofifa", "edition_id", "sofifa_team_id",
#         unique=True, postgresql_where=text("sofifa_team_id IS NOT NULL"))
```

`overall_rating`, `attack_rating`, `midfield_rating`, `defense_rating` keep
their exact meaning; `overall_rating == attack + midfield + defense`.

**Invariant:** `team.edition_id == team.league.edition_id`. Enforced by the
ingest (Part F) and checked by the Part B verification query and a test.

### A5. `FifotecaRoom`

```python
edition_id: uuid.UUID = Field(foreign_key="fifaedition.id", ondelete="RESTRICT", index=True)
edition: FifaEdition | None = Relationship()
```

Set at creation to the current edition; the user never chooses (D1). Pinning
means a room created on FC 26 keeps spinning FC 26 if FC 27 becomes current
mid-room.

### A6. `FifotecaMatch`

```python
edition_id: uuid.UUID = Field(foreign_key="fifaedition.id", ondelete="RESTRICT", index=True)
edition: FifaEdition | None = Relationship()
```

Lets history/analytics group by edition without walking team rows.

### A7. No change

- `FifotecaPlayerState.used_league_ids` / `used_team_ids` — UUID strings,
  edition-safe.
- `FifotecaPlayer.total_*` — stays all-time.
- `FifotecaRoom.ruleset` — orthogonal; do not overload.
- `FifotecaManualMatchRequest` — no edition column; the edition is derived from
  its teams when the match is created.

---

## 5. Part B — Migration

One revision: `backend/app/alembic/versions/f1a2b3c4d5e6_add_fifa_edition.py`,
`down_revision = "e5f6a7b8c9d0"`. Hand-written (do not trust autogenerate for
the partial indexes or the backfill).

**Upgrade, in order:**

1. `create_table("fifaedition", ...)` with every A2 column.
2. `create_index("uq_fifaedition_one_current", "fifaedition", ["is_current"], unique=True, postgresql_where=sa.text("is_current"))`.
3. Insert two rows (generate UUIDs in Python, insert with bound parameters):
   - `fc26` — `EA Sports FC 26`, `season_year=2026`, `is_current=true`,
     `sort_order=1`, `source='manual'`
   - `fc27` — `EA Sports FC 27`, `season_year=2027`, `is_current=false`,
     `sort_order=2`, `source='sofifa'`
4. `fifaleague`: add `edition_id UUID NULL`, `sofifa_league_id INTEGER NULL`,
   `tier INTEGER NOT NULL DEFAULT 1`, `is_spin_eligible BOOLEAN NOT NULL DEFAULT true`.
5. `fifateam`: add `edition_id UUID NULL`, `sofifa_team_id INTEGER NULL`,
   `ea_overall INTEGER NULL`.
6. `fifotecaroom`, `fifotecamatch`: add `edition_id UUID NULL`.
7. Backfill — everything that exists today is FC 26:

   ```sql
   UPDATE fifaleague    SET edition_id = (SELECT id FROM fifaedition WHERE code='fc26');
   UPDATE fifateam      SET edition_id = (SELECT id FROM fifaedition WHERE code='fc26');
   UPDATE fifotecaroom  SET edition_id = (SELECT id FROM fifaedition WHERE code='fc26');
   UPDATE fifotecamatch SET edition_id = (SELECT id FROM fifaedition WHERE code='fc26');
   ```

   Backfilling rooms keeps in-flight games alive across the deploy.

8. `op.drop_constraint("fifaleague_name_key", "fifaleague", type_="unique")`.
   Confirm the name on the server first (`\d fifaleague`). **There is no
   `fifateam` unique to drop** (RV4).
9. Create the new uniques:
   - `uq_fifaleague_edition_name_country` on `fifaleague (edition_id, name, country)`
   - `uq_fifaleague_edition_sofifa` on `fifaleague (edition_id, sofifa_league_id) WHERE sofifa_league_id IS NOT NULL`
   - `uq_fifateam_edition_league_name` on `fifateam (edition_id, league_id, name)`
   - `uq_fifateam_edition_sofifa` on `fifateam (edition_id, sofifa_team_id) WHERE sofifa_team_id IS NOT NULL`
10. `alter_column(..., "edition_id", nullable=False)` on all four tables.
11. Foreign keys `edition_id → fifaedition.id ON DELETE RESTRICT` and an index
    on `edition_id` for all four tables.

**Downgrade:**

1. Refuse (raise with a clear message) if any `fifaleague`, `fifateam`,
   `fifotecaroom`, or `fifotecamatch` row has `edition_id` ≠ the `fc26` id.
   Tell the operator to delete non-FC 26 data first.
2. Drop FKs, indexes, the new uniques, and the new columns.
3. Recreate `fifaleague_name_key` (`UNIQUE (name)`) — safe because only FC 26
   remains, which has unique names.
4. Drop `uq_fifaedition_one_current` and `fifaedition`.

**Post-migration verification** (save as
`backend/scripts/verify_editions.sql`; run before and after each phase that
touches data):

```sql
-- 1. Per-edition counts. Subqueries, not joins: joins fan out and inflate counts (RV6).
SELECT e.code, e.is_current,
       (SELECT count(*) FROM fifaleague l WHERE l.edition_id = e.id)                        AS leagues,
       (SELECT count(*) FROM fifaleague l WHERE l.edition_id = e.id AND l.is_spin_eligible) AS spin_leagues,
       (SELECT count(*) FROM fifateam t   WHERE t.edition_id = e.id)                        AS teams,
       (SELECT count(*) FROM fifotecaroom r  WHERE r.edition_id = e.id)                     AS rooms,
       (SELECT count(*) FROM fifotecamatch m WHERE m.edition_id = e.id)                     AS matches
FROM fifaedition e
ORDER BY e.sort_order;
-- expected after Phase 1: fc26 => leagues 12, spin_leagues 12, teams 273,
--                                 rooms/matches = the pre-migration counts, is_current = t
--                          fc27 => 0, 0, 0, 0, 0, is_current = f

-- 2. Team/league edition consistency (A4 invariant). Expect 0.
SELECT count(*) FROM fifateam t JOIN fifaleague l ON l.id = t.league_id
WHERE t.edition_id <> l.edition_id;

-- 3. Match edition matches its teams. Expect 0.
SELECT count(*) FROM fifotecamatch m
JOIN fifateam t1 ON t1.id = m.player1_team_id
JOIN fifateam t2 ON t2.id = m.player2_team_id
WHERE m.edition_id <> t1.edition_id OR m.edition_id <> t2.edition_id;

-- 4. Rating-scale invariant (F1). Expect 0.
SELECT count(*) FROM fifateam
WHERE overall_rating <> attack_rating + midfield_rating + defense_rating;

-- 5. Exactly one current edition. Expect 1.
SELECT count(*) FROM fifaedition WHERE is_current;
```

The FC 26 numbers must equal the pre-migration counts captured in Phase 0
exactly. Any difference is a stop-the-line bug.

---

## 6. Part C — Code changes

### C0. Insert sites (Phase 1 — required for the NOT NULL columns, RV1)

New module `backend/app/services/edition_service.py`:

```python
def resolve_current_edition(session: Session) -> FifaEdition:
    edition = session.exec(
        select(FifaEdition).where(col(FifaEdition.is_current).is_(True))
    ).first()
    if edition is None:
        raise HTTPException(500, "No current FIFA edition configured")
    return edition

def get_edition_by_code(session: Session, code: str) -> FifaEdition | None: ...
```

| Site | Change |
| ---- | ------ |
| `rooms.py:94` `create_room` | `edition_id=resolve_current_edition(session).id` |
| `game_service.py:315` `_create_match_for_current_round` | `edition_id=room.edition_id` |
| `manual_matches.py:502` (approval) | `edition_id=<requester team>.edition_id` after the cross-edition guard (C2) |

No request parameter for edition anywhere (D1).

### C1. Services

**`backend/app/services/spin_service.py`**

```python
@staticmethod
def _edition_of(session: Session, player_state: FifotecaPlayerState) -> uuid.UUID:
    room = session.get(FifotecaRoom, player_state.room_id)
    if room is None:
        raise ValueError("Room not found for player state")
    return room.edition_id
```

| Line | Current | Change |
| ---- | ------- | ------ |
| 85 | `select(FifaLeague)` | `.where(FifaLeague.edition_id == edition, col(FifaLeague.is_spin_eligible).is_(True))` |
| 170 | teams in current league | none — add comment "scoped by league FK" |
| 369 | superspin ±5, all teams | `.where(FifaTeam.edition_id == edition)` **only** (D9) |
| 448 | parity, same league | none — add comment "scoped by league FK" |
| 468 | parity ±29, all teams | `.where(FifaTeam.edition_id == edition)` **only** (D9) |

Add a comment at 369 and 468: "Intentionally not filtered by
`is_spin_eligible` — D9 keeps superspin/parity rules unchanged."

Spins always use the room's pinned edition, never the current one.

**`backend/app/services/game_service.py`** — no threshold changes (F1). Only
C0's insert change and the snapshot fields below.

- `get_game_snapshot` (`:682`): the room dict gains `edition_code` and
  `edition_name` (lobby and game page read the room from the snapshot).

### C2. Routes

**New `backend/app/api/routes/fifoteca/editions.py`** — register in
`fifoteca/__init__.py`.

```
GET /api/v1/fifoteca/editions -> list[FifaEditionPublic]   (ordered by sort_order desc)
```

**`leagues.py`**

- `GET /leagues`: always `.where(FifaLeague.edition_id == current.id)`.
  New optional query param `spin_eligible: bool = False`; when `true`, also
  filter `is_spin_eligible`. Order by `name, country`.
- `GET /leagues/{id}/teams`: unchanged (the league implies the edition).

**`teams.py`** (F3 + F7)

```python
if league_id is not None:
    statement = statement.where(FifaTeam.league_id == league_id)   # any edition (F7)
else:
    statement = statement.where(FifaTeam.edition_id == resolve_current_edition(session).id)
```

`min_rating` / `max_rating` unchanged.

**`rooms.py`**

- C0 change in `create_room`.
- `FifotecaRoomPublic` and `FifotecaRoomWithStatesPublic` gain
  `edition_code: str` and `edition_name: str`. Routes currently return ORM
  objects; populate via the `edition` relationship (e.g. build the public model
  explicitly with `model_validate(room, update={"edition_code": room.edition.code, ...})`).
  Apply to every route returning these schemas (`create`, `my-active`, `join`, …).

**`matches.py`**

- `list_matches` (`:490`): `FifotecaMatchHistoryPublic` (`models.py:518`) gains
  `edition_code: str`, `edition_name: str`. Load all editions once into a dict
  (there are 2 rows) — no per-match query.
- `FifotecaMatchDetail` gains `edition_code: str`.
- No edition filter on history: the edition is a displayed attribute.
- Confirm (`:418-427`) unchanged; safe because ratings are frozen (D8).

**`manual_matches.py`**

- Create (`:128-137`): after loading both teams, if
  `my_team.edition_id != opponent_team.edition_id` → `400 "Both teams must be from the same FIFA edition"`.
- Approval (`:502`): re-check the same guard (teams could in theory be edited
  between request and approval), then set `edition_id` (C0).

### C3. Models (`backend/app/models.py`)

- Add `FifaEdition`, `FifaEditionPublic` (A2).
- `FifaLeague`: A3. `FifaLeaguePublic` gains `edition_id`, `tier`,
  `is_spin_eligible`.
- `FifaTeam`: A4. `FifaTeamPublic` gains `edition_id`, `ea_overall`.
- `FifotecaRoom`: A5; public schemas gain `edition_code`, `edition_name`.
- `FifotecaMatch`: A6; `FifotecaMatchHistoryPublic` gains `edition_code`,
  `edition_name`; `FifotecaMatchDetail` gains `edition_code`.

### C4. Frontend

Run `scripts/generate-client.sh` after the backend schema lands, then:

- **`game.$roomCode.tsx:179-181`** — `FifotecaService.readLeagues({ spinEligible: true })`
  with query key `["fifoteca", "leagues", "spin"]` (distinct from the dialog's
  key). The reel must only show leagues that can actually come up (RV12).
- **`ManualMatchDialog.tsx:188, :229`** — label leagues as
  `` `${league.name} (${league.country})` `` so the two FC 27 `Pro League`s are
  distinguishable. Keep `readLeagues()` (all current-edition leagues, including
  the non-eligible Saudi league — manual matches may use it).
- **`match.$matchId.tsx`** — no change; works because of the `/teams` rule in C2.
- **Lobby + game header** — small badge from `gameState.room.edition_code`
  (`FC 27`). Informative only.
- **`history.tsx`, `AnalyticsMatchHistory.tsx`** — `edition` column as a small
  badge, rendered **only when the loaded matches contain more than one distinct
  `edition_code`**. Current single-edition experience is visually unchanged.
  No filter chips (D1).

### C5. Config

None. The current edition lives only in the `fifaedition` table.

### C6. Startup seed (F6, RV2)

`seed_fifa_data(session, rows, *, edition: FifaEdition, pool: Pool | None = None, update: bool = False)`
— edition is a required argument; every lookup is scoped to it (Part F).

`init_db()` (`app/core/db.py`):

```python
fc26 = get_edition_by_code(session, "fc26")
if fc26 is None:
    logger.warning("Edition fc26 missing — skipping FIFA seed")
elif session.exec(select(FifaTeam.id).where(FifaTeam.edition_id == fc26.id).limit(1)).first():
    pass  # FC 26 already seeded; never touch reference data at startup
else:
    seed_fifa_data(session, parse_csv(csv_path), edition=fc26)   # all leagues spin-eligible
```

- Never touches any edition other than `fc26`.
- Never raises on a populated database.
- In tests (conftest deletes all teams after each test) it still reseeds FC 26
  before each test — same as today.

---

## 7. Part D — The league pool (D2, D7)

### D1. Mapping

Counts from `backend/data/fifa_teams.csv` (FC 26).

| # | League | Country | FC 26 teams | Real league? | FC 27 spin-eligible |
| - | ------ | ------- | ----------- | ------------ | ------------------- |
| 1 | Bundesliga | Germany | 18 | yes | yes |
| 2 | Eredivisie | Netherlands | 18 | yes | yes |
| 3 | International | National Team | 28 | no — national teams | yes |
| 4 | La Liga | Spain | 20 | yes | yes |
| 5 | Liga Profesional de Fútbol | Argentina | 30 | yes | yes |
| 6 | Ligue 1 | France | 18 | yes | yes |
| 7 | Major League Soccer | USA | 30 | yes | yes |
| 8 | Premier League | England | 20 | yes | yes |
| 9 | Primeira Liga | Portugal | 18 | yes | yes |
| 10 | Pro League | **Belgium** | 15 | yes | yes |
| 11 | Pro League | **Saudi Arabia** | 17 | yes | **no** (fixes F2) |
| 12 | Serie A | Italy | 20 | yes | yes |
| 13 | Various | Other Teams | 21 | no — catch-all | yes |

13 leagues ingested (D7), 12 spin-eligible (D2). Saudi `Pro League` is in the DB
for manual matches and remains reachable through superspin/parity (D9) — as it
is today via the merged league.

### D2. Pool file

`backend/data/spin_pool_fc27.yaml` — the single source of truth for both the
scraper (which leagues to fetch) and the ingest (which leagues to accept, and
eligibility). Keyed by sofifa league id; ids come from `--discover` (T2.1). Do
not guess ids.

```yaml
edition: fc27
leagues:
  - sofifa_league_id: <from --discover>
    name: Premier League
    country: England
    spin_eligible: true
  # ... one entry per row of the D1 table ...
  - sofifa_league_id: <from --discover>
    name: Pro League
    country: Saudi Arabia
    spin_eligible: false
  # A league sofifa does not expose (see below) uses source: manual and no id:
  # - sofifa_league_id: null
  #   source: manual
  #   name: Various
  #   country: Other Teams
  #   spin_eligible: true
```

Loader validation (shared by scraper and ingest): exactly 13 entries; exactly
12 `spin_eligible: true`; no duplicate ids; no duplicate `(name, country)`;
every entry with `source` ≠ `manual` has an integer id.

**`International` / `Various` fallback.** Sofifa may not expose these as
leagues. If `--discover` shows no equivalent, mark the entry `source: manual`
and author its teams by hand in `backend/data/fc27_manual_teams.csv` (same CSV
schema, sofifa id columns empty). The ingest accepts both CSVs in one run.
Decide this at T2.2 and record the choice in the pool file.

FC 28 = copy the file with new ids. No code change.

---

## 8. Part E — Sofifa scraper (D3, D5, D6, D7)

### E1. Shape

```
scripts/sofifa_scrape.py            # Mac only. Browser + fetch + parse. NO database access.
        |  reads backend/data/spin_pool_fc27.yaml
        v
backend/data/sofifa_fc27_teams.csv  # the review artifact; committed
        |
        v
python -m app.scripts.seed_fifa_data --edition fc27 --source sofifa \
    --pool data/spin_pool_fc27.yaml data/sofifa_fc27_teams.csv [data/fc27_manual_teams.csv]
```

- Separate process: needs a browser, takes minutes, must never block the app.
- The CSV is the audit trail; `git diff` records every rating change.
- No browser in any container.
- Dependencies (`playwright`, `lxml`, `pyyaml`) declared as PEP 723 inline
  script metadata; run with `uv run scripts/sofifa_scrape.py`. **Do not add
  them to the backend's dependencies.** `channel="chrome"` uses the installed
  Chrome, so no `playwright install` is needed.

### E2. Getting attack / midfield / defence

**Step 1 — edition and roster version.** The homepage
`<header><section><p><select>` holds one `<option>` per edition (FC 27 →
`/?v=27`); loading it renders a second `<select>` whose option values carry
`?r=<version_id>`:

```python
for node in tree.xpath("//header/section/p/select[1]/option"):
    edition_label, edition_url = node.text.strip(), node.get("value")

for node in tree.xpath("//header/section/p/select[2]/option"):
    m = re.search(r"r=(\d+)", node.get("value") or "")
    if m:
        version_id = int(m.group(1))
```

`version_id` is stored on `FifaEdition.source_version_id`.

**Step 2 — league catalog (`--discover` only).** Fetch the JSON **from inside
the page** so the request carries the browser's Cloudflare clearance and
fingerprint (`page.request` does not go through the browser's network stack
and may be challenged):

```python
data = page.evaluate("() => fetch('/api/league').then(r => r.json())")
# -> { "data": [ { "childs": [ { "id": <int>, "nationName": "<country>", "value": "<league>" } ] } ] }
```

Gives sofifa league id, name, country. Belgium and Saudi `Pro League` come back
with different ids.

**Step 3 — teams for each pool league** (ids from the pool file; D7):

```
GET /teams?lg={league_id}&r={version_id}&set=true
    &showCol[]=oa&showCol[]=at&showCol[]=md&showCol[]=df&showCol[]=ps
```

**Step 4 — parse.**

```python
COLS = {"at": "attack", "md": "midfield", "df": "defense", "oa": "ea_overall", "ps": "players"}

for row in tree.xpath("//table/tbody/tr"):
    link = row.xpath(".//td[2]//a")[0]
    team_name = link.text.strip()
    team_id = int(re.search(r"/team/(\d+)/", link.get("href")).group(1))

    values = {}
    for data_col, field in COLS.items():
        text = "".join(row.xpath(f".//td[@data-col='{data_col}']//text()")).strip()
        values[field] = int(text) if text.isdigit() else None

    for required in ("attack", "midfield", "defense"):     # D5
        if values[required] is None:
            raise ParseError(f"{team_name}: missing {required} (data-col cell absent)")
```

`data-col` survives column reordering and fails loudly when a cell is missing.

**Step 5 — pagination guard.** Pool leagues fit in one page (15–32 teams). If a
page returns exactly 100 rows, follow `.pagination` and append.

### E3. Browser session

```python
with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        user_data_dir=PROFILE_DIR,          # ~/.cache/sofifa-profile
        headless=headless,                  # default False on first run
        channel="chrome",
        args=["--disable-blink-features=AutomationControlled"],
        locale="en-US",
        viewport={"width": 1440, "height": 900},
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://sofifa.com/", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => document.title && !document.title.includes('Just a moment')",
        timeout=60_000,
    )
```

The persistent profile keeps `cf_clearance`, so one interactive solve keeps
later runs headless for days. Headed mode exists only so a human can solve the
challenge; data is never read from the screen (D6).

### E4. Run modes

| Flag | Purpose |
| ---- | ------- |
| `--discover` | Dump editions, version ids, and the full league catalog to `~/.cache/sofifa/catalog_<version>.json`. No team fetches. Run first; it supplies ids for the pool file. |
| *(default)* | Fetch and parse every pool-file league with a sofifa id. |
| `--leagues <ids>` | Debug subset; must be a subset of the pool file, else exit non-zero. |
| `--headed` / `--headless` | Headed for the first run. |
| `--from-cache` | Parse cached HTML only, no network. |

Politeness and safety: 1 req/s; 3 retries with exponential backoff on 403/429;
abort the run on a detected challenge/CAPTCHA mid-run; cache raw HTML at
`~/.cache/sofifa/teams_<league_id>_<version_id>.html`; write the CSV to `.tmp`
and rename only after validation passes.

### E5. CSV schema

A superset of what `parse_csv` accepts today:

```csv
Country,Team,League,Attack,Midfield,Defence,EA_Overall,Players,SofifaTeamId,SofifaLeagueId,Edition,VersionId,ScrapedAt
Spain,Real Madrid,La Liga,88,86,83,85,26,243,53,fc27,270034,2026-11-01T18:20:00Z
```

(Values illustrative.) `Country` is sofifa's `nationName`. `parse_csv` must map
the new headers (`EA_Overall`, `SofifaTeamId`, `SofifaLeagueId`, …) and keep
accepting the old two formats.

### E6. Validation before the CSV is written

Fail the run (no file written) if any of these trip:

- any attack / midfield / defence outside `1..99`, or missing;
- `ea_overall` outside `40..99` (when present);
- `attack + midfield + defence` outside `150..300` (F1);
- fewer than 8 teams in any fetched league;
- any pool league with a sofifa id missing from the output, or any league in
  the output not in the pool file (D7);
- duplicate `(league, team)` or duplicate `SofifaTeamId`;
- **spot-check:** `Real Madrid` attack/midfield/defence each within ±10 of the
  FC 26 values (88/86/83) — catches swapped columns.

---

## 9. Part F — Ingest (`seed_fifa_data.py`)

**CLI:**

```
python -m app.scripts.seed_fifa_data --edition <code> [--source manual|sofifa]
    [--pool <yaml>] [--update] [--dry-run] <csv> [<csv> ...]
```

`--pool` is required when `--source sofifa`.

**Rules:**

1. Resolve the edition by `code`. If absent, create it with
   `is_current=false` (future editions); never create a current edition.
2. **League identity** within the edition: `sofifa_league_id` when present,
   else `(name, country)`. Never `name` alone (F2).
3. **Team identity** within the edition: `sofifa_team_id` when present, else
   `(league_id, name)`.
4. **Pool (D7):** with `--pool`, every CSV row's league must match a pool
   entry (by id, or `(name, country)` for `source: manual` entries) — otherwise
   abort. `is_spin_eligible` comes from the pool. Without `--pool` (FC 26 /
   `init_db` path) every league is spin-eligible, preserving today's behaviour.
5. **D8 guard:** if `--update` and any `fifotecaroom` or `fifotecamatch` row
   references the edition → exit non-zero with
   `"Edition <code> is in use (N rooms, M matches); ratings are frozen (D8)"`,
   no writes. Without `--update`, existing rows are skipped and only missing
   rows are created (never mutates history, so allowed at any time).
6. `--update` (edition not in use): overwrite `attack_rating`,
   `midfield_rating`, `defense_rating`, `overall_rating`, `ea_overall`.
   **Never** touch rows of another edition.
7. Re-run E6's checks server-side; assert
   `overall_rating == attack + midfield + defense` and
   `team.edition_id == league.edition_id` for every row written.
8. Whole run in one transaction. Any error → rollback, nothing written.
   `--dry-run` runs everything and rolls back, printing the summary.
9. Print:
   `N leagues created, M leagues updated, K teams created, L teams updated, S skipped, R present-in-DB-but-absent-from-CSV (reported, not deleted)`.
10. Record provenance on the edition row: `source`, `source_version_id`,
    `source_scraped_at` (from the CSV's `VersionId` / `ScrapedAt`).

**Idempotency:** running twice on the same CSV → second run reports `0 created,
0 updated`; `fifateam` count unchanged.

---

## 10. Part G — Rollout

Phases 1–4 ship with only FC 26 present and current: zero behaviour change,
verified by playing a full match on a dev stack after each phase.

| Phase | Work | Ship gate | Rollback |
| ----- | ---- | --------- | -------- |
| 0 | `pg_dump` of production; run row counts for `fifaleague`, `fifateam`, `fifotecaroom`, `fifotecamatch` and save them. | Dump restores into a scratch DB. | n/a |
| 1 | Models (Part A) + migration (Part B) + `edition_service` + insert sites (C0) + edition-scoped seed & `init_db` (C6) + test fixture sweep (Part H). | Full test suite green; `verify_editions.sql` matches Phase 0 counts; on dev: create room → spin → play → confirm a match. | `alembic downgrade` (no FC 27 data exists). |
| 2 | `editions.py`; `/leagues` (current + `spin_eligible`), `/teams` (F7 rule); client regen; game reel uses `spinEligible`; dialog league labels. | Pickers identical to before; an existing FC 26 match page still shows both teams. | Revert deploy. |
| 3 | `SpinService` edition scoping (C1). | Spin isolation tests green; full match on dev. | Revert deploy. |
| 4 | Edition fields on room/snapshot/history/detail; badges; cross-edition guard on manual matches. | A new match records `edition_id = fc26` and renders; history unchanged visually. | Revert deploy. |
| 5 | Sofifa `--discover` → pool file → scrape on the Mac (Part E). Independent of 1–4. | Reviewed `sofifa_fc27_teams.csv` (+ manual CSV if needed) committed. | n/a (files) |
| 6 | Ingest FC 27 (`--dry-run` first, then for real) while `fc26` is current. | `fc27`: 13 leagues, 12 spin-eligible; `fc26` counts unchanged; all `verify_editions.sql` invariants = 0; backend restarts cleanly (proves C6). | Delete `fc27` teams then leagues (possible only while no room/match uses `fc27`; RESTRICT FKs enforce this). |
| 7 | Flip `is_current` (single transaction, below). | A new room spins FC 27 teams; an old FC 26 match page shows FC 26 ratings. | Same transaction with codes swapped. |

**Phase 7 SQL.** The partial unique index is checked per statement, so clear
the old flag first:

```sql
BEGIN;
UPDATE fifaedition SET is_current = false WHERE code = 'fc26';
UPDATE fifaedition SET is_current = true  WHERE code = 'fc27';
COMMIT;
```

No deploy needed. Rooms created on FC 26 before the flip keep FC 26 for their
lifetime (≤ 60 min). Open browser tabs may show the cached FC 26 league list in
the spin reel until refresh; spins themselves are server-side and correct.

---

## 11. Part H — Test plan

**Fixture + sweep (Phase 1, F8)**

- `tests/utils/fifoteca.py`: `get_edition_id(session, code="fc26") -> uuid.UUID`
  (reads the migration-seeded row).
- `conftest.py`: an `edition_id` fixture returning the `fc26` id. Extend the
  cleanup to delete `fifaedition` rows whose code is not `fc26`/`fc27` (tests
  that create extra editions), after teams and leagues are deleted.
- Sweep every `FifaLeague(`, `FifaTeam(`, `FifotecaRoom(`, `FifotecaMatch(`
  constructor in tests to pass `edition_id`. Mechanical; can be delegated.
  Teams must use their league's edition.

**Spin isolation (most important regression)**

- Two editions, each with leagues/teams in overlapping rating ranges. A room
  pinned to edition A never receives an edition-B league or team from
  `spin_league`, `spin_team`, `execute_superspin`, or `execute_parity_spin`
  (both same-league and fallback branches).
- `spin_league` never returns a league with `is_spin_eligible = false`.
- **D9:** within one edition, superspin and the parity fallback *can* select a
  team from a non-eligible league (assert by making it the only in-range
  candidate).

**Schema**

- Inserting a second `is_current = true` edition raises `IntegrityError`.
- Two leagues named `Pro League` with different countries coexist in one
  edition; two with the same `(name, country)` do not.
- Deleting an edition that has leagues raises (RESTRICT).

**Migration** (manual, not pytest — there is no migration test harness)

- Restore the Phase 0 dump locally, `alembic upgrade head`, run
  `verify_editions.sql` → FC 26 counts equal Phase 0; invariants = 0.
- `alembic downgrade -1` succeeds; re-upgrade succeeds.
- Insert one `fc27` league, `alembic downgrade -1` → refuses with the message.

**API**

- `GET /leagues` → current edition only; `?spin_eligible=true` excludes
  non-eligible.
- `GET /teams` (no `league_id`) → current edition only.
- **F7 regression:** with `fc27` current, `GET /teams?league_id=<fc26 league>`
  still returns that league's FC 26 teams.
- Room create/join/my-active and the WS snapshot include `edition_code`.
- `list_matches` rows include `edition_code`/`edition_name`.
- Manual match with teams from two editions → `400`.

**Startup seed (C6)**

- Empty `fc26` → `init_db` seeds 273 teams, 12 leagues, all spin-eligible.
- Populated `fc26` → `init_db` writes nothing.
- `fc27` populated with leagues sharing FC 26 names → `init_db` raises nothing
  and writes nothing.

**Ingest**

- Run twice → second run `0 created, 0 updated`.
- FC 26 counts identical before and after an FC 27 ingest.
- Row whose league is not in the pool → abort, nothing written.
- `--update` with a room or match on the edition → non-zero exit, nothing
  written (D8). `--update` on an unused edition updates ratings.
- Wrong mapping (`overall_rating = ea_overall`) → validation aborts (F1).
- Pool fixture: after ingest, exactly one spin-eligible league named
  `Pro League`, and its `country` is `Belgium`; a `Pro League` / `Saudi Arabia`
  league exists with `is_spin_eligible = false`. (FC 27 only — FC 26 keeps the
  merged league by design.)
- Every ingested team satisfies `overall_rating == attack + midfield + defense`
  and `team.edition_id == league.edition_id`.

---

## 12. Part I — Risks

| # | Risk | Impact | Mitigation |
| - | ---- | ------ | ---------- |
| **R1** | `feat/manual-add` is a parallel implementation of manual matches. | Painful future merge. | Out of scope (D4). Phase 1 now touches `manual_matches.py:502`, so decide its fate (§15 Q4) before Phase 1 if you intend to keep it. |
| R2 | Cloudflare blocks the Mac run. | Scrape blocked. | Persistent profile; in-page fetch; `--from-cache`; fallback F-1 (§13). |
| R3 | Sofifa renames `data-col`s. | Nulls. | Parser raises on missing cells; E6 aborts. |
| R4 | Wrong column mapped. | Plausible but wrong ratings. | Range checks, Real Madrid ±10 spot-check, `ea_overall` cross-signal. |
| R5 | Rating-scale confusion reintroduced. | Parity spin silently disabled. | Sum invariant asserted at ingest, in tests, and in `verify_editions.sql`. |
| R6 | Edition flip mid-room. | Mixed editions in a room. | Room pinned at creation (A5); spins read the room's edition. |
| R7 | Pool widens. | Draws feel random. | D7: only 13 leagues exist; pool loader asserts 13/12; ingest rejects rows outside the pool. |
| R8 | Code still assumes `fifaleague.name` is unique. | `MultipleResultsFound`. | Only the seed did; C6/Part F replace it. `grep -rn "FifaLeague.name ==" backend/app` must be empty before Phase 1 ships. |
| R9 | Scraping ToS. | Ethical/legal exposure. | 1 req/s, caching, manual trigger, ~13 pages a few times a year, never republished. |
| R10 | Startup seed corrupts or blocks after FC 27 ingest (F6). | Backend down, or duplicated pool. | C6; Phase 6 gate requires a clean backend restart. |
| R11 | Test sweep misses call sites. | Red suite in Phase 1. | Phase 1 ship gate is a full green suite. |
| R12 | Ratings change under existing history (D8). | History and protection outcomes shift. | `--update` refused once an edition is in use. |
| R13 | Migration on the only copy of match history fails midway. | Data loss. | Phase 0 dump; migration rehearsed on a restored dump. |

---

## 13. Fallback ladder (if Cloudflare wins)

**F-1. Manual browser export (recommended).** Open each pool league's teams URL
(E2 step 3) in your normal Chrome, `Cmd+S` as HTML, save as
`~/.cache/sofifa/teams_<league_id>_<version_id>.html`, run the scraper with
`--from-cache`. Same parser, same validation. ~10 minutes per edition. D6
intact.

**F-2. `soccerdata` cross-check.** `sd.SoFIFA(versions=<r-id>).read_team_ratings()`
returns attack/midfield/defence; good as a validator, not the primary path
(Selenium, own league taxonomy, no pool awareness).

**F-3. Hand-authored CSV.** Today's approach; stopgap only.

---

## 14. Part J — Task checklist (work order)

Ordered by phase. A phase's ship gate (§10) must pass before the next phase.

**Status (rev 3, 2026-11-01).** Phases 1–4 and Phase 6 code are implemented and
covered by tests (403 backend, 41 frontend, all green). Phase 5 is implemented
but **blocked on sofifa**: every request from an automated browser is answered
with a Cloudflare challenge, so `--discover` has never produced a catalog,
`spin_pool_fc27.yaml` still has `sofifa_league_id: null` for all 13 leagues
(`load_pool()` therefore refuses the shipped file), and no
`sofifa_fc27_teams.csv` exists. Consequences:

- **T2.3 / T4.4 partially done**: the generated client in `frontend/src/client`
  was *not* regenerated. The edition-aware calls go through the hand-written
  wrappers in `frontend/src/lib/editions.ts` instead, so the lobby/game badge,
  the room-creation selector and the history/analytics chips are live while
  `FifotecaService` still speaks the old schema.
- **T5.3 / T5.7 blocked**, which blocks T6.3–T6.5 (ingest into a real DB) and
  all of Phase 7 (flip `is_current` to `fc27`). FC 26 remains the current
  edition: zero behaviour change in production until FC 27 data lands.

**Phase 0 — Safety**

- [ ] T0.1 `pg_dump` production; restore into a scratch DB to prove it.
- [ ] T0.2 Record row counts of `fifaleague`, `fifateam`, `fifotecaroom`,
      `fifotecamatch`.
- [ ] T0.3 Decide §15 Q4 (`feat/manual-add`) if it should survive.

**Phase 1 — Schema + insert sites + seed + tests (one PR)**

- [x] T1.1 `FifaEdition`, `FifaEditionPublic` (A2); league/team/room/match
      fields, relationships, `__table_args__` (A3–A6).
- [x] T1.2 Migration `f1a2b3c4d5e6` exactly as Part B (upgrade + guarded
      downgrade).
- [x] T1.3 `backend/scripts/verify_editions.sql` (Part B).
- [x] T1.4 `app/services/edition_service.py` (`resolve_current_edition`,
      `get_edition_by_code`).
- [x] T1.5 Insert sites (C0): `rooms.py:94`, `game_service.py:315`,
      `manual_matches.py:502`.
- [x] T1.6 `seed_fifa_data` edition-scoped signature (C6) + `parse_csv` header
      aliases for the new columns (E5); `init_db` per C6.
- [x] T1.7 Test fixture + constructor sweep (Part H).
- [x] T1.8 Tests: schema, startup seed.
- [ ] T1.9 Rehearse the migration on the restored dump; run
      `verify_editions.sql`; play a full match on dev.

**Phase 2 — Read paths**

- [x] T2.1 `editions.py` route + registration.
- [x] T2.2 `/leagues` current-edition + `spin_eligible`; `/teams` F7 rule.
- [ ] T2.3 Regenerate client; game reel uses `spinEligible`; dialog labels
      with country.
- [x] T2.4 API tests incl. F7 regression.

**Phase 3 — Spin scoping**

- [x] T3.1 `SpinService._edition_of` + filters at 85 / 369 / 468 (C1, D9
      comments).
- [x] T3.2 Spin isolation + D9 tests.

**Phase 4 — Display + guard**

- [x] T4.1 Room public schemas + WS snapshot edition fields.
- [x] T4.2 `FifotecaMatchHistoryPublic` / `FifotecaMatchDetail` edition fields.
- [x] T4.3 Manual match cross-edition guard (create + approval).
- [ ] T4.4 Regenerate client; lobby/game badge; history/analytics edition
      column (only when >1 edition present).
- [x] T4.5 Tests for T4.1–T4.3.

**Phase 5 — Scrape (Mac; can start any time)**

- [x] T5.1 `scripts/sofifa_scrape.py` skeleton (PEP 723 deps), persistent
      profile, CF wait, HTML cache (E1, E3).
- [x] T5.2 `--discover` → catalog JSON.
- [ ] T5.3 Author `backend/data/spin_pool_fc27.yaml` from the catalog (Part D);
      decide `International` / `Various` (sofifa id vs `source: manual`); if
      manual, author `backend/data/fc27_manual_teams.csv`.
- [x] T5.4 Pool loader + validation (shared module or duplicated small
      function; scraper has no DB access).
- [x] T5.5 Teams parser (`data-col`, hard failure on missing cells); confirm
      XPaths against a cached page.
- [x] T5.6 Validation gate (E6) incl. Real Madrid spot-check.
- [ ] T5.7 Full run → review → commit `sofifa_fc27_teams.csv`.

**Phase 6 — Ingest**

- [x] T6.1 Ingest CLI per Part F (flags, identity rules, pool enforcement, D8
      guard, transaction, `--dry-run`, summary, provenance).
- [x] T6.2 Ingest tests (Part H).
- [ ] T6.3 Production: `--dry-run`, review summary, real run.
- [ ] T6.4 `verify_editions.sql`: fc27 13/12, fc26 unchanged, invariants 0.
- [ ] T6.5 Restart backend; confirm `prestart` succeeds (C6).

**Phase 7 — Cutover**

- [ ] T7.1 Flip transaction (§10).
- [ ] T7.2 New room spins FC 27; an old FC 26 match page shows FC 26 teams and
      ratings; history shows the edition column.
- [ ] T7.3 (optional) Version watch: report when sofifa's `source_version_id`
      differs from the stored one. Report only — D8 forbids re-rating an
      edition in use.

---

## 15. Open questions (defaults apply unless the owner overrides)

**Resolved in rev 2:** ingest scope → D7 (mapped leagues only); rating updates
→ D8 (frozen once in use); superspin/parity → D9 (unchanged, edition filter
only).

1. **F2 / Pro League.** *Default:* Belgium keeps the FC 27 spin slot; Saudi is
   ingested but not spin-eligible. Alternative: both eligible (13 entries; a
   league spin can then land on either, but they no longer mix).
2. **`International` and `Various`.** *Default:* keep both spin-eligible
   (preserves today's behaviour). Alternative: replace with real top flights.
3. **Sofifa account.** *Default:* stay anonymous.
4. **`feat/manual-add`.** *Default:* leave parked (D4). Note Phase 1 now edits
   `manual_matches.py`, which widens the divergence.
