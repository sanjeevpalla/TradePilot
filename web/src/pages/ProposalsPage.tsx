import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Checkbox, Chip, FormControlLabel, MenuItem, Paper, Stack, Table, TableBody, TableCell,
  TableHead, TableRow, TextField, Typography,
} from "@mui/material";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";
import { fmtR } from "../components/CardDetail";

const short = (k: string) => k.replace(/^strategy\.plan\.|^strategy\.|^reaction\.|^vetoes\./, "");
const num = (x: unknown) => (typeof x === "number" ? (Number.isInteger(x) ? String(x) : x.toFixed(2)) : "–");

function Overrides({ o, base }: { o: Record<string, unknown>; base?: Record<string, number> }) {
  const rows = Object.entries(o);
  if (!rows.length) return <Typography variant="body2">the config file as is</Typography>;
  return (
    <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
      {rows.map(([k, v]) => (
        <Chip key={k} size="small" variant="outlined"
          label={`${short(k)} ${base?.[k] != null ? `${num(base[k])} → ` : ""}${num(v)}`} />
      ))}
    </Stack>
  );
}

function Compare({ run }: { run: Schemas["ChallengerRunOut"] }) {
  if (run.status === "running")
    return (
      <Typography variant="body2" sx={{ opacity: 0.8 }}>
        Replaying {run.start_day} to {run.end_day} after the close (replays #{run.champion_replay_id} and
        #{run.challenger_replay_id}); judged when both finish.
      </Typography>
    );
  if (run.status === "failed") return <Alert severity="warning">{(run.reasons ?? []).join("; ")}</Alert>;
  const a = (run.champion_metrics ?? {}) as Record<string, number | null>;
  const b = (run.challenger_metrics ?? {}) as Record<string, number | null>;
  const rows: [string, string, (x: Record<string, number | null>) => string][] = [
    ["trades", "Entered cards", (x) => num(x.trades)],
    ["expectancy", "Expectancy (after costs)", (x) => fmtR(x.expectancy)],
    ["profit_factor", "Profit factor", (x) => num(x.profit_factor)],
    ["win_rate", "Win rate", (x) => (x.win_rate == null ? "–" : `${Math.round(x.win_rate * 100)}%`)],
    ["max_drawdown", "Max drawdown", (x) => `${num(x.max_drawdown)}R`],
    ["total_r", "Total", (x) => fmtR(x.total_r)],
  ];
  return (
    <Box>
      <Table size="small" sx={{ maxWidth: 520 }}>
        <TableHead>
          <TableRow>
            <TableCell>{run.start_day} to {run.end_day}</TableCell>
            <TableCell align="right">Champion</TableCell>
            <TableCell align="right">Challenger</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map(([k, l, f]) => (
            <TableRow key={k}>
              <TableCell>{l}</TableCell>
              <TableCell align="right" sx={{ fontVariantNumeric: "tabular-nums" }}>{f(a)}</TableCell>
              <TableCell align="right" sx={{ fontVariantNumeric: "tabular-nums" }}>{f(b)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <Alert severity={run.eligible ? "success" : "info"} sx={{ mt: 1 }}>
        {run.eligible ? "Eligible for promotion" : "Not eligible"}: {(run.reasons ?? []).join("; ")}
      </Alert>
    </Box>
  );
}

function Proposal({ p, base }: { p: Schemas["ProposalOut"]; base: Record<string, number> }) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: async (action: "approve" | "reject") =>
      unwrap(await api.POST(`/api/v1/proposals/{model_id}/${action}`, {
        params: { path: { model_id: p.model.id } }, body: { note },
      })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["learning"] }),
  });
  const m = p.model;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <Typography variant="h6">Challenger #{m.id}</Typography>
        <Chip size="small" label={m.source === "refit" ? "quarterly re-fit" : "manual"} />
        <Typography variant="caption" sx={{ opacity: 0.7 }}>proposed {fmtIst(m.created_at)}</Typography>
      </Stack>
      <Typography variant="body2" sx={{ my: 1 }}>{m.reason}</Typography>
      <Overrides o={m.overrides} base={base} />
      <Box sx={{ mt: 1.5 }}>{p.run ? <Compare run={p.run} /> : <Typography>No paired replay.</Typography>}</Box>
      <Stack direction="row" spacing={1} sx={{ mt: 1.5, alignItems: "flex-start" }}>
        <TextField size="small" fullWidth placeholder="Decision note (required)" value={note}
          onChange={(e) => setNote(e.target.value)} />
        <Button variant="contained" color="success" disabled={!p.run?.eligible || note.trim().length < 3 || decide.isPending}
          onClick={() => decide.mutate("approve")}>Approve</Button>
        <Button variant="outlined" color="error" disabled={note.trim().length < 3 || decide.isPending}
          onClick={() => decide.mutate("reject")}>Reject</Button>
      </Stack>
      {decide.error && <Alert severity="error" sx={{ mt: 1 }}>{decide.error.message}</Alert>}
    </Paper>
  );
}

