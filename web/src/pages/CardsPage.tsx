import { Fragment, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Chip, Collapse, IconButton, Paper, Stack, Table, TableBody, TableCell, TableContainer,
  TableHead, TableRow, ToggleButton, ToggleButtonGroup, Tooltip, Typography,
} from "@mui/material";
import KeyboardArrowDownIcon from "@mui/icons-material/KeyboardArrowDown";
import KeyboardArrowUpIcon from "@mui/icons-material/KeyboardArrowUp";
import CheckCircleRounded from "@mui/icons-material/CheckCircleRounded";
import TrendingUpRounded from "@mui/icons-material/TrendingUpRounded";
import TrendingDownRounded from "@mui/icons-material/TrendingDownRounded";
import { alpha, useTheme } from "@mui/material/styles";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";
import { BiasPanel } from "../components/BiasPanel";
import { WatchlistPanel } from "../components/WatchlistPanel";
import { CardDetail, CardStatusChip, RecordOnlyChip, fmtR } from "../components/CardDetail";
import { GradeChip } from "./EventsPage";

const CONVICTION_COLOR: Record<string, "success" | "warning" | "default"> = { High: "success", Medium: "warning", Low: "default" };
const inr = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: 2 });

/** Whole shares booked at each target: equal parts, the odd shares on the first targets (as in Telegram). */
function targetParts(qty: number, n: number): number[] {
  if (n <= 0) return [];
  const base = Math.floor(qty / n), extra = qty % n;
  return Array.from({ length: n }, (_, i) => base + (i < extra ? 1 : 0));
}

type Tone = "primary" | "error" | "success" | "neutral";

/** One price level of the battle plan: a tinted tile with a label, the value and a note. */
// The sizing limit that set a card's quantity (app/strategy/plan.py position_size): [short label, why]
const CAPPED_BY: Record<string, [string, string]> = {
  risk: ["set by risk", "Risk per trade decided: capital × risk % ÷ R. The other limits allow more"],
  margin: ["set by MIS margin", "Position value capped at capital × MIS leverage"],
  liquidity: ["set by liquidity", "Capped at 1% of the stock's average 5-minute traded value, so the order does not move the price"],
  pool_share: ["set by pool share", "Capped at this card's share of the pool: capital × pool leverage ÷ the day's trades (pool split)"],
  capital: ["set by capital pool", "Capped by what open trades leave of the capital pool (capital × pool leverage)"],
};

function Level({ label, value, sub, shares, note, tone = "neutral", done, wide }: {
  label: string; value: string; sub?: string; shares?: string; note?: [string, string]; tone?: Tone;
  done?: boolean; wide?: boolean;
}) {
  const theme = useTheme();
  const main = tone === "neutral" ? theme.palette.text.secondary : theme.palette[tone].main;
  return (
    <Box sx={{
      gridColumn: wide ? { sm: "span 2" } : undefined, p: 1.25, borderRadius: "12px", border: 1,
      borderColor: alpha(main, done ? 0.6 : 0.2), bgcolor: alpha(main, done ? 0.16 : 0.06),
    }}>
      <Stack direction="row" sx={{ alignItems: "center", gap: 0.5 }}>
        <Typography variant="overline" sx={{ color: "text.secondary", lineHeight: 1.4 }}>{label}</Typography>
        {done && <CheckCircleRounded sx={{ fontSize: 14, color: main }} />}
      </Stack>
      <Typography sx={{
        fontVariantNumeric: "tabular-nums", fontWeight: 750, fontSize: 21, letterSpacing: "-0.01em", lineHeight: 1.3,
        color: tone === "neutral" ? "text.primary" : tone === "primary" ? (theme.palette.mode === "dark" ? "primary.light" : "primary.main") : main,
      }}>{value}</Typography>
      {shares && (
        <Typography sx={{ fontWeight: 700, fontSize: 14, color: main, fontVariantNumeric: "tabular-nums", mt: 0.25 }}>
          {shares}
        </Typography>
      )}
      {sub && <Typography variant="caption" sx={{ color: "text.secondary", display: "block", fontSize: 12.5 }}>{sub}</Typography>}
      {note && (
        <Tooltip title={note[1]}>
          <Typography variant="caption" sx={{
            color: "text.secondary", display: "inline-block", fontSize: 12.5, cursor: "help",
            textDecoration: "underline dotted", textUnderlineOffset: "3px",
          }}>{note[0]}</Typography>
        </Tooltip>
      )}
    </Box>
  );
}

