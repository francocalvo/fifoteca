-- PLAN Part B — edition invariants. Run before and after every phase that
-- touches reference data:
--   psql "$DATABASE_URL" -f backend/scripts/verify_editions.sql

-- 1. Per-edition counts. Subqueries, not joins: joins fan out and inflate
--    counts (PLAN RV6).
SELECT
    e.code,
    e.is_current,
    (
        SELECT count(*) FROM fifaleague AS l
        WHERE l.edition_id = e.id
    ) AS leagues,
    (
        SELECT count(*) FROM fifaleague AS l
        WHERE l.edition_id = e.id AND l.is_spin_eligible
    ) AS spin_leagues,
    (
        SELECT count(*) FROM fifateam AS t
        WHERE t.edition_id = e.id
    ) AS teams,
    (
        SELECT count(*) FROM fifotecaroom AS r
        WHERE r.edition_id = e.id
    ) AS rooms,
    (
        SELECT count(*) FROM fifotecamatch AS m
        WHERE m.edition_id = e.id)
        AS matches
FROM fifaedition AS e
ORDER BY e.sort_order;

-- 2. Team/league edition consistency (PLAN A4 invariant). Expect 0.
SELECT count(*) AS teams_with_mismatched_league_edition
FROM fifateam AS t
INNER JOIN fifaleague AS l ON t.league_id = l.id
WHERE t.edition_id <> l.edition_id;

-- 3. Match edition matches its teams. Expect 0.
SELECT count(*) AS matches_with_mismatched_team_edition
FROM fifotecamatch AS m
INNER JOIN fifateam AS t1 ON m.player1_team_id = t1.id
INNER JOIN fifateam AS t2 ON m.player2_team_id = t2.id
WHERE m.edition_id <> t1.edition_id OR m.edition_id <> t2.edition_id;

-- 4. Rating-scale invariant (PLAN F1). Expect 0.
SELECT count(*) AS teams_where_overall_is_not_the_sum
FROM fifateam
WHERE overall_rating <> attack_rating + midfield_rating + defense_rating;

-- 5. Exactly one current edition. Expect 1.
SELECT count(*) AS current_editions FROM fifaedition
WHERE is_current;
