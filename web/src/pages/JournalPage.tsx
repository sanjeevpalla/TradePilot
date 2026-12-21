import { Fragment, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Chip, Collapse, IconButton, MenuItem, Paper, Select, Stack, Table, TableBody, TableCell,
  TableContainer, TableHead, TableRow, TextField, Tooltip, Typography,
} from "@mui/material";
import KeyboardArrowDownIcon from "@mui/icons-material/KeyboardArrowDown";
import KeyboardArrowUpIcon from "@mui/icons-material/KeyboardArrowUp";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtDay, fmtIst, fmtTime } from "../format";
import { CardDetail, CardStatusChip, fmtR } from "../components/CardDetail";

const isoDay = (d: Date) => d.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <Box>
      <Typography variant="caption" sx={{ opacity: 0.7 }}>{label}</Typography>
      <Typography variant="h6" sx={{ fontVariantNumeric: "tabular-nums" }}>{value}</Typography>
    </Box>
  );
}

function Row({ e }: { e: Schemas["JournalEntry"] }) {
  const [open, setOpen] = useState(false);
  const c = e.card;
  const j = e.journal;
  return (
    <Fragment>
      <TableRow hover onClick={() => setOpen(!open)} sx={{ cursor: "pointer" }}>
        <TableCell sx={{ width: 40 }}>
          <IconButton size="small" aria-label="details">
            {open ? <KeyboardArrowUpIcon fontSize="small" /> : <KeyboardArrowDownIcon fontSize="small" />}
          </IconButton>
        </TableCell>
        <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtDay(c.trading_day)}</TableCell>
        <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtTime(c.approved_at)}</TableCell>
        <TableCell sx={{ fontWeight: 600 }}>{c.symbol}</TableCell>
        <TableCell>{c.direction > 0 ? "Long" : "Short"}</TableCell>
        <TableCell>{c.conviction}</TableCell>
        <TableCell><CardStatusChip status={c.status} reason={c.cancel_reason} /></TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{fmtR(c.theoretical_r)}</TableCell>
        <TableCell sx={{ whiteSpace: "nowrap" }}>
          {j?.taken == null ? "–" : j.taken ? "Taken" : "Skipped"}
          {j?.source === "paper" && (
            <Tooltip title="Taken automatically at the tracker's fills (paper trading)">
              <Chip size="small" label="paper" sx={{ ml: 0.75 }} />
            </Tooltip>
          )}
        </TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>{fmtR(j?.r_multiple)}</TableCell>
        <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>
          {j?.pnl == null ? "–" : `₹${j.pnl.toLocaleString("en-IN")}`}
        </TableCell>
      </TableRow>
      <TableRow>
        <TableCell colSpan={11} sx={{ py: 0, borderBottom: open ? undefined : 0 }}>
          <Collapse in={open} unmountOnExit>
            <Box sx={{ pb: 2 }}>
              <Typography variant="body2" sx={{ mt: 1 }}>{c.why}</Typography>
              <Typography variant="caption" sx={{ opacity: 0.75 }}>
                Entry {c.entry_low} – {c.entry_high} · SL {c.sl} · targets {c.targets.join(" / ")} ({c.targets_basis}) · qty {c.qty}
              </Typography>
              <CardDetail c={c} />
            </Box>
          </Collapse>
        </TableCell>
      </TableRow>
    </Fragment>
  );
}

