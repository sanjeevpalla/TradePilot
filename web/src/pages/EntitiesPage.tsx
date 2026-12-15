import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Button, Checkbox, Chip, FormControlLabel, Link, Paper, Stack, TextField, ToggleButton,
  ToggleButtonGroup, Typography,
} from "@mui/material";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";

type Review = Schemas["EntityReviewOut"];

const WHAT: Record<string, string> = {
  llm: "LLM link: grade C until you confirm it",
  llm_failed: "No LLM answer: not scored until you link it",
  suggest: "Alias suggested by the LLM",
};

function named(r: Review, sym: string) {
  const n = r.names[sym];
  return n ? `${sym} · ${n}` : sym;
}

function ReviewRow({ r }: { r: Review }) {
  const qc = useQueryClient();
  const pending = r.status === "pending";
  const [symbol, setSymbol] = useState<string | null>(r.symbol ?? null);
  const [alias, setAlias] = useState(r.alias ?? "");
  const [addAlias, setAddAlias] = useState(r.kind === "alias");
  const decide = useMutation({
    mutationFn: async (decision: "approve" | "reject") =>
      unwrap(await api.POST("/api/v1/entities/reviews/{review_id}", {
        params: { path: { review_id: r.id } },
        body: { decision, symbol, add_alias: addAlias, alias: alias.trim() || null },
      })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["entities"] }),
  });
  const item = r.item;
  const canApprove = r.kind === "alias" ? alias.trim().length >= 3 : !!symbol && (!addAlias || alias.trim().length >= 3);
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        {r.symbol && <Typography variant="h6" sx={{ fontWeight: 600 }}>{named(r, r.symbol)}</Typography>}
        <Chip size="small" variant="outlined" label={WHAT[r.method] ?? r.method} />
        <Typography variant="caption" sx={{ opacity: 0.7 }}>queued {fmtIst(r.created_at)}</Typography>
        {!pending && (
          <Chip size="small" color={r.status === "approved" ? "success" : "default"}
            label={`${r.status} ${fmtIst(r.decided_at)}${r.applied_at ? "" : " · applying"}`} />
        )}
      </Stack>
      {item && (
        <Typography sx={{ mt: 1 }}>
          {item.url ? <Link href={item.url} target="_blank" rel="noreferrer">{item.headline}</Link> : item.headline}
          <Typography component="span" variant="caption" sx={{ ml: 1, opacity: 0.7 }}>
            {item.publisher ?? item.source} · {fmtIst(item.published_at)}
          </Typography>
        </Typography>
      )}
      {pending && r.method === "llm_failed" && (
        <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1, flexWrap: "wrap", alignItems: "center" }}>
          <Typography variant="body2" sx={{ opacity: 0.7 }}>About:</Typography>
          <ToggleButtonGroup size="small" exclusive value={symbol} onChange={(_, v) => setSymbol(v)} sx={{ flexWrap: "wrap" }}>
            {r.candidates.map((c) => <ToggleButton key={c} value={c}>{named(r, c)}</ToggleButton>)}
          </ToggleButtonGroup>
        </Stack>
      )}
      {pending ? (
        <Stack direction="row" spacing={1} sx={{ mt: 1.5, alignItems: "center", flexWrap: "wrap" }} useFlexGap>
          {r.kind === "link" && (
            <FormControlLabel label="also add an alias" control={
              <Checkbox size="small" checked={addAlias} onChange={(e) => setAddAlias(e.target.checked)} />} />
          )}
          {(r.kind === "alias" || addAlias) && (
            <TextField size="small" label="Alias" value={alias} onChange={(e) => setAlias(e.target.value)}
              sx={{ minWidth: 260 }} />
          )}
          <Button variant="contained" disabled={!canApprove || decide.isPending} onClick={() => decide.mutate("approve")}>
            {r.kind === "alias" ? "Approve alias" : "Confirm link"}
          </Button>
          <Button variant="outlined" color="inherit" disabled={decide.isPending} onClick={() => decide.mutate("reject")}>
            Reject
          </Button>
        </Stack>
      ) : (
        r.add_alias && r.alias && <Typography variant="body2" sx={{ mt: 1 }}>Alias added: <b>{r.alias}</b></Typography>
      )}
      {decide.error && <Alert severity="error" sx={{ mt: 1 }}>{decide.error.message}</Alert>}
    </Paper>
  );
}

export function EntitiesPage() {
  const [pending, setPending] = useState(true);
  const q = useQuery({
    queryKey: ["entities", pending],
    queryFn: async () => unwrap(await api.GET("/api/v1/entities/reviews", { params: { query: { pending } } })),
    refetchInterval: 60_000,
  });
  const waiting = q.data ? Object.values(q.data.pending).reduce((a, b) => a + b, 0) : 0;
  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={2} sx={{ alignItems: "center" }}>
        <Typography variant="h5">Entity review</Typography>
        <ToggleButtonGroup size="small" exclusive value={pending} onChange={(_, v) => v !== null && setPending(v)}>
          <ToggleButton value={true}>Waiting{waiting ? ` (${waiting})` : ""}</ToggleButton>
          <ToggleButton value={false}>Decided</ToggleButton>
        </ToggleButtonGroup>
      </Stack>
      <Typography variant="body2" sx={{ opacity: 0.75 }}>
        News the alias table could not link goes to the LLM when it names a word of a universe company. Its links count
        as grade C (they can move sentiment but never make a card) until you confirm them; rejecting one takes the item
        out of its event. Aliases are never added without your approval, and apply to news from the approval on.
      </Typography>
      {q.error && <Alert severity="error">{q.error.message}</Alert>}
      {q.data?.reviews.length === 0 && (
        <Typography sx={{ opacity: 0.7 }}>{pending ? "Nothing waiting for review." : "No decisions yet."}</Typography>
      )}
      {q.data?.reviews.map((r) => <ReviewRow key={r.id} r={r} />)}
    </Stack>
  );
}
