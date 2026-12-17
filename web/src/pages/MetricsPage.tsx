import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Chip, LinearProgress, MenuItem, Paper, Select, Stack, Table, TableBody, TableCell,
  TableContainer, TableHead, TableRow, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography,
} from "@mui/material";
import CheckCircleIcon from "@mui/icons-material/CheckCircle";
import CancelIcon from "@mui/icons-material/Cancel";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";
import { fmtR } from "../components/CardDetail";
import { EquityChart } from "../components/EquityChart";

const isoDay = (d: Date) => d.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const pct = (v: number | null | undefined) => (v == null ? "–" : `${(v * 100).toFixed(0)}%`);
const num = (v: number | null | undefined, d = 2) => (v == null ? "–" : v.toFixed(d));
const num0 = { fontVariantNumeric: "tabular-nums" } as const;

type Perf = Omit<Schemas["PerfOut"], "equity">;

function PerfCells({ p }: { p: Perf }) {
  return (
    <>
      <TableCell sx={num0}>{p.trades}</TableCell>
      <TableCell sx={num0}>{pct(p.win_rate)}</TableCell>
      <TableCell sx={{ ...num0, fontWeight: 600 }}>{fmtR(p.expectancy)}</TableCell>
      <TableCell sx={num0}>{fmtR(p.gross_expectancy)}</TableCell>
      <TableCell sx={num0}>{num(p.profit_factor)}</TableCell>
      <TableCell sx={num0}>{fmtR(p.total_r)}</TableCell>
      <TableCell sx={num0}>{p.max_drawdown.toFixed(2)} R</TableCell>
    </>
  );
}

const PERF_HEAD = ["Trades", "Win rate", "Expectancy", "Before costs", "Profit factor", "Total", "Max drawdown"];

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <Tooltip title={hint ?? ""}>
      <Box>
        <Typography variant="caption" sx={{ opacity: 0.7 }}>{label}</Typography>
        <Typography variant="h6" sx={num0}>{value}</Typography>
      </Box>
    </Tooltip>
  );
}

function KillSwitch() {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: ["strategy-state"], queryFn: async () => unwrap(await api.GET("/api/v1/strategy/state")), refetchInterval: 60_000 });
  const [note, setNote] = useState("");
  const resume = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/strategy/resume", { body: { note } })),
    onSuccess: () => {
      setNote("");
      qc.invalidateQueries({ queryKey: ["strategy-state"] });
    },
  });
  const s = st.data;
  if (!s) return null;
  const r = s.rolling as { closed?: number; expectancy?: number | null; drawdown?: number; consecutive_sl?: number };
  const rolling = `last ${Math.min(r.closed ?? 0, 20)} closed: ${fmtR(r.expectancy)} · drawdown ${num(r.drawdown)} R · ${r.consecutive_sl ?? 0} SL in a row`;
  if (!s.paused)
    return (
      <Typography variant="body2" sx={{ opacity: 0.75 }}>
        Kill switch {s.enabled ? "armed" : "off"} · {rolling}
      </Typography>
    );
  return (
    <Alert severity="error">
      <Typography sx={{ fontWeight: 600 }}>Cards are paused by the kill switch: {s.reason}</Typography>
      <Typography variant="body2">
        Since {fmtIst(s.since)}. Candidates are still evaluated and priced. {rolling}
      </Typography>
      <Stack direction="row" spacing={1} sx={{ mt: 1 }}>
        <TextField size="small" sx={{ minWidth: 380 }} placeholder="Review note (what you checked, why resume)"
          value={note} onChange={(e) => setNote(e.target.value)} />
        <Button variant="contained" disabled={note.trim().length < 10 || resume.isPending} onClick={() => resume.mutate()}>
          Resume cards
        </Button>
      </Stack>
      {resume.error && <Typography color="error">{resume.error.message}</Typography>}
    </Alert>
  );
}

