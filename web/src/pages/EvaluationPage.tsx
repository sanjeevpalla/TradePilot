import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Chip, Link, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow,
  TextField, ToggleButton, ToggleButtonGroup, Typography,
} from "@mui/material";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";

const DIR: Record<string, string> = { "1": "Positive", "0": "Neutral", "-1": "Negative" };
const dirText = (d: number | null | undefined) => (d == null ? "none" : DIR[String(d)]);
const pct = (x: unknown) => (typeof x === "number" ? `${Math.round(x * 100)}%` : "–");

type Fields = { direction: -1 | 0 | 1 | null; event_type: string; materiality: "low" | "medium" | "high" | null; true_symbol: string };

function LabelFields({ f, set, types, symbol }: {
  f: Fields; set: (f: Fields) => void; types: Schemas["EventTypeOut"][]; symbol: string;
}) {
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <Typography variant="body2" sx={{ width: 110 }}>Direction for {symbol}</Typography>
        <ToggleButtonGroup size="small" exclusive value={f.direction} onChange={(_, v) => v !== null && set({ ...f, direction: v })}>
          <ToggleButton value={1}>Positive</ToggleButton>
          <ToggleButton value={0}>Neutral</ToggleButton>
          <ToggleButton value={-1}>Negative</ToggleButton>
        </ToggleButtonGroup>
      </Stack>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <Typography variant="body2" sx={{ width: 110 }}>Materiality</Typography>
        <ToggleButtonGroup size="small" exclusive value={f.materiality} onChange={(_, v) => v && set({ ...f, materiality: v })}>
          <ToggleButton value="low">Low</ToggleButton>
          <ToggleButton value="medium">Medium</ToggleButton>
          <ToggleButton value="high">High</ToggleButton>
        </ToggleButtonGroup>
      </Stack>
      <TextField select size="small" label="Event type" value={f.event_type} sx={{ maxWidth: 520 }}
        onChange={(e) => set({ ...f, event_type: e.target.value })}>
        {types.map((t) => <MenuItem key={t.key} value={t.key}>{t.key.replace(/_/g, " ")} · {t.description}</MenuItem>)}
      </TextField>
      <TextField size="small" label="Listed company the news is about (NSE symbol; empty: none)" value={f.true_symbol}
        sx={{ maxWidth: 520 }} onChange={(e) => set({ ...f, true_symbol: e.target.value.toUpperCase() })} />
    </Stack>
  );
}

function Reading({ r }: { r: Schemas["SystemReading"] }) {
  return (
    <Typography variant="body2">
      System: <b>{dirText(r.direction)}</b> (LLM {dirText(r.llm_direction)}, FinBERT {dirText(r.finbert_direction)},
      agreement {r.model_agreement}) · event type <b>{r.event_type.replace(/_/g, " ")}</b> ({r.event_type_origin}) ·
      grade {r.evidence_grade ?? "–"} · entity {r.entity_confidence ?? "–"}
    </Typography>
  );
}

