import { Fragment, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Alert, Box, Chip, Collapse, IconButton, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableContainer,
  TableHead, TableRow, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography,
} from "@mui/material";
import KeyboardArrowDownIcon from "@mui/icons-material/KeyboardArrowDown";
import KeyboardArrowUpIcon from "@mui/icons-material/KeyboardArrowUp";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtDay, fmtTime } from "../format";
import { CardStatusChip, RecordOnlyChip, fmtR } from "../components/CardDetail";
import { GradeChip } from "./EventsPage";
import { Card } from "./CardsPage";

type Entry = Schemas["JournalEntry"];
type Outcome = "won" | "lost" | "flat" | "no_entry" | "open";
type ResultFilter = "all" | "won" | "lost" | "no_entry" | "open";
type KindFilter = "all" | "trades" | "record";

const isoDay = (d: Date) => d.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const inr = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: 2 });
const NO_ENTRY = new Set(["expired", "missed", "cancelled"]);

/** A card's theoretical result, as the Cards page and the Journal count it. */
function outcome(c: Schemas["TradeCardOut"]): Outcome {
  if (c.theoretical_r == null) return NO_ENTRY.has(c.status) ? "no_entry" : "open";
  if (NO_ENTRY.has(c.status)) return "no_entry";
  return c.theoretical_r > 0 ? "won" : c.theoretical_r < 0 ? "lost" : "flat";
}

const rColor = (r: number | null | undefined) =>
  r == null || r === 0 ? "text.primary" : r > 0 ? "success.main" : "error.main";

function Stat({ label, value, color }: { label: string; value: string; color?: string }) {
  return (
    <Box>
      <Typography variant="caption" sx={{ opacity: 0.7 }}>{label}</Typography>
      <Typography variant="h6" sx={{ fontVariantNumeric: "tabular-nums", color }}>{value}</Typography>
    </Box>
  );
}

/** The end-of-day explanation of a card: served once the market has closed on its day. */
function Debrief({ id }: { id: number }) {
  const q = useQuery({
    queryKey: ["debrief", id],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/cards/{card_id}/debrief", { params: { path: { card_id: id } } })),
    staleTime: 10 * 60_000,
  });
  if (q.isLoading) return <Typography variant="body2" sx={{ opacity: 0.7 }}>Loading the day's explanation…</Typography>;
  if (q.error) return <Alert severity="error">{q.error.message}</Alert>;
  const d = q.data;
  if (!d) return null;
  if (!d.available) return <Alert severity="info">{d.note}</Alert>;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 700, mb: 1 }}>{d.headline}</Typography>
      <Box sx={{ display: "grid", gap: 2, gridTemplateColumns: { xs: "1fr", md: "1fr 1fr" } }}>
        {d.sections.map((sec) => (
          <Box key={sec.title}>
            <Typography variant="overline" sx={{ color: "text.secondary", lineHeight: 1.6 }}>{sec.title}</Typography>
            <Box component="ul" sx={{ m: 0, pl: 2.5 }}>
              {sec.items.map((it, i) => (
                <Typography component="li" variant="body2" key={i} sx={{ mb: 0.25 }}>{it}</Typography>
              ))}
            </Box>
          </Box>
        ))}
      </Box>
      {d.takeaways.length > 0 && (
        <Alert severity="info" icon={false} sx={{ mt: 2 }}>
          <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>Takeaways</Typography>
          <Box component="ul" sx={{ m: 0, pl: 2.5 }}>
            {d.takeaways.map((t, i) => <Typography component="li" variant="body2" key={i}>{t}</Typography>)}
          </Box>
        </Alert>
      )}
    </Paper>
  );
}

