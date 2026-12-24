import { useQuery } from "@tanstack/react-query"
import { useEffect, useMemo, useState } from "react"

import {
  type EditionFilterValue,
  editionsWithData,
  type FifotecaEdition,
  fetchEditions,
  isCurrentEdition,
  resolveEditionByFilter,
} from "@/lib/editions"

export const EDITIONS_QUERY_KEY = ["fifoteca", "editions"] as const

/**
 * Available editions from the backend. `editions` stays empty when the
 * `/fifoteca/editions` endpoint is not available yet, which cleanly disables
 * every edition-aware affordance.
 */
export function useEditions() {
  const {
    data: editions = [],
    isLoading,
    isError,
  } = useQuery({
    queryKey: EDITIONS_QUERY_KEY,
    queryFn: fetchEditions,
    staleTime: 5 * 60 * 1000,
  })

  const currentEdition: FifotecaEdition | null = useMemo(
    () => editions.find(isCurrentEdition) ?? editions[0] ?? null,
    [editions],
  )

  return { editions, currentEdition, isLoading, isError }
}

/**
 * Edition filter state for History/Analytics views.
 *
 * Defaults to `"all"` (all-time, preserves current behavior). Chips should
 * only be rendered when `editions.length > 1`.
 */
export function useEditionFilter() {
  const { editions, currentEdition, isLoading } = useEditions()
  const [selected, setSelected] = useState<EditionFilterValue>("all")

  // Only editions with data are offered as filter chips (design §6).
  const chipEditions = useMemo(() => editionsWithData(editions), [editions])

  const selectedEdition = useMemo(
    () => resolveEditionByFilter(editions, selected),
    [editions, selected],
  )

  // If the selected edition disappears (endpoint returned fewer editions),
  // fall back to all-time instead of showing a phantom filter.
  useEffect(() => {
    if (selected === "all") return
    if (!editions.some((e) => e.code === selected)) {
      setSelected("all")
    }
  }, [editions, selected])

  return {
    editions: chipEditions,
    currentEdition,
    selected,
    setSelected,
    selectedEdition,
    isLoading,
    showChips: chipEditions.length > 1,
  }
}

/**
 * Local edition selection defaulted to the backend's current edition
 * (used by room creation and the manual-match dialog).
 */
export function useSelectedEdition() {
  const { editions, currentEdition, isLoading } = useEditions()
  const [selectedCode, setSelectedCode] = useState<string | null>(null)

  // An edition with no reference data cannot host a room or a manual match
  // (spins would find no leagues), so it is not offered as a choice.
  const selectableEditions = useMemo(
    () => editionsWithData(editions),
    [editions],
  )

  useEffect(() => {
    if (selectedCode) return
    if (currentEdition) setSelectedCode(currentEdition.code)
  }, [currentEdition, selectedCode])

  const selectedEdition = useMemo(() => {
    const byCode = selectableEditions.find((e) => e.code === selectedCode)
    if (byCode) return byCode
    const currentSelectable = selectableEditions.find(
      (e) => e.id === currentEdition?.id,
    )
    return currentSelectable ?? selectableEditions[0] ?? currentEdition ?? null
  }, [selectableEditions, selectedCode, currentEdition])

  return {
    editions: selectableEditions,
    currentEdition,
    selectedEdition,
    setSelectedCode,
    isLoading,
  }
}
