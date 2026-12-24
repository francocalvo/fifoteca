/**
 * Editions (EA Sports FC 26 / FC 27) client helpers.
 *
 * The generated OpenAPI client in `src/client` predates the multi-edition
 * backend work, so the handful of calls that carry an edition live here as
 * thin wrappers over the generated `request` transport. Every wrapper degrades
 * gracefully when the backend does not implement the parameter yet:
 *
 * - `fetchEditions()` returns `[]` when `GET /fifoteca/editions` is missing,
 *   which hides the edition filter chips entirely.
 * - `edition_id` / `edition_code` query params are ignored by FastAPI routes
 *   that do not declare them, so sending them is backwards compatible.
 *
 * Once the client is regenerated (`scripts/generate-client.sh`) these wrappers
 * can be swapped for the generated `FifotecaService` methods without touching
 * the call sites.
 */

import type {
  FifaLeaguePublic,
  FifaTeamPublic,
  FifotecaMatchHistoryPublic,
  FifotecaRoomPublic,
  MatchesPublic,
} from "@/client"
import { OpenAPI } from "@/client"
import { request } from "@/client/core/request"

const FIFOTECA_API = "/api/v1/fifoteca"

export interface FifotecaEdition {
  id: string
  code: string
  name: string
  season_year: number
  /** Backend uses `is_current`; the design doc calls it `is_active`. */
  is_current?: boolean
  is_active?: boolean
  sort_order?: number
  league_count?: number
  team_count?: number
}

/** Edition fields the backend may attach to any edition-scoped row. */
export interface EditionFields {
  edition_id?: string | null
  edition_code?: string | null
  edition_name?: string | null
}

export type LeagueWithEdition = FifaLeaguePublic & EditionFields
export type TeamWithEdition = FifaTeamPublic & EditionFields
export type MatchWithEdition = FifotecaMatchHistoryPublic & EditionFields
export type RoomWithEdition = FifotecaRoomPublic & EditionFields

/** `"all"` means no edition filter (all-time). Otherwise the edition code. */
export type EditionFilterValue = "all" | string

export function isCurrentEdition(edition: FifotecaEdition): boolean {
  return Boolean(edition.is_current ?? edition.is_active)
}

/**
 * Editions that actually hold reference data (or, when the backend does not
 * report counts, every edition).
 *
 * Design §6: the filter chips only render when **more than one edition has
 * data** — a freshly migrated FC 27 with zero leagues must not produce a chip
 * that can only ever show an empty list. The same guard keeps empty editions
 * out of the room-creation and manual-match pickers (a room there could never
 * spin a league).
 */
export function editionsWithData(
  editions: FifotecaEdition[],
): FifotecaEdition[] {
  return editions.filter((edition) => {
    if (edition.league_count != null && edition.league_count <= 0) return false
    if (edition.team_count != null && edition.team_count <= 0) return false
    return true
  })
}

/** Short chip label: `fc27` → `FC 27`, `"EA Sports FC 27"` → `FC 27`. */
export function editionShortLabel(edition: FifotecaEdition): string {
  const code = edition.code?.trim()
  if (code) {
    const parsed = /^([a-z]+)(\d+)$/i.exec(code)
    if (parsed) return `${parsed[1].toUpperCase()} ${parsed[2]}`
    return code.toUpperCase()
  }
  return edition.name.replace(/^EA Sports\s+/i, "")
}

function sortEditions(editions: FifotecaEdition[]): FifotecaEdition[] {
  return [...editions].sort((a, b) => {
    const bySeason = (b.season_year ?? 0) - (a.season_year ?? 0)
    if (bySeason !== 0) return bySeason
    const byOrder = (b.sort_order ?? 0) - (a.sort_order ?? 0)
    if (byOrder !== 0) return byOrder
    return a.code.localeCompare(b.code)
  })
}

/**
 * Fetch the available editions. Returns `[]` when the endpoint is not
 * deployed yet (another workstream owns the backend routes).
 */
export async function fetchEditions(): Promise<FifotecaEdition[]> {
  // The backend declares the route as `/editions/`; try that first and keep
  // the no-slash form as a fallback for a backend that declares it bare.
  for (const url of [`${FIFOTECA_API}/editions/`, `${FIFOTECA_API}/editions`]) {
    try {
      const editions = await request<FifotecaEdition[]>(OpenAPI, {
        method: "GET",
        url,
      })
      if (!Array.isArray(editions)) return []
      return sortEditions(editions)
    } catch {
      // try next candidate
    }
  }
  return []
}