function Unmatched({ cards }: { cards: Schemas["TradeCardOut"][] }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["journal", "unmatched"],
    queryFn: async () => unwrap(await api.GET("/api/v1/journal/trades", { params: { query: { unmatched: true } } })),
    refetchInterval: 60_000,
  });
  const link = useMutation({
    mutationFn: async ({ t, card_id }: { t: Schemas["BrokerTradeOut"]; card_id: number | null }) =>
      unwrap(await api.POST("/api/v1/journal/trades/{broker}/{trade_id}/link", {
        params: { path: { broker: t.broker, trade_id: t.trade_id } }, body: { card_id },
      })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["journal"] }),
  });
  if (!q.data?.length) return null;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Kite fills today that match no card</Typography>
      <Typography variant="body2" sx={{ opacity: 0.75, mb: 1 }}>
        Link a fill to the card it belongs to, or mark it as a manual trade outside TradePilot.
      </Typography>
      {link.error && <Alert severity="error">{link.error.message}</Alert>}
      <Table size="small">
        <TableHead>
          <TableRow>
            <TableCell>Fill</TableCell><TableCell>Stock</TableCell><TableCell>Side</TableCell><TableCell>Qty</TableCell>
            <TableCell>Price</TableCell><TableCell>Link</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {q.data.map((t) => (
            <TableRow key={t.trade_id}>
              <TableCell>{fmtIst(t.fill_ts)}</TableCell><TableCell>{t.symbol}</TableCell><TableCell>{t.side}</TableCell>
              <TableCell>{t.qty}</TableCell><TableCell>{t.price}</TableCell>
              <TableCell>
                <Select<string> size="small" displayEmpty value="" disabled={link.isPending}
                  onChange={(e) => link.mutate({ t, card_id: e.target.value === "manual" ? null : Number(e.target.value) })}>
                  <MenuItem value="" disabled>choose…</MenuItem>
                  {cards.filter((c) => c.symbol === t.symbol).map((c) => (
                    <MenuItem key={c.id} value={String(c.id)}>card #{c.id} · {fmtIst(c.approved_at)}</MenuItem>
                  ))}
                  <MenuItem value="manual">manual trade (no card)</MenuItem>
                </Select>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Paper>
  );
}

export function JournalPage() {
  const [end, setEnd] = useState(() => isoDay(new Date()));
  const [start, setStart] = useState(() => isoDay(new Date(Date.now() - 30 * 86_400_000)));
  const q = useQuery({
    queryKey: ["journal", start, end],
    queryFn: async () => unwrap(await api.GET("/api/v1/journal", { params: { query: { start, end } } })),
  });
  // record-only cards (past the day's limits) were never trades: the History page shows them
  const rows = (q.data ?? []).filter((e) => !e.card.record_only);
  const closed = rows.filter((e) => e.card.theoretical_r != null);
  const theo = closed.reduce((s, e) => s + (e.card.theoretical_r ?? 0), 0);
  const taken = rows.filter((e) => e.journal?.taken);
  const actual = taken.reduce((s, e) => s + (e.journal?.r_multiple ?? 0), 0);
  const pnl = taken.reduce((s, e) => s + (e.journal?.pnl ?? 0), 0);
  const wins = closed.filter((e) => (e.card.theoretical_r ?? 0) > 0).length;

  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={2} sx={{ alignItems: "center" }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>Journal</Typography>
        <TextField size="small" type="date" label="From" value={start} onChange={(e) => setStart(e.target.value)}
          slotProps={{ inputLabel: { shrink: true } }} />
        <TextField size="small" type="date" label="To" value={end} onChange={(e) => setEnd(e.target.value)}
          slotProps={{ inputLabel: { shrink: true } }} />
      </Stack>
      {q.error && <Alert severity="error">{q.error.message}</Alert>}
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack direction="row" spacing={4} useFlexGap sx={{ flexWrap: "wrap" }}>
          <Stat label="Cards" value={String(rows.length)} />
          <Stat label="Closed (theoretical)" value={`${closed.length} · ${wins} won`} />
          <Stat label="Theoretical result" value={fmtR(theo)} />
          <Stat label="Taken" value={`${taken.length} of ${rows.length}`} />
          <Stat label="Actual result" value={taken.length ? fmtR(actual) : "–"} />
          <Stat label="Actual P&L" value={taken.length ? `₹${pnl.toLocaleString("en-IN", { maximumFractionDigits: 0 })}` : "–"} />
        </Stack>
        <Typography variant="caption" sx={{ display: "block", mt: 1, opacity: 0.7 }}>
          Theoretical: every card as if taken at the worst fill in the zone, an equal part booked at each target, SL
          trailing one target behind (to entry after TP1), stop assumed first when SL and a target fall in the same minute. Actual: your Kite fills (read-only).
          <Chip size="small" variant="outlined" label="before charges" sx={{ ml: 1 }} />
        </Typography>
      </Paper>
      <Unmatched cards={rows.map((e) => e.card).filter((c) => c.trading_day === isoDay(new Date()))} />
      <Paper variant="outlined">
        <TableContainer>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell />
                <TableCell>Date</TableCell>
                <TableCell>Issued</TableCell>
                <TableCell>Stock</TableCell>
                <TableCell>Side</TableCell>
                <TableCell>Conviction</TableCell>
                <TableCell>Status</TableCell>
                <TableCell>Theoretical</TableCell>
                <TableCell>You</TableCell>
                <TableCell>Actual R</TableCell>
                <TableCell>P&L</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((e) => <Row key={e.card.id} e={e} />)}
              {!q.isLoading && rows.length === 0 && (
                <TableRow>
                  <TableCell colSpan={11}>
                    <Typography sx={{ opacity: 0.7, py: 2 }}>No cards in this range.</Typography>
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