function Meta({ items }: { items: (string | null | false)[] }) {
  return (
    <Stack direction="row" useFlexGap sx={{ flexWrap: "wrap", columnGap: 1.5, rowGap: 0.5, color: "text.secondary" }}>
      {items.filter(Boolean).map((x, i) => <Typography key={i} variant="caption">{x}</Typography>)}
    </Stack>
  );
}

/** The full card. ``history``: a past card (Card history page), so no "Seen" button: marking it seen now
 * would record a false reaction time (latency metrics). */
export function Card({ c, history = false }: { c: Schemas["TradeCardOut"]; history?: boolean }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const seen = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST("/api/v1/cards/{card_id}/seen", { params: { path: { card_id: c.id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["cards"] }),
  });
  const long = c.direction > 0;
  const worst = long ? c.entry_high : c.entry_low;
  const rr = (x: number) => `${(Math.abs(x - worst) / c.r).toFixed(1)}R`;
  const parts = targetParts(c.qty, c.targets.length);
  return (
    <Paper variant="outlined" sx={{
      p: { xs: 2, md: 2.5 }, position: "relative", overflow: "hidden",
      "&::before": {
        content: '""', position: "absolute", inset: "0 auto 0 0", width: 3,
        bgcolor: long ? "success.main" : "error.main",
      },
    }}>
      <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: "center", flexWrap: "wrap" }}>
        <Typography variant="h5" sx={{ fontWeight: 750, mr: 0.5 }}>{c.symbol}</Typography>
        <Chip label={long ? "Long" : "Short"} color={long ? "success" : "error"}
          icon={long ? <TrendingUpRounded /> : <TrendingDownRounded />} />
        <Chip variant="outlined" label={c.setup === "breakout" ? "Breakout" : "Pullback to EMA9 / VWAP"} />
        <Chip color={CONVICTION_COLOR[c.conviction]} label={`${c.conviction} conviction`} />
        <GradeChip grade={c.evidence_grade} />
        {c.late && (
          <Tooltip title="Moved more than 2 ATR with the news before the card (S halved and conviction Low only when T does not confirm)">
            <Chip size="small" color="warning" variant="outlined" label="late" />
          </Tooltip>
        )}
        <Box sx={{ flex: 1 }} />
        <RecordOnlyChip reason={c.record_only} />
        <CardStatusChip status={c.status} reason={c.cancel_reason} />
        {c.theoretical_r != null && (
          <Typography sx={{ fontWeight: 700, fontVariantNumeric: "tabular-nums",
            color: c.theoretical_r > 0 ? "success.light" : c.theoretical_r < 0 ? "error.light" : "text.primary" }}>
            {fmtR(c.theoretical_r)}
          </Typography>
        )}
        {c.seen_at ? (
          <Typography variant="caption" sx={{ opacity: 0.7 }}>seen {fmtIst(c.seen_at)}</Typography>
        ) : history ? null : (
          <Button size="small" variant="contained" onClick={() => seen.mutate()} disabled={seen.isPending}>
            Seen
          </Button>
        )}
      </Stack>
      <Typography sx={{ mt: 1.25, color: "text.primary", opacity: 0.88, maxWidth: 1100 }}>
        {c.why}
        {c.why_source === "template" && (
          <Tooltip title="Written from the card's numbers (the LLM sentence was off, slow or not grounded)">
            <Typography component="span" variant="caption" sx={{ ml: 1, opacity: 0.6 }}>template</Typography>
          </Tooltip>
        )}
      </Typography>
      <Box sx={{
        mt: 2, display: "grid", gap: 1, gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))",
      }}>
        <Level wide tone="primary" label="Entry zone" value={`${inr(c.entry_low)} – ${inr(c.entry_high)}`}
          sub={c.entry_from ? `entry ${fmtIst(c.entry_from)} – ${fmtIst(c.valid_until)}`
            : `valid until ${fmtIst(c.valid_until)}`} />
        <Level tone="error" label="Stop-loss" value={inr(c.sl)} sub={`R = ${inr(c.r)} / share`} />
        {c.targets.map((x, i) => (
          <Level key={i} tone="success" done={i < c.targets_hit} label={`TP${i + 1} · ${rr(x)}`} value={inr(x)}
            shares={`${c.direction > 0 ? "Sell" : "Buy"} ${parts[i].toLocaleString("en-IN")} shares`}
            sub={`then SL to ${i === 0 ? "entry" : `TP${i}`}`} />
        ))}
        <Level label={`Quantity · ${c.direction > 0 ? "buy" : "sell"}`} value={c.qty.toLocaleString("en-IN")}
          sub={`risk ₹${inr(c.risk_amount)} (${c.risk_pct}%)`}
          note={c.qty_capped_by ? CAPPED_BY[c.qty_capped_by] : undefined} />
        {c.capital_free != null && (
          <Level label="Value" value={`₹${inr(c.qty * (c.direction > 0 ? c.entry_high : c.entry_low))}`}
            sub={`of ₹${inr(c.capital_free)} free`} />
        )}
      </Box>
      <Stack spacing={0.5} sx={{ mt: 1.5 }}>
        <Meta items={[
          `ladder ends at ${c.targets_basis}`, "the stop moves up after each target",
          `flat by ${fmtIst(c.force_exit_at)}`,
        ]} />
        <Meta items={[
          `S ${c.s.toFixed(2)}`, `T ${c.t.toFixed(2)}`, `Score ${c.score.toFixed(2)}`, `bias ${c.bias_label ?? "n/a"}`,
          `regime ${c.regime ?? "n/a"}`, `reaction ${c.reaction_state ?? "n/a"}`, `issued ${fmtIst(c.approved_at)}`,
        ]} />
      </Stack>
      <Button size="small" sx={{ mt: 1, ml: -1 }} onClick={() => setOpen(!open)}
        endIcon={open ? <KeyboardArrowUpIcon /> : <KeyboardArrowDownIcon />}>
        Chart & journal
      </Button>
      <Collapse in={open} unmountOnExit>
        <CardDetail c={c} />
      </Collapse>
    </Paper>
  );
}

