import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Loader2 } from "lucide-react"
import { useCallback, useEffect, useMemo, useState } from "react"
import { toast } from "sonner"

import { FifotecaService } from "@/client"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { useSelectedEdition } from "@/hooks/useEditions"
import { fetchLeagues, fetchTeams, filterRowsByEdition } from "@/lib/editions"

interface ManualMatchDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  opponentId: string
  opponentName: string
}

export function ManualMatchDialog({
  open,
  onOpenChange,
  opponentId,
  opponentName,
}: ManualMatchDialogProps) {
  const queryClient = useQueryClient()
  const { editions, selectedEdition, setSelectedCode } = useSelectedEdition()

  const [myLeagueId, setMyLeagueId] = useState<string>("")
  const [opponentLeagueId, setOpponentLeagueId] = useState<string>("")
  const [myTeamId, setMyTeamId] = useState<string>("")
  const [opponentTeamId, setOpponentTeamId] = useState<string>("")
  const [myScore, setMyScore] = useState<string>("")
  const [opponentScore, setOpponentScore] = useState<string>("")
  const [playedAt, setPlayedAt] = useState<string>("")

  // Reset form when dialog closes
  useEffect(() => {
    if (!open) {
      setMyLeagueId("")
      setOpponentLeagueId("")
      setMyTeamId("")
      setOpponentTeamId("")
      setMyScore("")
      setOpponentScore("")
      setPlayedAt("")
    }
  }, [open])

  // Edition selector — defaults to the backend's current edition. Scopes the
  // league/team pickers so only that edition's reference data is offered.
  const editionId = selectedEdition?.id ?? null

  // Fetch leagues for the selected edition
  const { data: leagues } = useQuery({
    queryKey: ["fifoteca", "leagues", editionId ?? "all"],
    queryFn: () => fetchLeagues(editionId),
    enabled: open,
  })

  const editionLeagues = useMemo(
    () => filterRowsByEdition(leagues ?? [], selectedEdition),
    [leagues, selectedEdition],
  )

  // Fetch teams for my league
  const { data: myTeams } = useQuery({
    queryKey: ["fifoteca", "teams", myLeagueId, editionId ?? "all"],
    queryFn: () =>
      fetchTeams({
        leagueId: myLeagueId || undefined,
        editionId,
      }),
    enabled: open && !!myLeagueId,
  })

  // Fetch teams for opponent league
  const { data: opponentTeams } = useQuery({
    queryKey: ["fifoteca", "teams", opponentLeagueId, editionId ?? "all"],
    queryFn: () =>
      fetchTeams({
        leagueId: opponentLeagueId || undefined,
        editionId,
      }),
    enabled: open && !!opponentLeagueId,
  })

  const myEditionTeams = useMemo(
    () => filterRowsByEdition(myTeams ?? [], selectedEdition),
    [myTeams, selectedEdition],
  )
  const opponentEditionTeams = useMemo(
    () => filterRowsByEdition(opponentTeams ?? [], selectedEdition),
    [opponentTeams, selectedEdition],
  )

  const handleEditionChange = useCallback(
    (code: string) => {
      setSelectedCode(code)
      setMyLeagueId("")
      setOpponentLeagueId("")
      setMyTeamId("")
      setOpponentTeamId("")
    },
    [setSelectedCode],
  )

  // Get selected team objects
  const myTeam = useMemo(
    () => myTeams?.find((t) => t.id === myTeamId),
    [myTeams, myTeamId],
  )
  const opponentTeam = useMemo(
    () => opponentTeams?.find((t) => t.id === opponentTeamId),
    [opponentTeams, opponentTeamId],
  )

  // Calculate rating difference
  const ratingDifference = useMemo(() => {
    if (!myTeam || !opponentTeam) return null
    return Math.abs(myTeam.overall_rating - opponentTeam.overall_rating)
  }, [myTeam, opponentTeam])

  // Mutation for creating request
  const createMutation = useMutation({
    mutationFn: () =>
      FifotecaService.createManualMatchRequest({
        requestBody: {
          opponent_id: opponentId,
          my_team_id: myTeamId,
          opponent_team_id: opponentTeamId,
          my_score: parseInt(myScore, 10),
          opponent_score: parseInt(opponentScore, 10),
          played_at: playedAt
            ? new Date(`${playedAt}T12:00:00`).toISOString()
            : null,
        },
      }),
    onSuccess: () => {
      toast.success("Manual match request sent", {
        description: `Waiting for ${opponentName} to accept.`,
      })
      queryClient.invalidateQueries({
        queryKey: ["fifoteca", "manual-match-requests"],
      })
      onOpenChange(false)
    },
    onError: (error: Error) => {
      toast.error("Failed to create request", {
        description: error.message,
      })
    },
  })

  const handleSubmit = useCallback(() => {
    if (
      !myTeamId ||
      !opponentTeamId ||
      myScore === "" ||
      opponentScore === ""
    ) {
      toast.error("Please fill in all fields")
      return
    }
    createMutation.mutate()
  }, [myTeamId, opponentTeamId, myScore, opponentScore, createMutation])

  const isValid =
    myTeamId &&
    opponentTeamId &&
    myScore !== "" &&
    opponentScore !== "" &&
    parseInt(myScore, 10) >= 0 &&
    parseInt(opponentScore, 10) >= 0

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[500px]">
        <DialogHeader>
          <DialogTitle>Add Manual Match</DialogTitle>
          <DialogDescription>
            Create a match record against {opponentName}. They will need to
            accept before it&apos;s added.
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-4 py-4">
          {/* Edition */}
          {editions.length > 0 && (
            <div className="grid gap-2">
              <Label>Edition</Label>
              <Select
                value={selectedEdition?.code ?? ""}
                onValueChange={handleEditionChange}
              >
                <SelectTrigger>
                  <SelectValue placeholder="Select an edition" />
                </SelectTrigger>
                <SelectContent>
                  {editions.map((edition) => (
                    <SelectItem key={edition.id} value={edition.code}>
                      {edition.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}

          {/* Date */}
          <div className="grid gap-2">
            <Label htmlFor="playedAt">Date Played</Label>
            <Input
              id="playedAt"
              type="date"
              value={playedAt}
              onChange={(e) => setPlayedAt(e.target.value)}
            />
          </div>

          {/* Your League + Team */}
          <div className="grid gap-2">
            <Label>Your League</Label>
            <Select
              value={myLeagueId}
              onValueChange={(val) => {
                setMyLeagueId(val)
                setMyTeamId("")
              }}
            >
              <SelectTrigger>
                <SelectValue placeholder="Select a league" />
              </SelectTrigger>
              <SelectContent>
                {editionLeagues.map((league) => (
                  <SelectItem key={league.id} value={league.id}>
                    {league.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {myLeagueId && (
            <div className="grid gap-2">
              <Label>Your Team</Label>
              <Select value={myTeamId} onValueChange={setMyTeamId}>
                <SelectTrigger>
                  <SelectValue placeholder="Select team" />
                </SelectTrigger>
                <SelectContent>
                  {myEditionTeams.map((team) => (
                    <SelectItem key={team.id} value={team.id}>
                      {team.name} ({team.overall_rating})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}

          {/* Opponent League + Team */}
          <div className="grid gap-2">
            <Label>{opponentName}&apos;s League</Label>
            <Select
              value={opponentLeagueId}
              onValueChange={(val) => {
                setOpponentLeagueId(val)
                setOpponentTeamId("")
              }}
            >
              <SelectTrigger>
                <SelectValue placeholder="Select a league" />
              </SelectTrigger>
              <SelectContent>
                {editionLeagues.map((league) => (
                  <SelectItem key={league.id} value={league.id}>
                    {league.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {opponentLeagueId && (
            <div className="grid gap-2">
              <Label>{opponentName}&apos;s Team</Label>
              <Select value={opponentTeamId} onValueChange={setOpponentTeamId}>
                <SelectTrigger>
                  <SelectValue placeholder="Select team" />
                </SelectTrigger>
                <SelectContent>
                  {opponentEditionTeams.map((team) => (
                    <SelectItem key={team.id} value={team.id}>
                      {team.name} ({team.overall_rating})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}

          {/* Rating Difference */}
          {ratingDifference !== null && (
            <div className="flex items-center justify-center p-3 bg-muted rounded-lg">
              <span className="text-sm text-muted-foreground mr-2">
                Rating Difference:
              </span>
              <span
                className={`font-semibold ${
                  ratingDifference === 0
                    ? "text-muted-foreground"
                    : ratingDifference < 5
                      ? "text-green-600"
                      : ratingDifference < 15
                        ? "text-yellow-600"
                        : "text-red-600"
                }`}
              >
                {ratingDifference}
              </span>
            </div>
          )}

          {/* Score Input */}
          {myTeamId && opponentTeamId && (
            <div className="grid grid-cols-2 gap-4">
              <div className="grid gap-2">
                <Label htmlFor="myScore">Your Score</Label>
                <Input
                  id="myScore"
                  type="number"
                  min="0"
                  value={myScore}
                  onChange={(e) => setMyScore(e.target.value)}
                  placeholder="0"
                />
              </div>

              <div className="grid gap-2">
                <Label htmlFor="opponentScore">
                  {opponentName}&apos;s Score
                </Label>
                <Input
                  id="opponentScore"
                  type="number"
                  min="0"
                  value={opponentScore}
                  onChange={(e) => setOpponentScore(e.target.value)}
                  placeholder="0"
                />
              </div>
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            onClick={handleSubmit}
            disabled={!isValid || createMutation.isPending}
          >
            {createMutation.isPending && (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            )}
            Send Request
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
