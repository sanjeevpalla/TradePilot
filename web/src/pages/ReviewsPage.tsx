import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Chip, Collapse, Paper, Stack, Table, TableBody, TableCell, TableRow, TextField,
  ToggleButton, ToggleButtonGroup, Tooltip, Typography,
} from "@mui/material";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";
import { CardStatusChip, fmtR } from "../components/CardDetail";

const LLM_TEXT: Record<string, string> = {
  ok: "LLM draft",
  unchecked: "LLM draft · reason not checked (uses a number not in the facts)",
  skipped: "win: rule-based guess only",
  off: "LLM off: rule-based guess only",
  failed: "LLM failed: rule-based guess only",
};

const label = (k: string) => k.replace(/_/g, " ");

function Facts({ facts }: { facts: Record<string, unknown> }) {
  const rows = Object.entries(facts).filter(([, v]) => v != null && v !== "");
  return (
    <Table size="small" sx={{ maxWidth: 560 }}>
      <TableBody>
        {rows.map(([k, v]) => (
          <TableRow key={k}>
            <TableCell sx={{ opacity: 0.7, py: 0.25 }}>{label(k)}</TableCell>
            <TableCell sx={{ py: 0.25, fontVariantNumeric: "tabular-nums" }}>{String(v)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function ReviewCard({ r }: { r: Schemas["ReviewOut"] }) {
  const qc = useQueryClient();
  const c = r.card;
  const [cause, setCause] = useState(r.cause ?? r.llm_cause ?? r.suggested);
  const [notes, setNotes] = useState(r.notes ?? "");
  const [open, setOpen] = useState(false);
  const save = useMutation({
    mutationFn: async () =>
      unwrap(await api.PUT("/api/v1/reviews/{card_id}", {
        params: { path: { card_id: c.id } }, body: { cause, notes: notes || null },
      })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["reviews"] }),
  });
  const draft = r.llm_cause ?? r.suggested;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <Typography variant="h6" sx={{ fontWeight: 600 }}>{c.symbol}</Typography>
        <Typography>{c.direction > 0 ? "Long" : "Short"}</Typography>
        <CardStatusChip status={c.status} reason={c.cancel_reason} />
        <Typography sx={{ fontVariantNumeric: "tabular-nums", fontWeight: 600 }}>{fmtR(r.theoretical_r)}</Typography>
        <Chip size="small" variant="outlined" label={r.kind === "loss" ? "losing card: root cause" : "winning card: light review"} />
        <Typography variant="caption" sx={{ opacity: 0.7 }}>closed {c.closed_at ? fmtIst(c.closed_at) : "–"}</Typography>
        {r.reviewed_at && <Chip size="small" color="success" label={`reviewed ${fmtIst(r.reviewed_at)}`} />}
      </Stack>
      {c.why && <Typography variant="body2" sx={{ mt: 1, opacity: 0.85 }}>{c.why}</Typography>}
      <Box sx={{ mt: 1.5 }}>
        <Typography variant="body2">
          <b>{LLM_TEXT[r.llm_status] ?? r.llm_status}:</b> {label(draft)}
          {r.llm_cause && r.llm_cause !== r.suggested && (
            <Typography component="span" variant="caption" sx={{ ml: 1, opacity: 0.7 }}>
              (rules said {label(r.suggested)})
            </Typography>
          )}
        </Typography>
        {r.llm_reason && <Typography variant="body2" sx={{ opacity: 0.85 }}>{r.llm_reason}</Typography>}
      </Box>
      <ToggleButtonGroup size="small" exclusive value={cause} onChange={(_, v) => v && setCause(v)}
        sx={{ mt: 1.5, flexWrap: "wrap" }}>
        {r.causes.map((x) => (
          <Tooltip key={x.key} title={`${x.meaning}. Feeds: ${x.feeds}`}>
            <ToggleButton value={x.key}>{label(x.key)}</ToggleButton>
          </Tooltip>
        ))}
      </ToggleButtonGroup>
      <Stack direction="row" spacing={1} sx={{ mt: 1.5, alignItems: "flex-start" }}>
        <TextField size="small" fullWidth multiline maxRows={4} placeholder="Notes (optional)" value={notes}
          onChange={(e) => setNotes(e.target.value)} />
        <Button variant="contained" onClick={() => save.mutate()} disabled={save.isPending}>
          {r.reviewed_at ? "Update" : "Confirm"}
        </Button>
      </Stack>
      {save.error && <Alert severity="error" sx={{ mt: 1 }}>{save.error.message}</Alert>}
      <Button size="small" sx={{ mt: 1 }} onClick={() => setOpen(!open)}>{open ? "Hide facts" : "Show facts"}</Button>
      <Collapse in={open} unmountOnExit><Facts facts={r.facts as Record<string, unknown>} /></Collapse>
    </Paper>
  );
}

function Summary() {
  const q = useQuery({
    queryKey: ["reviews", "summary"],
    queryFn: async () => unwrap(await api.GET("/api/v1/reviews/summary")),
  });
  if (!q.data) return null;
  const s = q.data;
  const chips = (kind: "loss" | "win") =>
    s.causes[kind].filter((c) => s[kind][c.key]).map((c) => (
      <Tooltip key={c.key} title={`Feeds: ${c.feeds}`}>
        <Chip size="small" label={`${label(c.key)} ${s[kind][c.key]}`} />
      </Tooltip>
    ));
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
        Confirmed causes, {s.start} to {s.end} · {s.pending} waiting
      </Typography>
      <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1, flexWrap: "wrap", alignItems: "center" }}>
        <Typography variant="body2" sx={{ opacity: 0.7 }}>Losses:</Typography>
        {chips("loss").length ? chips("loss") : <Typography variant="body2">none yet</Typography>}
      </Stack>
      <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1, flexWrap: "wrap", alignItems: "center" }}>
        <Typography variant="body2" sx={{ opacity: 0.7 }}>Wins:</Typography>
        {chips("win").length ? chips("win") : <Typography variant="body2">none yet</Typography>}
      </Stack>
      <Typography variant="caption" sx={{ display: "block", mt: 1, opacity: 0.7 }}>
        A losing card is not necessarily a wrong decision. Nothing changes automatically: causes feed the scheduled
        re-fits and reviews, which you approve.
      </Typography>
    </Paper>
  );
}

export function ReviewsPage() {
  const [status, setStatus] = useState<"pending" | "done">("pending");
  const q = useQuery({
    queryKey: ["reviews", status],
    queryFn: async () => unwrap(await api.GET("/api/v1/reviews", { params: { query: { status } } })),
    refetchInterval: 60_000,
  });
  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={2} sx={{ alignItems: "center" }}>
        <Typography variant="h5">Card reviews</Typography>
        <ToggleButtonGroup size="small" exclusive value={status} onChange={(_, v) => v && setStatus(v)}>
          <ToggleButton value="pending">Waiting</ToggleButton>
          <ToggleButton value="done">Reviewed</ToggleButton>
        </ToggleButtonGroup>
      </Stack>
      <Summary />
      {q.error && <Alert severity="error">{q.error.message}</Alert>}
      {q.data?.length === 0 && (
        <Typography sx={{ opacity: 0.7 }}>
          {status === "pending" ? "No reviews waiting. Each card that was entered gets one after it closes." : "No reviews yet."}
        </Typography>
      )}
      {q.data?.map((r) => <ReviewCard key={r.card.id} r={r} />)}
    </Stack>
  );
}
