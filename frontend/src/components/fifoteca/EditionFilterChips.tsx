import { Button } from "@/components/ui/button"
import {
  type EditionFilterValue,
  editionShortLabel,
  type FifotecaEdition,
} from "@/lib/editions"

interface EditionFilterChipsProps {
  editions: FifotecaEdition[]
  value: EditionFilterValue
  onChange: (value: EditionFilterValue) => void
}

/**
 * `All time | FC 27 | FC 26` filter chips.
 *
 * Renders nothing when there is only one (or zero) edition: with a single
 * edition the filter would be meaningless.
 */
export function EditionFilterChips({
  editions,
  value,
  onChange,
}: EditionFilterChipsProps) {
  if (editions.length < 2) return null

  return (
    <fieldset
      className="flex flex-wrap items-center gap-2 border-0 p-0 m-0"
      aria-label="Filter by edition"
    >
      <Button
        variant={value === "all" ? "default" : "outline"}
        size="sm"
        aria-pressed={value === "all"}
        onClick={() => onChange("all")}
      >
        All time
      </Button>
      {editions.map((edition) => {
        const active = value === edition.code
        return (
          <Button
            key={edition.id}
            variant={active ? "default" : "outline"}
            size="sm"
            aria-pressed={active}
            title={edition.name}
            onClick={() => onChange(edition.code)}
          >
            {editionShortLabel(edition)}
          </Button>
        )
      })}
    </fieldset>
  )
}
