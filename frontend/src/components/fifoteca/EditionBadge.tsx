import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"

interface EditionBadgeProps {
  /** Rendered label — usually the full edition name. Hidden when empty. */
  name?: string | null
  className?: string
}

/** Badge showing which edition (EA Sports FC 26 / 27) a room or row belongs to. */
export function EditionBadge({ name, className }: EditionBadgeProps) {
  if (!name) return null
  return (
    <Badge variant="outline" className={cn("text-xs font-medium", className)}>
      {name}
    </Badge>
  )
}