function Replays({ onView }: { onView: (id: number) => void }) {
  const qc = useQueryClient();
  const list = useQuery({
    queryKey: ["replays"],
    queryFn: async () => unwrap(await api.GET("/api/v1/replays")),
    refetchInterval: (q) => (q.state.data?.some((r) => r.status === "queued" || r.status === "running") ? 5_000 : 60_000),
  });
  const [start, setStart] = useState(() => isoDay(new Date(Date.now() - 7 * 86_400_000)));
  const [end, setEnd] = useState(() => isoDay(new Date(Date.now() - 86_400_000)));
  const [note, setNote] = useState("");
  const queue = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/replays", { body: { start, end, note: note || null } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["replays"] }),
  });
  const cancel = useMutation({
    mutationFn: async (id: number) => unwrap(await api.POST("/api/v1/replays/{replay_id}/cancel", { params: { path: { replay_id: id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["replays"] }),
  });
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Replays</Typography>
      <Typography variant="body2" sx={{ opacity: 0.75, mb: 1 }}>
        Re-runs recorded days through the pipeline point in time (only news fetched by each minute), with the
        current config. Queued replays run after the market closes.
      </Typography>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <TextField size="small" type="date" label="From" value={start} onChange={(e) => setStart(e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
        <TextField size="small" type="date" label="To" value={end} onChange={(e) => setEnd(e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
        <TextField size="small" label="Note" value={note} onChange={(e) => setNote(e.target.value)} />
        <Button variant="outlined" onClick={() => queue.mutate()} disabled={queue.isPending}>Queue replay</Button>
      </Stack>
      {queue.error && <Alert severity="error" sx={{ mt: 1 }}>{queue.error.message}</Alert>}
      <Table size="small" sx={{ mt: 1 }}>
        <TableHead>
          <TableRow>
            <TableCell>#</TableCell><TableCell>Days</TableCell><TableCell>Status</TableCell><TableCell>Progress</TableCell>
            <TableCell>Cards</TableCell><TableCell>Expectancy</TableCell><TableCell>Note</TableCell><TableCell />
          </TableRow>
        </TableHead>
        <TableBody>
          {(list.data ?? []).map((r) => {
            const perf = (r.summary as { performance?: Perf } | null)?.performance;
            return (
              <TableRow key={r.id}>
                <TableCell>{r.id}</TableCell>
                <TableCell sx={{ whiteSpace: "nowrap" }}>{r.start_day} → {r.end_day}</TableCell>
                <TableCell>
                  <Tooltip title={r.error ?? `config ${r.config_version}`}>
                    <Chip size="small" label={r.status}
                      color={r.status === "done" ? "success" : r.status === "failed" ? "error" : r.status === "running" ? "info" : "default"} />
                  </Tooltip>
                </TableCell>
                <TableCell sx={{ minWidth: 120 }}>
                  {r.status === "running" ? (
                    <LinearProgress variant="determinate" value={r.days_total ? (100 * r.days_done) / r.days_total : 0} />
                  ) : `${r.days_done}/${r.days_total} days`}
                </TableCell>
                <TableCell sx={num0}>{r.cards}</TableCell>
                <TableCell sx={num0}>{perf ? `${fmtR(perf.expectancy)} (${perf.trades})` : "–"}</TableCell>
                <TableCell>{r.note}</TableCell>
                <TableCell sx={{ whiteSpace: "nowrap" }}>
                  {r.status === "done" && <Button size="small" onClick={() => onView(r.id)}>View</Button>}
                  {(r.status === "queued" || r.status === "running") && (
                    <Button size="small" color="warning" onClick={() => cancel.mutate(r.id)}>Cancel</Button>
                  )}
                </TableCell>
              </TableRow>
            );
          })}
          {list.data?.length === 0 && (
            <TableRow><TableCell colSpan={8} sx={{ opacity: 0.7 }}>No replay yet.</TableCell></TableRow>
          )}
        </TableBody>
      </Table>
    </Paper>
  );
}

const STAGE_LABEL: Record<string, string> = {
  gatekeeper: "Fetched → clustered", research: "Clustered → researched (FinBERT, LLM)", queue: "Researched → run start",
  pipeline: "Pipeline run", delivery: "Run end → sent (explain, push)", total: "Fetched → sent",
};
const SEGMENT_LABEL: Record<string, string> = {
  source_lag: "Source lag (published → fetched)", processing: "TradePilot (fetched → sent)",
  reaction: "You see it (sent → seen)", decision: "You decide (seen → order)", fill: "Fill (order → fill)",
  total: "Published → your fill",
};
const secs = (v: number | null | undefined) => (v == null ? "–" : v < 120 ? `${v.toFixed(v < 10 ? 1 : 0)} s` : `${(v / 60).toFixed(1)} min`);

function Latency() {
  const q = useQuery({ queryKey: ["metrics", "latency"], queryFn: async () => unwrap(await api.GET("/api/v1/metrics/latency")), refetchInterval: 300_000 });
  const l = q.data;
  if (q.error) return <Alert severity="error">{q.error.message}</Alert>;
  if (!l) return null;
  const over = (b: boolean | null | undefined) => (b ? { color: "error.main", fontWeight: 600 } : {});
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Latency · last {l.days} days</Typography>
      <Typography variant="body2" sx={{ opacity: 0.75 }}>
        TradePilot's own time is measured from when an item was fetched to the card sent; target under 60 s at p95.
        {` ${l.news_cards} of ${l.cards} cards came from runs started by news.`} Backtests and paper results count a
        card as tradable only {secs(l.trader_delay.seconds)} after it was sent (
        {l.trader_delay.source === "measured" ? `your p75 over ${l.trader_delay.fills} fills` : `assumed until ${l.trader_delay.min_fills} journal fills; ${l.trader_delay.fills} so far`}
        ); a card whose entry zone was touched only before then counts as missed.
      </Typography>
      <Stack direction="row" spacing={2} useFlexGap sx={{ flexWrap: "wrap", mt: 1, alignItems: "flex-start" }}>
        <Table size="small" sx={{ maxWidth: 520 }}>
          <TableHead><TableRow><TableCell>Stage</TableCell><TableCell align="right">Cards</TableCell><TableCell align="right">p50</TableCell><TableCell align="right">p95</TableCell><TableCell align="right">Budget</TableCell></TableRow></TableHead>
          <TableBody>
            {l.stages.map((s) => (
              <TableRow key={s.stage}>
                <TableCell sx={{ fontWeight: s.stage === "total" ? 600 : 400 }}>{STAGE_LABEL[s.stage] ?? s.stage}</TableCell>
                <TableCell align="right" sx={num0}>{s.n}</TableCell>
                <TableCell align="right" sx={num0}>{secs(s.p50)}</TableCell>
                <TableCell align="right" sx={{ ...num0, ...over(s.over_budget) }}>{secs(s.p95)}{s.over_budget ? " · over" : ""}</TableCell>
                <TableCell align="right" sx={num0}>{s.budget_s == null ? "–" : secs(s.budget_s)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <Table size="small" sx={{ maxWidth: 560 }}>
          <TableHead><TableRow><TableCell>Your chain to the entry</TableCell><TableCell align="right">Trades</TableCell><TableCell align="right">p50</TableCell><TableCell align="right">p95</TableCell>
            <TableCell align="right"><Tooltip title="Average price move over the segment in the card's direction, in ATR: what waiting cost"><span>Move (ATR)</span></Tooltip></TableCell></TableRow></TableHead>
          <TableBody>
            {l.segments.map((s) => (
              <TableRow key={s.segment}>
                <TableCell sx={{ fontWeight: s.segment === "total" ? 600 : 400 }}>{SEGMENT_LABEL[s.segment] ?? s.segment}</TableCell>
                <TableCell align="right" sx={num0}>{s.n}</TableCell>
                <TableCell align="right" sx={num0}>{secs(s.p50)}</TableCell>
                <TableCell align="right" sx={num0}>{secs(s.p95)}</TableCell>
                <TableCell align="right" sx={num0}>{s.move_atr == null ? "–" : s.move_atr.toFixed(2)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Stack>
      <Stack direction="row" spacing={2} useFlexGap sx={{ flexWrap: "wrap", mt: 2, alignItems: "flex-start" }}>
        {[["Fetched → sent, by source", l.by_source], ["Source lag (published → fetched), by source", l.source_lag]].map(([title, rows]) => (
          <Box key={title as string} sx={{ maxWidth: 520, flex: 1, minWidth: 320 }}>
            <Typography variant="subtitle2">{title as string}</Typography>
            <Table size="small">
              <TableHead><TableRow><TableCell>Source</TableCell><TableCell align="right">Items</TableCell><TableCell align="right">p50</TableCell><TableCell align="right">p95</TableCell></TableRow></TableHead>
              <TableBody>
                {(rows as Schemas["LatencySource"][]).map((r) => (
                  <TableRow key={r.source}>
                    <TableCell>{r.source}{r.catch_up ? <Tooltip title="Items published before the ingest run that fetched them (catch-up after downtime): left out"><span style={{ opacity: 0.6 }}> · {r.catch_up} catch-up</span></Tooltip> : null}</TableCell>
                    <TableCell align="right" sx={num0}>{r.n}</TableCell>
                    <TableCell align="right" sx={num0}>{secs(r.p50)}</TableCell>
                    <TableCell align="right" sx={{ ...num0, ...over(r.over_budget) }}>{secs(r.p95)}</TableCell>
                  </TableRow>
                ))}
                {(rows as unknown[]).length === 0 && <TableRow><TableCell colSpan={4} sx={{ opacity: 0.7 }}>Nothing yet.</TableCell></TableRow>}
              </TableBody>
            </Table>
          </Box>
        ))}
      </Stack>
    </Paper>
  );
}

const GROUP_LABEL: Record<string, string> = {
  regime: "Regime", evidence_grade: "Evidence grade", reaction_state: "Reaction", conviction: "Conviction",
  setup: "Setup", bias_label: "Market bias", point_in_time: "Point in time",
};

function EntryModes({ r }: { r: Schemas["EntryModesReport"] }) {
  const [pop, setPop] = useState<"cards" | "setups">("cards");
  const rows = pop === "cards" ? r.cards : r.setups;
  const best = Math.max(...rows.filter((v) => v.plans > 0).map((v) => v.r_per_plan ?? -Infinity));
  return (
    <Paper variant="outlined">
      <Box sx={{ p: 2, pb: 0 }}>
        <Stack direction="row" spacing={2} sx={{ alignItems: "center" }}>
          <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>Entry modes (same plans, each way of filling)</Typography>
          <ToggleButtonGroup size="small" exclusive value={pop} onChange={(_, v) => v && setPop(v)}>
            <ToggleButton value="cards">Cards issued</ToggleButton>
            <ToggleButton value="setups">Every setup</ToggleButton>
          </ToggleButtonGroup>
        </Stack>
        <Typography variant="body2" sx={{ opacity: 0.75, mt: 0.5 }}>
          fixed: the zone as made · tolerance: top raised · follow: a pullback zone moves with EMA9 / VWAP until it fills · +guard:
          a close below VWAP or EMA21 cancels the wait · +confirm: the touching candle must close back above the zone. A run is a plan
          whose price went 2R beyond its worst fill; a false entry is a fill stopped before TP1. R per plan counts a missed entry as 0.
          Live uses <b>{r.live}</b>; change it on the Settings page only once a mode wins here over enough plans.
        </Typography>
      </Box>
      <Table size="small">
        <TableHead>
          <TableRow>
            <TableCell>Variant</TableCell><TableCell>Plans</TableCell><TableCell>Fills</TableCell><TableCell>Runs caught</TableCell>
            <TableCell>False entries</TableCell><TableCell>Win rate</TableCell><TableCell>R / fill</TableCell><TableCell>R / plan</TableCell><TableCell>Total R</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map((v) => (
            <TableRow key={v.name} selected={v.live}>
              <TableCell>{v.name}{v.live && <Chip size="small" label="live" sx={{ ml: 1 }} />}</TableCell>
              <TableCell sx={num0}>{v.plans}</TableCell>
              <TableCell sx={num0}>{v.fills} ({pct(v.fill_rate)})</TableCell>
              <TableCell sx={num0}>{v.caught} of {v.runs}</TableCell>
              <TableCell sx={num0}>{v.false_entries} ({pct(v.false_rate)})</TableCell>
              <TableCell sx={num0}>{pct(v.win_rate)}</TableCell>
              <TableCell sx={num0}>{fmtR(v.avg_r)}</TableCell>
              <TableCell sx={{ ...num0, fontWeight: v.plans > 0 && v.r_per_plan === best ? 700 : 400 }}>{fmtR(v.r_per_plan)}</TableCell>
              <TableCell sx={num0}>{fmtR(v.total_r)}</TableCell>
            </TableRow>
          ))}
          {rows.every((v) => v.plans === 0) && <TableRow><TableCell colSpan={9} sx={{ opacity: 0.7 }}>No priced plan yet (priced after 15:15).</TableCell></TableRow>}
        </TableBody>
      </Table>
    </Paper>
  );
}

export function MetricsPage() {
  const [end, setEnd] = useState(() => isoDay(new Date()));
  const [start, setStart] = useState(() => isoDay(new Date(Date.now() - 90 * 86_400_000)));
  const [replay, setReplay] = useState<number | null>(null);
  const [group, setGroup] = useState("regime");
  const query = { start, end, replay_id: replay };
  const key = [start, end, replay];
  const perf = useQuery({ queryKey: ["metrics", "perf", ...key], queryFn: async () => unwrap(await api.GET("/api/v1/metrics/performance", { params: { query } })) });
  const base = useQuery({ queryKey: ["metrics", "base", ...key], queryFn: async () => unwrap(await api.GET("/api/v1/metrics/baselines", { params: { query } })) });
  const brk = useQuery({ queryKey: ["metrics", "brk", ...key], queryFn: async () => unwrap(await api.GET("/api/v1/metrics/breakdowns", { params: { query } })) });
  const vet = useQuery({ queryKey: ["metrics", "vet", ...key], queryFn: async () => unwrap(await api.GET("/api/v1/metrics/vetoes", { params: { query } })) });
  const ent = useQuery({ queryKey: ["metrics", "entry", ...key], queryFn: async () => unwrap(await api.GET("/api/v1/metrics/entry-modes", { params: { query } })) });
  const p = perf.data;
  const err = perf.error ?? base.error ?? brk.error ?? vet.error;

  return (
    <Stack spacing={2}>
      <KillSwitch />
      <Stack direction="row" spacing={2} sx={{ alignItems: "center", flexWrap: "wrap" }} useFlexGap>
        <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>
          Metrics · {replay == null ? "live (paper: every card, taken or skipped)" : `replay #${replay}`}
        </Typography>
        {replay != null && <Button size="small" onClick={() => setReplay(null)}>Back to live</Button>}
        <TextField size="small" type="date" label="From" value={start} onChange={(e) => setStart(e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
        <TextField size="small" type="date" label="To" value={end} onChange={(e) => setEnd(e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
      </Stack>
      {err && <Alert severity="error">{err.message}</Alert>}

      {p && (
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Stack direction="row" spacing={4} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Stat label="Cards" value={`${p.cards}`} hint={`${p.expired} expired, ${p.missed ?? 0} missed, ${p.cancelled ?? 0} cancelled (no entry), ${p.open} open`} />
            <Stat label="Trades" value={`${p.performance.trades}`} />
            <Stat label="Expectancy (after costs)" value={fmtR(p.performance.expectancy)} hint={`before costs ${fmtR(p.performance.gross_expectancy)}`} />
            <Stat label="Win rate" value={pct(p.performance.win_rate)} />
            <Stat label="Profit factor" value={num(p.performance.profit_factor)} />
            <Stat label="Max drawdown" value={`${p.performance.max_drawdown.toFixed(2)} R`} />
            <Stat label="Total" value={fmtR(p.performance.total_r)} />
            {p.actual && (
              <Stat label="You (journal)" value={`${p.actual.taken} taken · ${fmtR(p.actual.avg_r)}`}
                hint={`${p.actual.skipped} skipped; P&L ₹${p.actual.pnl.toLocaleString("en-IN")} on ${p.actual.closed} closed`} />
            )}
          </Stack>
          {p.performance.equity.length > 1 ? (
            <Box sx={{ mt: 2 }}><EquityChart equity={p.performance.equity as [string, number][]} /></Box>
          ) : (
            <Typography variant="body2" sx={{ mt: 2, opacity: 0.7 }}>
              The equity curve appears after two closed trades. Results are in R after slippage (0.05% a side) and
              charges (brokerage, STT, exchange, SEBI, stamp, GST).
            </Typography>
          )}
        </Paper>
      )}

      {p && (
        <Stack direction={{ xs: "column", xl: "row" }} spacing={2}>
          <Paper variant="outlined" sx={{ p: 2, flex: 1, minWidth: 0 }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Go-live gates</Typography>
            <Table size="small">
              <TableBody>
                {p.gates.map((g) => (
                  <TableRow key={g.name}>
                    <TableCell sx={{ width: 32 }}>
                      {g.passed ? <CheckCircleIcon color="success" fontSize="small" titleAccess="passed" /> : <CancelIcon color="error" fontSize="small" titleAccess="not passed" />}
                    </TableCell>
                    <TableCell>{g.name}</TableCell>
                    <TableCell sx={{ opacity: 0.75 }}>{g.target}</TableCell>
                    <TableCell sx={{ ...num0, whiteSpace: "nowrap" }}>{g.value}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <Typography variant="caption" component="div" sx={{ opacity: 0.75, mt: 1 }}>
              {p.point_in_time.flagged === 0
                ? "Gates use every trade: none relies on a pre-cutoff LLM reading or an assumed timestamp."
                : `Gates use ${p.point_in_time.trades - p.point_in_time.flagged} of ${p.point_in_time.trades} trades: ` +
                  `${p.point_in_time.flagged} left out (${p.point_in_time.pre_cutoff} read by an LLM trained after the news, ` +
                  `${p.point_in_time.backfill_assumed} with an assumed news time). ` +
                  `Expectancy without them ${fmtR(p.point_in_time.without.expectancy)}.`}
            </Typography>
          </Paper>
          <Paper variant="outlined" sx={{ p: 2, flex: 1, minWidth: 0, overflowX: "auto" }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>By month</Typography>
            <Table size="small">
              <TableHead><TableRow><TableCell>Month</TableCell>{PERF_HEAD.map((h) => <TableCell key={h}>{h}</TableCell>)}</TableRow></TableHead>
              <TableBody>
                {Object.entries(p.months).map(([m, v]) => (
                  <TableRow key={m}><TableCell>{m}</TableCell><PerfCells p={v} /></TableRow>
                ))}
                {Object.keys(p.months).length === 0 && <TableRow><TableCell colSpan={8} sx={{ opacity: 0.7 }}>No closed trade yet.</TableCell></TableRow>}
              </TableBody>
            </Table>
          </Paper>
        </Stack>
      )}

      {base.data && (
        <Paper variant="outlined">
          <Box sx={{ p: 2, pb: 0 }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>System vs baselines and alternative scorers</Typography>
            <Typography variant="body2" sx={{ opacity: 0.75 }}>
              Same stored candidates, same battle plan, SL/TP logic and costs; 1 pick per side a day. Baselines skip the
              vetoes, so compare them with "A, no vetoes". Technical only ranks the news universe by T.
              {` ${base.data.candidates_priced} priced candidates.`}
            </Typography>
          </Box>
          <TableContainer>
            <Table size="small">
              <TableHead><TableRow><TableCell>Scorer</TableCell>{PERF_HEAD.map((h) => <TableCell key={h}>{h}</TableCell>)}</TableRow></TableHead>
              <TableBody>
                {Object.entries(base.data.scorers).map(([name, v]) => (
                  <TableRow key={name}><TableCell sx={{ fontWeight: name.startsWith("System") ? 600 : 400 }}>{name}</TableCell><PerfCells p={v} /></TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        </Paper>
      )}

      {brk.data && (
        <Paper variant="outlined">
          <Stack direction="row" sx={{ p: 2, pb: 0, alignItems: "center" }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>Cards by</Typography>
            <Select size="small" value={group} onChange={(e) => setGroup(e.target.value)}>
              {Object.keys(brk.data.groups).map((g) => <MenuItem key={g} value={g}>{GROUP_LABEL[g] ?? g}</MenuItem>)}
            </Select>
          </Stack>
          <Table size="small">
            <TableHead><TableRow><TableCell>{GROUP_LABEL[group] ?? group}</TableCell>{PERF_HEAD.map((h) => <TableCell key={h}>{h}</TableCell>)}</TableRow></TableHead>
            <TableBody>
              {Object.entries(brk.data.groups[group] ?? {}).map(([k, v]) => (
                <TableRow key={k} sx={{ opacity: v.enough ? 1 : 0.6 }}>
                  <TableCell>
                    {k}{!v.enough && <Tooltip title="Fewer than 30 trades: shown, not used for decisions"><span> *</span></Tooltip>}
                  </TableCell>
                  <PerfCells p={v} />
                </TableRow>
              ))}
              {Object.keys(brk.data.groups[group] ?? {}).length === 0 && <TableRow><TableCell colSpan={8} sx={{ opacity: 0.7 }}>No closed trade yet.</TableCell></TableRow>}
            </TableBody>
          </Table>
        </Paper>
      )}

      {vet.data && (
        <Paper variant="outlined">
          <Box sx={{ p: 2, pb: 0 }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Veto value (counterfactuals)</Typography>
            <Typography variant="body2" sx={{ opacity: 0.75 }}>
              What each veto rejected, as if issued: a setup counts once a day however many runs rejected it. A veto whose
              rejections average above +0.1 R over 50 or more is blocking winners and is flagged for review.
            </Typography>
          </Box>
          <Table size="small">
            <TableHead>
              <TableRow><TableCell>Veto</TableCell><TableCell>Rejected setups</TableCell><TableCell>Would have entered</TableCell><TableCell>Avg R</TableCell><TableCell>Total R</TableCell><TableCell /></TableRow>
            </TableHead>
            <TableBody>
              {vet.data.map((v) => (
                <TableRow key={v.n}>
                  <TableCell>{v.n < 90 ? `${v.n} ` : ""}{v.name.replaceAll("_", " ")}</TableCell>
                  <TableCell sx={num0}>{v.rejections}</TableCell>
                  <TableCell sx={num0}>{v.entered}</TableCell>
                  <TableCell sx={num0}>{fmtR(v.avg_r)}</TableCell>
                  <TableCell sx={num0}>{fmtR(v.total_r)}</TableCell>
                  <TableCell>{v.review && <Chip size="small" color="warning" label="review" />}</TableCell>
                </TableRow>
              ))}
              {vet.data.length === 0 && <TableRow><TableCell colSpan={6} sx={{ opacity: 0.7 }}>No priced rejection yet (priced after 15:15).</TableCell></TableRow>}
            </TableBody>
          </Table>
        </Paper>
      )}

      {ent.data && <EntryModes r={ent.data} />}

      <Latency />
      <Replays onView={(id) => setReplay(id)} />
    </Stack>
  );
}