const STATUS_COLOR: Record<string, "success" | "error" | "default" | "warning"> = {
  card: "success", vetoed: "error", not_selected: "default", no_technicals: "warning", excluded: "warning",
};

function CandidateRow({ c }: { c: Schemas["CandidateOut"] }) {
  const [open, setOpen] = useState(false);
  return (
    <Fragment>
      <TableRow hover onClick={() => setOpen(!open)} sx={{ cursor: "pointer" }}>
        <TableCell sx={{ width: 40 }}>
          <IconButton size="small" aria-label="vetoes">
            {open ? <KeyboardArrowUpIcon fontSize="small" /> : <KeyboardArrowDownIcon fontSize="small" />}
          </IconButton>
        </TableCell>
        <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtIst(c.ts)}</TableCell>
        <TableCell sx={{ fontWeight: 600 }}>{c.symbol}</TableCell>
        <TableCell>{c.direction > 0 ? "Long" : c.direction < 0 ? "Short" : "–"}</TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{c.s.toFixed(2)}</TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{c.t == null ? "–" : c.t.toFixed(2)}</TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{c.score == null ? "–" : c.score.toFixed(2)}</TableCell>
        <TableCell><GradeChip grade={c.evidence_grade} /></TableCell>
        <TableCell><Chip size="small" color={STATUS_COLOR[c.status]} label={c.status.replace("_", " ")} /></TableCell>
        <TableCell>{c.reason}</TableCell>
        <TableCell sx={{ whiteSpace: "nowrap" }}>
          {c.theoretical_outcome ? `${c.theoretical_outcome.replace("_", " ")} ${fmtR(c.theoretical_r)}` : "–"}
        </TableCell>
      </TableRow>
      <TableRow>
        <TableCell colSpan={11} sx={{ py: 0 }}>
          <Collapse in={open} unmountOnExit>
            <Stack direction="row" spacing={0.5} useFlexGap sx={{ flexWrap: "wrap", my: 1 }}>
              {c.veto_results.length === 0 && (
                <Typography variant="body2" sx={{ opacity: 0.7 }}>Not taken through the vetoes: {c.reason}</Typography>
              )}
              {c.veto_results.map((v) => {
                const r = v as { n: number; name: string; action: string; reason: string };
                const color = r.action === "reject" ? "error" : r.action === "modify" ? "warning" : r.action === "off" ? "default" : "success";
                return (
                  <Tooltip key={r.n} title={r.reason || "pass"}>
                    <Chip size="small" variant={r.action === "pass" ? "outlined" : "filled"} color={color}
                      label={`${r.n} ${r.name.replace("_", " ")}`} />
                  </Tooltip>
                );
              })}
            </Stack>
          </Collapse>
        </TableCell>
      </TableRow>
    </Fragment>
  );
}