/** Matches, optionally scoped by edition id on the server. */
export async function fetchMatches(
  editionId?: string | null,
): Promise<MatchesPublic> {
  const response = await request<MatchesPublic>(OpenAPI, {
    method: "GET",
    url: `${FIFOTECA_API}/matches`,
    query: editionId ? { edition_id: editionId } : undefined,
  })
  return {
    data: (response?.data ?? []) as MatchWithEdition[],
    count: response?.count ?? response?.data?.length ?? 0,
  }
}

/** Leagues, optionally scoped by edition id. */
export async function fetchLeagues(
  editionId?: string | null,
): Promise<LeagueWithEdition[]> {
  return request<LeagueWithEdition[]>(OpenAPI, {
    method: "GET",
    url: `${FIFOTECA_API}/leagues/`,
    query: editionId ? { edition_id: editionId } : undefined,
  })
}

/** Teams, optionally scoped by league and/or edition id. */
export async function fetchTeams(params: {
  leagueId?: string | null
  editionId?: string | null
}): Promise<TeamWithEdition[]> {
  return request<TeamWithEdition[]>(OpenAPI, {
    method: "GET",
    url: `${FIFOTECA_API}/teams/`,
    query: {
      league_id: params.leagueId ?? undefined,
      edition_id: params.editionId ?? undefined,
    },
  })
}

/**
 * Create a room, optionally pinning it to an edition. `edition_code` is a
 * no-op query param on backends that do not accept it yet (they fall back to
 * the current edition).
 */
export async function createRoom(params: {
  ruleset?: string
  editionCode?: string | null
}): Promise<RoomWithEdition> {
  return request<RoomWithEdition>(OpenAPI, {
    method: "POST",
    url: `${FIFOTECA_API}/rooms`,
    query: {
      ruleset: params.ruleset ?? "homebrew",
      edition_code: params.editionCode ?? undefined,
    },
  })
}

/**
 * Does a row belong to the given edition?
 *
 * When the row carries no edition information at all we cannot discriminate
 * client-side and assume it does (trust the server-side filter / legacy data).
 */
function editionFieldsOf(row: unknown): EditionFields {
  return (row ?? {}) as EditionFields
}

export function rowMatchesEdition(
  row: unknown,
  edition: FifotecaEdition | null | undefined,
): boolean {
  if (!edition) return true
  const fields = editionFieldsOf(row)
  if (fields.edition_id) return fields.edition_id === edition.id
  if (fields.edition_code) {
    return fields.edition_code.toLowerCase() === edition.code.toLowerCase()
  }
  if (fields.edition_name) return fields.edition_name === edition.name
  return true
}

export function filterRowsByEdition<T>(
  rows: T[],
  edition: FifotecaEdition | null | undefined,
): T[] {
  if (!edition) return rows
  return rows.filter((row) => rowMatchesEdition(row, edition))
}

/** True when at least one row carries edition information. */
export function rowsHaveEditionInfo(rows: unknown[]): boolean {
  return rows.some((row) => {
    const fields = editionFieldsOf(row)
    return Boolean(
      fields.edition_id || fields.edition_code || fields.edition_name,
    )
  })
}

/** Human-readable edition name for a row, falling back to the edition list. */
export function editionDisplayName(
  row: unknown,
  editions: FifotecaEdition[],
): string | null {
  const fields = editionFieldsOf(row)
  if (fields.edition_name) return fields.edition_name
  if (fields.edition_code) {
    const match = editions.find(
      (e) => e.code.toLowerCase() === fields.edition_code?.toLowerCase(),
    )
    return match?.name ?? fields.edition_code.toUpperCase()
  }
  if (fields.edition_id) {
    return editions.find((e) => e.id === fields.edition_id)?.name ?? null
  }
  return null
}

/** Short label for a row's edition (e.g. `FC 27`). */
export function editionShortLabelForRow(
  row: unknown,
  editions: FifotecaEdition[],
): string | null {
  const fields = editionFieldsOf(row)
  const byId = fields.edition_id
    ? editions.find((e) => e.id === fields.edition_id)
    : undefined
  if (byId) return editionShortLabel(byId)
  const byCode = fields.edition_code
    ? editions.find(
        (e) => e.code.toLowerCase() === fields.edition_code?.toLowerCase(),
      )
    : undefined
  if (byCode) return editionShortLabel(byCode)
  if (fields.edition_code) return fields.edition_code.toUpperCase()
  if (fields.edition_name) {
    return fields.edition_name.replace(/^EA Sports\s+/i, "")
  }
  return null
}

/** Resolve a filter value (`"all"` or an edition code) to an edition. */
export function resolveEditionByFilter(
  editions: FifotecaEdition[],
  filter: EditionFilterValue,
): FifotecaEdition | null {
  if (filter === "all") return null
  return (
    editions.find((e) => e.code === filter) ??
    editions.find((e) => e.code.toLowerCase() === filter.toLowerCase()) ??
    null
  )
}
