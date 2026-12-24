import { describe, expect, it } from "vitest"

import {
  editionDisplayName,
  editionShortLabel,
  editionShortLabelForRow,
  editionsWithData,
  type FifotecaEdition,
  filterRowsByEdition,
  isCurrentEdition,
  resolveEditionByFilter,
  rowMatchesEdition,
  rowsHaveEditionInfo,
} from "@/lib/editions"

const FC26: FifotecaEdition = {
  id: "e26",
  code: "fc26",
  name: "EA Sports FC 26",
  season_year: 2026,
  is_current: true,
}

const FC27: FifotecaEdition = {
  id: "e27",
  code: "fc27",
  name: "EA Sports FC 27",
  season_year: 2027,
  is_current: false,
}

describe("edition labels", () => {
  it("derives short chip labels from codes", () => {
    expect(editionShortLabel(FC26)).toBe("FC 26")
    expect(editionShortLabel(FC27)).toBe("FC 27")
  })

  it("falls back to stripping EA Sports from the name", () => {
    expect(
      editionShortLabel({
        id: "x",
        code: "",
        name: "EA Sports FC 28",
        season_year: 2028,
      }),
    ).toBe("FC 28")
  })
})

describe("isCurrentEdition", () => {
  it("reads is_current and tolerates the is_active alias", () => {
    expect(isCurrentEdition(FC26)).toBe(true)
    expect(isCurrentEdition(FC27)).toBe(false)
    expect(
      isCurrentEdition({
        id: "x",
        code: "fc27",
        name: "EA Sports FC 27",
        season_year: 2027,
        is_active: true,
      }),
    ).toBe(true)
  })
})

describe("edition filtering", () => {
  const rows = [
    { id: "a", edition_id: "e26", edition_code: "fc26" },
    { id: "b", edition_id: "e27", edition_code: "fc27" },
  ]

  it("filters rows by edition", () => {
    expect(filterRowsByEdition(rows, FC26).map((r) => r.id)).toEqual(["a"])
    expect(filterRowsByEdition(rows, FC27).map((r) => r.id)).toEqual(["b"])
    expect(filterRowsByEdition(rows, null).map((r) => r.id)).toEqual(["a", "b"])
  })

  it("keeps legacy rows without edition information", () => {
    expect(rowMatchesEdition({ id: "legacy" }, FC26)).toBe(true)
  })

  it("detects whether rows carry edition info", () => {
    expect(rowsHaveEditionInfo(rows)).toBe(true)
    expect(rowsHaveEditionInfo([{ id: "legacy" }])).toBe(false)
  })

  it("resolves filter values to editions", () => {
    expect(resolveEditionByFilter([FC27, FC26], "all")).toBeNull()
    expect(resolveEditionByFilter([FC27, FC26], "fc27")).toBe(FC27)
    expect(resolveEditionByFilter([FC27, FC26], "nope")).toBeNull()
  })
})

describe("edition display names", () => {
  it("prefers the row's own edition fields", () => {
    expect(
      editionDisplayName({ edition_name: "EA Sports FC 27" }, [FC26]),
    ).toBe("EA Sports FC 27")
    expect(editionDisplayName({ edition_id: "e26" }, [FC26, FC27])).toBe(
      "EA Sports FC 26",
    )
    expect(editionDisplayName({ edition_code: "fc26" }, [FC26])).toBe(
      "EA Sports FC 26",
    )
    expect(editionDisplayName({}, [FC26])).toBeNull()
  })

  it("short labels resolve through the edition list", () => {
    expect(editionShortLabelForRow({ edition_id: "e27" }, [FC26, FC27])).toBe(
      "FC 27",
    )
    expect(
      editionShortLabelForRow({ edition_code: "fc26" }, [FC26, FC27]),
    ).toBe("FC 26")
    expect(editionShortLabelForRow({}, [FC26])).toBeNull()
  })
})

describe("editionsWithData", () => {
  it("drops editions that report zero reference data", () => {
    const empty: FifotecaEdition = {
      id: "e27",
      code: "fc27",
      name: "EA Sports FC 27",
      season_year: 2027,
      league_count: 0,
      team_count: 0,
    }
    const populated: FifotecaEdition = {
      ...FC26,
      league_count: 12,
      team_count: 273,
    }
    expect(editionsWithData([empty, populated])).toEqual([populated])
  })

  it("keeps editions whose counts are unknown (older backend)", () => {
    expect(editionsWithData([FC26, FC27])).toEqual([FC26, FC27])
  })
})