function Labeller({ types }: { types: Schemas["EventTypeOut"][] }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["eval", "queue"],
    queryFn: async () => unwrap(await api.GET("/api/v1/eval/queue", { params: { query: { n: 10 } } })),
  });
  const [skip, setSkip] = useState<number[]>([]);
  const cur = (q.data ?? []).find((x) => !skip.includes(x.cluster_id));
  const blank = (sym: string): Fields => ({ direction: null, event_type: "", materiality: null, true_symbol: sym });
  const [f, setF] = useState<Fields>(blank(""));
  const [result, setResult] = useState<Schemas["LabelResult"] | null>(null);
  const [shown, setShown] = useState<number | null>(null);
  if (cur && shown !== cur.cluster_id) {
    setShown(cur.cluster_id);
    setF(blank(cur.symbol));
  }
  const save = useMutation({
    mutationFn: async () => {
      if (!cur || f.direction === null || !f.materiality) throw new Error("fill every field");
      return unwrap(await api.POST("/api/v1/eval/labels", {
        body: {
          cluster_id: cur.cluster_id, version: cur.version, symbol: cur.symbol, direction: f.direction,
          event_type: f.event_type, materiality: f.materiality, true_symbol: f.true_symbol || null,
        },
      }));
    },
    onSuccess: (r) => setResult(r),
  });
  const next = () => {
    if (cur) setSkip([...skip, cur.cluster_id]);
    setResult(null);
    qc.invalidateQueries({ queryKey: ["eval"] });
  };
  if (q.error) return <Alert severity="error">{q.error.message}</Alert>;
  if (!cur) return <Typography sx={{ opacity: 0.7 }}>Nothing to label: every researched cluster of the last 30 days is done.</Typography>;
  const ready = f.direction !== null && f.materiality && f.event_type;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <Chip size="small" label={cur.source_tier} />
        <Typography variant="caption" sx={{ opacity: 0.7 }}>{fmtIst(cur.first_seen)} · linked to {cur.symbols.join(", ")}</Typography>
      </Stack>
      <Typography variant="h6" sx={{ mt: 1 }}>{cur.headline}</Typography>
      {cur.items.map((i, k) => (
        <Box key={k} sx={{ mt: 1 }}>
          <Typography variant="caption" sx={{ opacity: 0.7 }}>
            {i.publisher ?? "source"}{i.url && <> · <Link href={i.url} target="_blank" rel="noreferrer">open</Link></>}
          </Typography>
          {i.headline !== cur.headline && <Typography variant="body2" sx={{ fontWeight: 600 }}>{i.headline}</Typography>}
          {i.text && <Typography variant="body2" sx={{ opacity: 0.85 }}>{i.text}</Typography>}
        </Box>
      ))}
      <Box sx={{ mt: 2 }}>
        {result ? (
          <Stack spacing={1}>
            <Reading r={result.system} />
            <Alert severity={result.label.needs_second_pass ? "warning" : "success"}>
              {result.label.needs_second_pass ? "Your label differs from the system: it is queued for a second pass." : "Matches the system."}
            </Alert>
            <Box><Button variant="contained" onClick={next}>Next</Button></Box>
          </Stack>
        ) : (
          <>
            <LabelFields f={f} set={setF} types={types} symbol={cur.symbol} />
            <Stack direction="row" spacing={1} sx={{ mt: 2 }}>
              <Button variant="contained" disabled={!ready || save.isPending} onClick={() => save.mutate()}>Save label</Button>
              <Button onClick={next}>Skip</Button>
            </Stack>
            {save.error && <Alert severity="error" sx={{ mt: 1 }}>{save.error.message}</Alert>}
          </>
        )}
      </Box>
    </Paper>
  );
}

function SecondPassItem({ x, types }: { x: Schemas["LabelResult"]; types: Schemas["EventTypeOut"][] }) {
  const qc = useQueryClient();
  const l = x.label;
  const [f, setF] = useState<Fields>({
    direction: l.direction as -1 | 0 | 1, event_type: l.event_type, materiality: l.materiality as Fields["materiality"],
    true_symbol: l.true_symbol ?? "",
  });
  const save = useMutation({
    mutationFn: async () =>
      unwrap(await api.PUT("/api/v1/eval/labels/{label_id}/second-pass", {
        params: { path: { label_id: l.id } },
        body: { direction: f.direction ?? 0, event_type: f.event_type, materiality: f.materiality ?? "low", true_symbol: f.true_symbol || null },
      })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["eval"] }),
  });
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography sx={{ fontWeight: 600 }}>{l.headline}</Typography>
      <Typography variant="body2" sx={{ my: 0.5 }}>
        Your label: <b>{dirText(l.direction)}</b> · {l.event_type.replace(/_/g, " ")} · about {l.true_symbol ?? "no listed company"}
      </Typography>
      <Reading r={x.system} />
      <Box sx={{ mt: 1.5 }}><LabelFields f={f} set={setF} types={types} symbol={l.symbol} /></Box>
      <Button sx={{ mt: 1.5 }} variant="contained" disabled={save.isPending} onClick={() => save.mutate()}>
        Confirm (keeps or corrects the label)
      </Button>
      {save.error && <Alert severity="error" sx={{ mt: 1 }}>{save.error.message}</Alert>}
    </Paper>
  );
}