function Row({ e }: { e: Entry }) {
  const [open, setOpen] = useState(false);
  const c = e.card;
  const j = e.journal;
  const long = c.direction > 0;
  return (
    <Fragment>
      <TableRow hover onClick={() => setOpen(!open)} sx={{ cursor: "pointer", "& > td": { borderBottom: open ? 0 : undefined } }}>
        <TableCell sx={{ width: 40 }}>
          <IconButton size="small" aria-label="card details">
            {open ? <KeyboardArrowUpIcon fontSize="small" /> : <KeyboardArrowDownIcon fontSize="small" />}
          </IconButton>
        </TableCell>
        <TableCell sx={{ whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>{fmtTime(c.approved_at)}</TableCell>
        <TableCell sx={{ fontWeight: 650 }}>{c.symbol}</TableCell>
        <TableCell>
          <Chip size="small" variant="outlined" color={long ? "success" : "error"} label={long ? "Long" : "Short"} />
        </TableCell>
        <TableCell>{c.setup === "breakout" ? "Breakout" : "Pullback"}</TableCell>
        <TableCell>{c.conviction}</TableCell>
        <TableCell><GradeChip grade={c.evidence_grade} /></TableCell>
        <TableCell sx={{ whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>
          {inr(c.entry_low)} – {inr(c.entry_high)}
        </TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{inr(c.sl)}</TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{c.targets.length ? inr(c.targets[0]) : "–"}</TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{c.qty.toLocaleString("en-IN")}</TableCell>
        <TableCell>
          <Stack direction="row" spacing={0.5} useFlexGap sx={{ flexWrap: "wrap" }}>
            <CardStatusChip status={c.status} reason={c.cancel_reason} />
            <RecordOnlyChip reason={c.record_only} />
          </Stack>
        </TableCell>
        <TableCell sx={{ fontWeight: 700, fontVariantNumeric: "tabular-nums", color: rColor(c.theoretical_r) }}>
          {fmtR(c.theoretical_r)}
        </TableCell>
        <TableCell sx={{ whiteSpace: "nowrap" }}>
          {j?.taken == null ? "–" : j.taken ? "Taken" : "Skipped"}
          {j?.source === "paper" && <Chip size="small" label="paper" sx={{ ml: 0.75 }} />}
        </TableCell>
      </TableRow>
      <TableRow>
        <TableCell colSpan={14} sx={{ py: 0, borderBottom: open ? undefined : 0 }}>
          <Collapse in={open} unmountOnExit>
            <Stack spacing={1.5} sx={{ py: 1.5 }}>
              <Debrief id={c.id} />
              <Card c={c} history />
            </Stack>
          </Collapse>
        </TableCell>
      </TableRow>
    </Fragment>
  );
}

function Day({ day, entries }: { day: string; entries: Entry[] }) {
  const trades = entries.filter((e) => !e.card.record_only);
  const record = entries.length - trades.length;
  const closed = trades.filter((e) => e.card.theoretical_r != null);
  const total = closed.reduce((s, e) => s + (e.card.theoretical_r ?? 0), 0);
  const won = trades.filter((e) => outcome(e.card) === "won").length;
  const lost = trades.filter((e) => outcome(e.card) === "lost").length;
  return (
    <Paper variant="outlined">
      <Stack direction="row" spacing={1.5} useFlexGap
        sx={{ alignItems: "center", flexWrap: "wrap", px: 2, py: 1.25, borderBottom: 1, borderColor: "divider" }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>{fmtDay(day)}</Typography>
        <Typography variant="body2" sx={{ color: "text.secondary" }}>
          {entries.length} card{entries.length === 1 ? "" : "s"}
          {won + lost > 0 && ` · ${won} won · ${lost} lost`}
          {record > 0 && ` · ${record} record only`}
        </Typography>
        <Box sx={{ flex: 1 }} />
        {closed.length > 0 && (
          <Tooltip title="Theoretical result of the day's closed cards, record-only ones left out (before charges)">
            <Typography sx={{ fontWeight: 700, fontVariantNumeric: "tabular-nums", color: rColor(total) }}>
              {fmtR(total)}
            </Typography>
          </Tooltip>
        )}
      </Stack>
      <TableContainer>
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell />
              <TableCell>Issued</TableCell>
              <TableCell>Stock</TableCell>
              <TableCell>Side</TableCell>
              <TableCell>Setup</TableCell>
              <TableCell>Conviction</TableCell>
              <TableCell>Grade</TableCell>
              <TableCell>Entry zone</TableCell>
              <TableCell>SL</TableCell>
              <TableCell>TP1</TableCell>
              <TableCell>Qty</TableCell>
              <TableCell>Status</TableCell>
              <TableCell>Result</TableCell>
              <TableCell>You</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {entries.map((e) => <Row key={e.card.id} e={e} />)}
          </TableBody>
        </Table>
      </TableContainer>
    </Paper>
  );
}

export function HistoryPage() {
  const [end, setEnd] = useState(() => isoDay(new Date()));
  const [start, setStart] = useState(() => isoDay(new Date(Date.now() - 90 * 86_400_000)));
  const [side, setSide] = useState<"all" | "long" | "short">("all");
  const [result, setResult] = useState<ResultFilter>("all");
  const [kind, setKind] = useState<KindFilter>("all");
  const [symbol, setSymbol] = useState("");
  const q = useQuery({
    queryKey: ["journal", start, end],
    queryFn: async () => unwrap(await api.GET("/api/v1/journal", { params: { query: { start, end } } })),
    refetchInterval: 60_000,
  });

  const rows = useMemo(() => {
    const sym = symbol.trim().toUpperCase();
    return (q.data ?? []).filter((e) => {
      const c = e.card;
      if (side !== "all" && (c.direction > 0) !== (side === "long")) return false;
      if (sym && !c.symbol.includes(sym)) return false;
      if (kind !== "all" && Boolean(c.record_only) !== (kind === "record")) return false;
      if (result === "all") return true;
      const o = outcome(c);
      return result === "won" ? o === "won" : result === "lost" ? o === "lost" : o === result;
    });
  }, [q.data, side, result, symbol, kind]);

  // Newest day first; within a day, in the order the cards were issued.
  const days = useMemo(() => {
    const by = new Map<string, Entry[]>();
    for (const e of rows) by.set(e.card.trading_day, [...(by.get(e.card.trading_day) ?? []), e]);
    return [...by.entries()]
      .sort(([a], [b]) => b.localeCompare(a))
      .map(([day, es]) => [day, es.sort((x, y) => x.card.approved_at.localeCompare(y.card.approved_at))] as const);
  }, [rows]);

  const trades = rows.filter((e) => !e.card.record_only);
  const record = rows.filter((e) => e.card.record_only);
  const closed = trades.filter((e) => e.card.theoretical_r != null && !NO_ENTRY.has(e.card.status));
  const won = closed.filter((e) => outcome(e.card) === "won").length;
  const lost = closed.filter((e) => outcome(e.card) === "lost").length;
  const total = trades.reduce((s, e) => s + (e.card.theoretical_r ?? 0), 0);
  const recordTotal = record.reduce((s, e) => s + (e.card.theoretical_r ?? 0), 0);
  const badRange = start > end;

  return (
    <Stack spacing={2}>
      <Stack direction={{ xs: "column", md: "row" }} spacing={1.5} useFlexGap sx={{ alignItems: { md: "center" }, flexWrap: "wrap" }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>Card history</Typography>
        <TextField size="small" label="Stock" value={symbol} onChange={(e) => setSymbol(e.target.value)} sx={{ width: 130 }} />
        <ToggleButtonGroup size="small" exclusive value={side} onChange={(_, v) => v && setSide(v)}>
          <ToggleButton value="all">All</ToggleButton>
          <ToggleButton value="long">Long</ToggleButton>
          <ToggleButton value="short">Short</ToggleButton>
        </ToggleButtonGroup>
        <TextField select size="small" label="Result" value={result} sx={{ width: 140 }}
          onChange={(e) => setResult(e.target.value as ResultFilter)}>
          <MenuItem value="all">All</MenuItem>
          <MenuItem value="won">Won</MenuItem>
          <MenuItem value="lost">Lost</MenuItem>
          <MenuItem value="no_entry">No entry</MenuItem>
          <MenuItem value="open">Open</MenuItem>
        </TextField>
        <TextField select size="small" label="Cards" value={kind} sx={{ width: 150 }}
          onChange={(e) => setKind(e.target.value as KindFilter)}>
          <MenuItem value="all">All</MenuItem>
          <MenuItem value="trades">Trades</MenuItem>
          <MenuItem value="record">Record only</MenuItem>
        </TextField>
        <TextField size="small" type="date" label="From" value={start} onChange={(e) => setStart(e.target.value)}
          slotProps={{ inputLabel: { shrink: true } }} />
        <TextField size="small" type="date" label="To" value={end} onChange={(e) => setEnd(e.target.value)}
          slotProps={{ inputLabel: { shrink: true } }} />
      </Stack>
      {badRange && <Alert severity="warning">"From" is after "To".</Alert>}
      {q.error && !badRange && <Alert severity="error">{q.error.message}</Alert>}

      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack direction="row" spacing={4} useFlexGap sx={{ flexWrap: "wrap" }}>
          <Stat label="Cards" value={String(rows.length)} />
          <Stat label="Days with cards" value={String(days.length)} />
          <Stat label="Entered and closed" value={`${closed.length} · ${won} won · ${lost} lost`} />
          <Stat label="Win rate" value={won + lost ? `${Math.round((100 * won) / (won + lost))}%` : "–"} />
          <Stat label="Theoretical result" value={fmtR(total)} color={rColor(total)} />
          {record.length > 0 && (
            <Stat label={`Record only (${record.length})`} value={fmtR(recordTotal)} color={rColor(recordTotal)} />
          )}
        </Stack>
        <Typography variant="caption" sx={{ display: "block", mt: 1, opacity: 0.7 }}>
          Every live card, as if taken at the worst fill in the zone (equal parts at each target, SL trailing one
          behind). Record-only cards came past the day's limits (trades taken, no capital free): tracked the same
          way but never trades, so they are counted apart. Click a card for the day's explanation (after the close), its chart, lifecycle and journal.
          <Chip size="small" variant="outlined" label="before charges" sx={{ ml: 1 }} />
        </Typography>
      </Paper>

      {days.map(([day, es]) => <Day key={day} day={day} entries={es} />)}
      {!q.isLoading && !badRange && days.length === 0 && (
        <Typography sx={{ opacity: 0.7 }}>No cards in this range{rows.length !== (q.data?.length ?? 0) ? " with these filters" : ""}.</Typography>
      )}
    </Stack>
  );
}