export function CardsPage() {
  const [filter, setFilter] = useState<"latest" | "all">("latest");
  const cards = useQuery({
    queryKey: ["cards"],
    queryFn: async () => unwrap(await api.GET("/api/v1/cards")),
    refetchInterval: 60_000, // live updates come over the WebSocket
  });
  const cands = useQuery({
    queryKey: ["candidates"],
    queryFn: async () => unwrap(await api.GET("/api/v1/candidates", { params: { query: { limit: 1000 } } })),
    refetchInterval: 30_000,
  });
  const ks = useQuery({
    queryKey: ["strategy-state"],
    queryFn: async () => unwrap(await api.GET("/api/v1/strategy/state")),
    refetchInterval: 60_000,
  });
  const guard = useQuery({
    queryKey: ["strategy-guard"],
    queryFn: async () => unwrap(await api.GET("/api/v1/strategy/guard")),
    refetchInterval: 30_000,
  });
  const all = cands.data ?? [];
  const shown = filter === "all" ? all : all.filter((c, i) => all.findIndex((x) => x.symbol === c.symbol) === i);

  return (
    <Stack spacing={2}>
      {ks.data?.paused && (
        <Alert severity="error">
          New cards are paused by the kill switch: {ks.data.reason}. Review and resume on the Metrics page.
        </Alert>
      )}
      {guard.data?.paused && (
        <Alert severity="warning">
          New cards are paused: {guard.data.reasons.join("; ")}. They resume by themselves once this is fixed.
        </Alert>
      )}
      {guard.data && !guard.data.in_session && guard.data.reasons.length > 0 && (
        <Alert severity="info">Before the session: {guard.data.reasons.join("; ")}.</Alert>
      )}
      <BiasPanel />
      <WatchlistPanel />
      {cards.error && <Alert severity="error">{cards.error.message}</Alert>}
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
        Trade Cards {cards.data && `· ${cards.data.trading_day}`}
      </Typography>
      {cards.data?.cards.map((c) => <Card key={c.id} c={c} />)}
      {cards.data && cards.data.cards.length === 0 && (
        <Typography sx={{ opacity: 0.7 }}>
          No card today. A card needs news (|S| ≥ 0.30) and the chart (|T| ≥ 0.20) to agree, and every veto to pass.
          "No trade" is a valid result.
        </Typography>
      )}

      <Stack direction="row" sx={{ alignItems: "center", pt: 1 }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>Candidates today</Typography>
        <ToggleButtonGroup size="small" exclusive value={filter} onChange={(_, v) => v && setFilter(v)}>
          <ToggleButton value="latest">Latest per stock</ToggleButton>
          <ToggleButton value="all">Every run</ToggleButton>
        </ToggleButtonGroup>
      </Stack>
      <Paper variant="outlined">
        <TableContainer>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell />
                <TableCell>Run</TableCell>
                <TableCell>Stock</TableCell>
                <TableCell>Side</TableCell>
                <TableCell>S</TableCell>
                <TableCell>T</TableCell>
                <TableCell>Score</TableCell>
                <TableCell>Grade</TableCell>
                <TableCell>Result</TableCell>
                <TableCell>Why it stopped</TableCell>
                <TableCell>
                  <Tooltip title="What the battle plan would have done, priced after the 15:15 exit (veto counterfactual)">
                    <span>If taken</span>
                  </Tooltip>
                </TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {shown.map((c) => <CandidateRow key={c.id} c={c} />)}
              {!cands.isLoading && shown.length === 0 && (
                <TableRow>
                  <TableCell colSpan={11}>
                    <Typography sx={{ opacity: 0.7, py: 2 }}>
                      No pipeline run yet today. Runs start at every 5-minute candle close in session (Kite login needed).
                    </Typography>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </TableContainer>
      </Paper>
    </Stack>
  );
}