function Report() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["eval", "report"], queryFn: async () => unwrap(await api.GET("/api/v1/eval/report")) });
  const rebuild = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/eval/calibration")),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["eval"] }),
  });
  const r = (q.data ?? {}) as Record<string, any>;
  if (!r.metrics) return null;
  const cal = (r.calibration ?? []) as Record<string, any>[];
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Accuracy on {r.items} labels</Typography>
      <Table size="small" sx={{ maxWidth: 560 }}>
        <TableHead><TableRow><TableCell>Metric</TableCell><TableCell align="right">Items</TableCell>
          <TableCell align="right">Accuracy</TableCell><TableCell align="right">Target</TableCell><TableCell /></TableRow></TableHead>
        <TableBody>
          {Object.entries(r.metrics as Record<string, any>).map(([k, m]) => (
            <TableRow key={k}>
              <TableCell>{k.replace("_", " ")}</TableCell>
              <TableCell align="right">{m.n}</TableCell>
              <TableCell align="right">{pct(m.accuracy)}</TableCell>
              <TableCell align="right">{pct(m.target)}</TableCell>
              <TableCell>{m.passed == null ? "" : <Chip size="small" color={m.passed ? "success" : "error"} label={m.passed ? "met" : "below"} />}</TableCell>
            </TableRow>
          ))}
          <TableRow><TableCell>LLM direction</TableCell><TableCell align="right">{r.components.llm.n}</TableCell>
            <TableCell align="right">{pct(r.components.llm.accuracy)}</TableCell><TableCell /><TableCell /></TableRow>
          <TableRow><TableCell>FinBERT direction</TableCell><TableCell align="right">{r.components.finbert.n}</TableCell>
            <TableCell align="right">{pct(r.components.finbert.accuracy)}</TableCell><TableCell /><TableCell /></TableRow>
        </TableBody>
      </Table>
      <Typography variant="caption" sx={{ display: "block", mt: 1, opacity: 0.7 }}>
        Direction: positive vs negative; neutral labels excluded. Below about 100 labels these figures move a lot.
      </Typography>
      <Stack direction="row" spacing={1} sx={{ mt: 2, alignItems: "center" }}>
        <Typography variant="subtitle2">Evidence calibration</Typography>
        <Button size="small" disabled={rebuild.isPending} onClick={() => rebuild.mutate()}>Rebuild now</Button>
      </Stack>
      {cal.length === 0 ? (
        <Typography variant="body2" sx={{ opacity: 0.7 }}>Not built yet: grades use the provisional per-tier accuracy.</Typography>
      ) : (
        <Table size="small" sx={{ maxWidth: 720 }}>
          <TableHead><TableRow><TableCell>Source tier</TableCell><TableCell>Event-type origin</TableCell>
            <TableCell>Agreement</TableCell><TableCell align="right">Labels (directional)</TableCell>
            <TableCell align="right">Direction</TableCell><TableCell align="right">Event type</TableCell></TableRow></TableHead>
          <TableBody>
            {cal.map((c, i) => (
              <TableRow key={i} sx={{ opacity: c.n_direction >= 30 ? 1 : 0.55 }}>
                <TableCell>{c.source_tier}</TableCell><TableCell>{c.event_type_origin}</TableCell><TableCell>{c.model_agreement}</TableCell>
                <TableCell align="right">{c.n_items} ({c.n_direction})</TableCell>
                <TableCell align="right">{pct(c.direction_acc)}</TableCell><TableCell align="right">{pct(c.event_type_acc)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      <Typography variant="caption" sx={{ display: "block", mt: 1, opacity: 0.7 }}>
        Faded cells have fewer than 30 directional labels and fall back to the coarser cell; with none big enough, the
        provisional values apply. The Researcher reloads the table every 10 minutes.
      </Typography>
    </Paper>
  );
}

function AlphaDecay() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["eval", "alpha"], queryFn: async () => unwrap(await api.GET("/api/v1/eval/alpha-decay")) });
  const [month, setMonth] = useState("");
  const run = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/eval/alpha-decay", { params: { query: { month } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["eval", "alpha"] }),
  });
  const r = (q.data ?? {}) as Record<string, any>;
  const rows = ((r.rows ?? []) as Record<string, any>[]).filter((x) => x.source_tier === "*");
  const delays = [...new Set(rows.map((x) => x.entry_delay_s as number))].sort((a, b) => a - b);
  const types = [...new Set(rows.map((x) => x.event_type as string))].sort();
  const cell = (t: string, d: number) => rows.find((x) => x.event_type === t && x.entry_delay_s === d);
  const label = (d: number) => (d < 60 ? `${d} s` : `${d / 60} min`);
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Alpha decay {r.month ? `· ${r.month}` : ""}</Typography>
      <Typography variant="body2" sx={{ opacity: 0.75 }}>
        Share of each event type's move (to 60 minutes after publication, net of Nifty) still left for an entry after each
        delay. Your p75 delay from news to fill: {r.p75_delay_s ?? "–"} s ({r.delay_source}, {r.fills ?? 0} fills).
      </Typography>
      {rows.length === 0 ? (
        <Typography variant="body2" sx={{ mt: 1 }}>No study yet: it runs by itself after each month ends.</Typography>
      ) : (
        <Table size="small" sx={{ mt: 1 }}>
          <TableHead><TableRow><TableCell>Event type</TableCell><TableCell align="right">Events</TableCell>
            <TableCell align="right">Move</TableCell>
            {delays.map((d) => <TableCell key={d} align="right">{label(d)}</TableCell>)}</TableRow></TableHead>
          <TableBody>
            {types.map((t) => {
              const first = cell(t, delays[0]);
              return (
                <TableRow key={t} sx={{ opacity: (first?.n_events ?? 0) >= 30 ? 1 : 0.55 }}>
                  <TableCell>{t.replace(/_/g, " ")}</TableCell>
                  <TableCell align="right">{first?.n_events}</TableCell>
                  <TableCell align="right">{first?.mean_total_pct?.toFixed(2)}%</TableCell>
                  {delays.map((d) => <TableCell key={d} align="right">{pct(cell(t, d)?.share_of_move_left)}</TableCell>)}
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
      {(r.too_fast ?? []).length > 0 && (
        <Alert severity="warning" sx={{ mt: 1 }}>
          Too fast to enter by hand: {(r.too_fast as any[]).map((x) => `${x.event_type} (${pct(x.share_of_move_left)} left)`).join(", ")}.
          Add them to strategy.excluded_event_types in the config file to stop carding them.
        </Alert>
      )}
      <Stack direction="row" spacing={1} sx={{ mt: 1.5 }}>
        <TextField size="small" placeholder="YYYY-MM" value={month} onChange={(e) => setMonth(e.target.value)} sx={{ width: 140 }} />
        <Button size="small" variant="outlined" disabled={!/^\d{4}-\d{2}$/.test(month) || run.isPending} onClick={() => run.mutate()}>
          Study month
        </Button>
      </Stack>
      {run.error && <Alert severity="error" sx={{ mt: 1 }}>{run.error.message}</Alert>}
    </Paper>
  );
}

export function EvaluationPage() {
  const types = useQuery({ queryKey: ["eval", "types"], queryFn: async () => unwrap(await api.GET("/api/v1/eval/event-types")) });
  const sp = useQuery({ queryKey: ["eval", "second"], queryFn: async () => unwrap(await api.GET("/api/v1/eval/second-pass")) });
  const rep = useQuery({ queryKey: ["eval", "report"], queryFn: async () => unwrap(await api.GET("/api/v1/eval/report")) });
  const r = (rep.data ?? {}) as Record<string, any>;
  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={2} sx={{ alignItems: "baseline", flexWrap: "wrap" }} useFlexGap>
        <Typography variant="h5">Evaluation set</Typography>
        {r.monthly_goal && <Typography variant="body2">{r.this_month} of {r.monthly_goal} labels this month</Typography>}
      </Stack>
      <Typography variant="body2" sx={{ opacity: 0.75 }}>
        Label what the news means for the stock before you see what the system read. The labels measure the system
        against its targets and calibrate the evidence grades.
      </Typography>
      {types.data && <Labeller types={types.data} />}
      {(sp.data ?? []).length > 0 && <Typography variant="h6">Second pass ({sp.data?.length})</Typography>}
      {types.data && sp.data?.map((x) => <SecondPassItem key={x.label.id} x={x} types={types.data} />)}
      <Report />
      <AlphaDecay />
    </Stack>
  );
}