function NewProposal({ learnable }: { learnable: Schemas["LearnableOut"][] }) {
  const qc = useQueryClient();
  const [key, setKey] = useState(learnable[0]?.key ?? "");
  const [value, setValue] = useState("");
  const [changes, setChanges] = useState<Record<string, number>>({});
  const [reason, setReason] = useState("");
  const cur = learnable.find((x) => x.key === key);
  const create = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/proposals", { body: { changes, reason } })),
    onSuccess: () => {
      setChanges({});
      setReason("");
      qc.invalidateQueries({ queryKey: ["learning"] });
    },
  });
  const v = Number(value);
  const valid = cur != null && value !== "" && v >= cur.min && v <= cur.max;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>New proposal</Typography>
      <Typography variant="body2" sx={{ opacity: 0.75, mb: 1 }}>
        The champion plus your changes, replayed next to it on the last recorded days after the close. Risk, sizing,
        the kill switch, session times and the target ladder are never learnable.
      </Typography>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <TextField select size="small" label="Setting" value={key} onChange={(e) => setKey(e.target.value)}
          sx={{ minWidth: 260 }}>
          {learnable.map((x) => <MenuItem key={x.key} value={x.key}>{short(x.key)}</MenuItem>)}
        </TextField>
        <TextField size="small" type="number" label={cur ? `now ${num(cur.value)} (${cur.min}–${cur.max})` : "value"}
          value={value} onChange={(e) => setValue(e.target.value)} sx={{ width: 180 }} />
        <Button disabled={!valid} onClick={() => { setChanges({ ...changes, [key]: v }); setValue(""); }}>Add</Button>
      </Stack>
      {cur && <Typography variant="caption" sx={{ opacity: 0.7 }}>{cur.meaning}</Typography>}
      {Object.keys(changes).length > 0 && (
        <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1, flexWrap: "wrap" }}>
          {Object.entries(changes).map(([k, x]) => (
            <Chip key={k} size="small" label={`${short(k)} → ${num(x)}`}
              onDelete={() => { const c = { ...changes }; delete c[k]; setChanges(c); }} />
          ))}
        </Stack>
      )}
      <Stack direction="row" spacing={1} sx={{ mt: 1.5 }}>
        <TextField size="small" fullWidth placeholder="Why (e.g. reviews show priced-in losses)" value={reason}
          onChange={(e) => setReason(e.target.value)} />
        <Button variant="contained" disabled={!Object.keys(changes).length || reason.trim().length < 3 || create.isPending}
          onClick={() => create.mutate()}>Propose</Button>
      </Stack>
      {create.error && <Alert severity="error" sx={{ mt: 1 }}>{create.error.message}</Alert>}
    </Paper>
  );
}

function History({ hasChampion }: { hasChampion: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["learning", "history"],
    queryFn: async () => unwrap(await api.GET("/api/v1/proposals", { params: { query: { status: "all" } } })),
  });
  const [note, setNote] = useState("");
  const restore = useMutation({
    mutationFn: async (id: number | null) =>
      unwrap(await api.POST("/api/v1/config/restore", { body: { model_version_id: id, note } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["learning"] }),
  });
  const rows = (q.data ?? []).filter((p) => p.model.status !== "challenger");
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Versions</Typography>
      <TextField size="small" fullWidth placeholder="Rollback note (required)" value={note} sx={{ my: 1 }}
        onChange={(e) => setNote(e.target.value)} />
      {hasChampion && (
        <Button size="small" disabled={note.trim().length < 3} onClick={() => restore.mutate(null)}>
          Run the config file as is
        </Button>
      )}
      {restore.error && <Alert severity="error" sx={{ mt: 1 }}>{restore.error.message}</Alert>}
      {rows.length === 0 && <Typography variant="body2" sx={{ opacity: 0.7 }}>No decided versions yet.</Typography>}
      <Stack spacing={1} sx={{ mt: 1 }}>
        {rows.map(({ model: m }) => (
          <Stack key={m.id} direction="row" spacing={1.5} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
            <Typography sx={{ minWidth: 40 }}>#{m.id}</Typography>
            <Chip size="small" color={m.status === "champion" ? "success" : "default"} label={m.status} />
            <Overrides o={m.overrides} />
            <Typography variant="caption" sx={{ opacity: 0.7 }}>
              {m.decided_at ? fmtIst(m.decided_at) : ""} {m.decided_note ?? ""}
            </Typography>
            {m.status === "retired" && (
              <Button size="small" disabled={note.trim().length < 3} onClick={() => restore.mutate(m.id)}>Restore</Button>
            )}
          </Stack>
        ))}
      </Stack>
    </Paper>
  );
}

