import { useQuery, useSuspenseQuery } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { BarChart3, Plus, Users } from "lucide-react"
import { Suspense, useEffect, useMemo, useState } from "react"

import { FifotecaService } from "@/client"
import {
  AnalyticsMatchHistory,
  EditionFilterChips,
  H2HSummary,
  ManualMatchDialog,
  OpponentSelector,
  PendingRequestsCard,
  SpreadAnalytics,
} from "@/components/fifoteca"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { useEditionFilter } from "@/hooks/useEditions"
import useFifotecaPlayer from "@/hooks/useFifotecaPlayer"
import {
  computeH2H,
  computeSpreadBuckets,
  computeSpreadPoints,
  filterByOpponent,
} from "@/lib/analytics"
import {
  type FifotecaEdition,
  fetchMatches,
  filterRowsByEdition,
} from "@/lib/editions"

export const Route = createFileRoute("/_layout/fifoteca/analytics")({
  component: AnalyticsPage,
  head: () => ({
    meta: [
      {
        title: "Analytics - Fifoteca",
      },
    ],
  }),
})

function getMatchesQueryOptions(editionId?: string | null) {
  return {
    queryFn: () => fetchMatches(editionId),
    queryKey: ["fifoteca", "matches", editionId ?? "all"],
  }
}

function getPlayersQueryOptions() {
  return {
    queryFn: () => FifotecaService.listPlayers(),
    queryKey: ["fifoteca", "players"],
  }
}

function AnalyticsSkeleton() {
  return (
    <div className="space-y-6">
      <Skeleton className="h-[200px] w-full rounded-lg" />
      <Skeleton className="h-[300px] w-full rounded-lg" />
      <Skeleton className="h-[300px] w-full rounded-lg" />
    </div>
  )
}

function AnalyticsContent({
  opponentId,
  selectedEdition,
  editions,
}: {
  opponentId: string
  selectedEdition: FifotecaEdition | null
  editions: FifotecaEdition[]
}) {
  const { data: matches } = useSuspenseQuery(
    getMatchesQueryOptions(selectedEdition?.id),
  )
  const { data: players } = useSuspenseQuery(getPlayersQueryOptions())

  const opponentName = useMemo(
    () => players.find((p) => p.id === opponentId)?.display_name ?? "Opponent",
    [players, opponentId],
  )

  const filteredMatches = useMemo(
    () =>
      filterByOpponent(
        filterRowsByEdition(matches.data, selectedEdition),
        opponentId,
      ),
    [matches.data, opponentId, selectedEdition],
  )

  const h2hStats = useMemo(() => computeH2H(filteredMatches), [filteredMatches])

  const spreadBuckets = useMemo(
    () => computeSpreadBuckets(filteredMatches),
    [filteredMatches],
  )

  const spreadPoints = useMemo(
    () => computeSpreadPoints(filteredMatches),
    [filteredMatches],
  )

  if (filteredMatches.length === 0) {
    return (
      <Card>
        <CardContent className="flex flex-col items-center justify-center py-12">
          <div className="rounded-full bg-muted p-4 mb-4">
            <Users className="h-8 w-8 text-muted-foreground" />
          </div>
          <h3 className="text-lg font-semibold">No matches yet</h3>
          <p className="text-muted-foreground">
            No matches played against {opponentName}
            {selectedEdition ? ` on ${selectedEdition.name}` : ""} yet.
          </p>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="space-y-6">
      <H2HSummary stats={h2hStats} opponentName={opponentName} />
      <AnalyticsMatchHistory
        matches={filteredMatches}
        editions={editions}
        showEditionColumn={!selectedEdition}
      />
      <SpreadAnalytics buckets={spreadBuckets} points={spreadPoints} />
    </div>
  )
}

function AnalyticsPage() {
  const { player } = useFifotecaPlayer()
  const { editions, selected, setSelected, selectedEdition, showChips } =
    useEditionFilter()
  const { data: players } = useQuery(getPlayersQueryOptions())
  const [selectedOpponentId, setSelectedOpponentId] = useState<
    string | undefined
  >(undefined)
  const [showManualMatchDialog, setShowManualMatchDialog] = useState(false)

  const opponents = useMemo(
    () => players?.filter((p) => p.id !== player?.id) ?? [],
    [players, player],
  )

  const selectedOpponent = useMemo(
    () => opponents.find((p) => p.id === selectedOpponentId),
    [opponents, selectedOpponentId],
  )

  useEffect(() => {
    if (!selectedOpponentId && opponents.length > 0) {
      setSelectedOpponentId(opponents[0].id)
    }
  }, [opponents, selectedOpponentId])

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <BarChart3 className="h-6 w-6" />
            Analytics
          </h1>
          <p className="text-muted-foreground">
            {selected === "all"
              ? "Select an opponent to view head-to-head statistics"
              : `Head-to-head on ${selectedEdition?.name ?? selected}`}
          </p>
        </div>
        {showChips && (
          <EditionFilterChips
            editions={editions}
            value={selected}
            onChange={setSelected}
          />
        )}
      </div>

      {/* Pending Requests Card */}
      <PendingRequestsCard />

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-4">
            <OpponentSelector
              value={selectedOpponentId}
              onChange={setSelectedOpponentId}
            />
            {selectedOpponentId && (
              <Button onClick={() => setShowManualMatchDialog(true)}>
                <Plus className="h-4 w-4 mr-1" />
                Add Match
              </Button>
            )}
          </div>
        </CardHeader>
      </Card>

      {selectedOpponentId ? (
        <Suspense
          key={`${selectedOpponentId}:${selectedEdition?.id ?? "all"}`}
          fallback={<AnalyticsSkeleton />}
        >
          <AnalyticsContent
            opponentId={selectedOpponentId}
            selectedEdition={selectedEdition}
            editions={editions}
          />
        </Suspense>
      ) : (
        <Card>
          <CardContent className="flex flex-col items-center justify-center py-12">
            <div className="rounded-full bg-muted p-4 mb-4">
              <Users className="h-8 w-8 text-muted-foreground" />
            </div>
            <h3 className="text-lg font-semibold">Select an opponent</h3>
            <p className="text-muted-foreground">
              Choose an opponent to view head-to-head statistics, match history,
              and spread analytics.
            </p>
          </CardContent>
        </Card>
      )}

      {/* Manual Match Dialog */}
      {selectedOpponentId && selectedOpponent && (
        <ManualMatchDialog
          open={showManualMatchDialog}
          onOpenChange={setShowManualMatchDialog}
          opponentId={selectedOpponentId}
          opponentName={selectedOpponent.display_name}
        />
      )}
    </div>
  )
}