function Refit() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["learning", "refit"], queryFn: async () => unwrap(await api.GET("/api/v1/refit")) });
  const [force, setForce] = useState(false);
  const run = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/refit", { params: { query: { force } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["learning"] }),
  });
  const r = (q.data ?? {}) as Record<string, unknown>;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Walk-forward re-fit (quarterly)</Typography>
      <Typography variant="body2" sx={{ opacity: 0.75 }}>
        Re-scores every priced candidate with other S/T weights and minimums: fit on 4 months, test on the next, rolled
        forward. A better set out of sample becomes a challenger; it still needs its paired replay and your approval.
      </Typography>
      {r.at ? (
        <Typography variant="body2" sx={{ mt: 1 }}>
          Last run {fmtIst(String(r.at))}: {String(r.reason ?? "")} · {String(r.closed_cards ?? 0)} closed cards
          {r.candidates != null && ` · ${String(r.candidates)} candidates`}
          {r.forced ? " · forced" : ""}
        </Typography>
      ) : (
        <Typography variant="body2" sx={{ mt: 1 }}>Not run yet.</Typography>
      )}
      <Stack direction="row" spacing={1} sx={{ mt: 1, alignItems: "center" }}>
        <Button size="small" variant="outlined" disabled={run.isPending} onClick={() => run.mutate()}>Run now</Button>
        <FormControlLabel control={<Checkbox size="small" checked={force} onChange={(e) => setForce(e.target.checked)} />}
          label="ignore the 100-card minimum" />
      </Stack>
      {run.error && <Alert severity="error" sx={{ mt: 1 }}>{run.error.message}</Alert>}
    </Paper>
  );
}

export function ProposalsPage() {
  const cfg = useQuery({ queryKey: ["learning", "config"], queryFn: async () => unwrap(await api.GET("/api/v1/config/learned")) });
  const props = useQuery({
    queryKey: ["learning", "proposals"],
    queryFn: async () => unwrap(await api.GET("/api/v1/proposals")),
    refetchInterval: 60_000,
  });
  const base = Object.fromEntries((cfg.data?.learnable ?? []).map((x) => [x.key, x.value]));
  const changed = (cfg.data?.learnable ?? []).filter((x) => x.value !== x.base);
  return (
    <Stack spacing={2}>
      <Typography variant="h5">Champion and challenger</Typography>
      {cfg.error && <Alert severity="error">{cfg.error.message}</Alert>}
      {cfg.data && (
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
            Running now: config {cfg.data.effective_version}
            {cfg.data.champion ? ` (champion #${cfg.data.champion.id})` : " (the config file as is)"}
          </Typography>
          {changed.length ? (
            <Overrides o={Object.fromEntries(changed.map((x) => [x.key, x.value]))}
              base={Object.fromEntries(changed.map((x) => [x.key, x.base]))} />
          ) : (
            <Typography variant="body2" sx={{ opacity: 0.75 }}>No learned changes: every setting is the file's.</Typography>
          )}
        </Paper>
      )}
      <Typography variant="h6">Waiting for a decision</Typography>
      {props.data?.length === 0 && <Typography sx={{ opacity: 0.7 }}>No challengers.</Typography>}
      {props.data?.map((p) => <Proposal key={p.model.id} p={p} base={base} />)}
      {cfg.data && <NewProposal learnable={cfg.data.learnable} />}
      <Refit />
      <History hasChampion={!!cfg.data?.champion} />
    </Stack>
  );
}
