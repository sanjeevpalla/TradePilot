import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Chip, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, ToggleButton,
  ToggleButtonGroup, Tooltip, Typography,
} from "@mui/material";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";
import { useTokens } from "../theme";
import { CandleChart, type Level } from "./CandleChart";

const CARD_STATUS_COLOR: Record<string, "default" | "info" | "success" | "error" | "warning"> = {
  new: "default", triggered: "info", target: "success", trail_stop: "success", sl: "error", break_even: "default",
  expired: "default", missed: "default", cancelled: "default", force_exit: "warning",
};
const CARD_STATUS_TEXT: Record<string, string> = {
  new: "waiting for entry", triggered: "in the entry zone", target: "all targets hit", sl: "stopped out",
  break_even: "break-even after TP1", trail_stop: "trailing stop after TP2+", expired: "expired (no entry)",
  missed: "missed (zone reached before you could act)", cancelled: "cancelled (no entry)",
  force_exit: "15:15 exit",
};
const TP = /^tp(\d)$/;
// why a card was cancelled before its entry (trade_card.cancel_reason)
const CANCEL_TEXT: Record<string, string> = {
  trend_guard: "cancelled: trend broke before the entry",
  trade_limit: "cancelled: the day's trades were taken",
  capital: "cancelled: no capital left in the pool",
};

export function cardStatusText(status: string, reason?: string | null): string {
  if (status === "cancelled" && reason && CANCEL_TEXT[reason]) return CANCEL_TEXT[reason];
  const m = TP.exec(status);
  if (m) {
    const k = Number(m[1]);
    return `TP${k} hit · SL at ${k === 1 ? "entry" : `TP${k - 1}`}`;
  }
  return CARD_STATUS_TEXT[status] ?? status;
}

export function CardStatusChip({ status, reason }: { status: string; reason?: string | null }) {
  const color = TP.test(status) ? "success" : (CARD_STATUS_COLOR[status] ?? "default");
  return <Chip size="small" color={color} label={cardStatusText(status, reason)} />;
}

// a card past the day's limits: issued and tracked, never a trade (trade_card.record_only)
const RECORD_TEXT: Record<string, string> = {
  trade_limit: "The day's trades were already taken: tracked for the record only, not to trade",
  card_limit: "The day's cards were already issued: tracked for the record only, not to trade",
  capital: "No capital was free in the pool: tracked for the record only, not to trade",
};

export function RecordOnlyChip({ reason }: { reason?: string | null }) {
  if (!reason) return null;
  return (
    <Tooltip title={RECORD_TEXT[reason] ?? "Tracked for the record only, not to trade"}>
      <Chip size="small" variant="outlined" color="secondary" label="record only" />
    </Tooltip>
  );
}

export const fmtR = (r: number | null | undefined) => (r == null ? "–" : `${r >= 0 ? "+" : ""}${r.toFixed(2)}R`);
const IST_DAY = (iso: string) => new Date(iso).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

function CardChart({ c }: { c: Schemas["TradeCardOut"] }) {
  const days = Math.max(1, Math.ceil((Date.now() - Date.parse(c.approved_at)) / 86_400_000) + 1);
  const interval = days <= 2 ? "1m" : "5m";
  const q = useQuery({
    queryKey: ["candles", c.symbol, interval, days],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/market/candles/{symbol}", {
        params: { path: { symbol: c.symbol }, query: { interval, days, limit: 10000 } },
      })),
    refetchInterval: days <= 2 ? 60_000 : false,
  });
  const tokens = useTokens();
  const bars = useMemo(() => (q.data ?? []).filter((b) => IST_DAY(b.ts) === c.trading_day), [q.data, c.trading_day]);
  const levels: Level[] = useMemo(() => [
    { price: c.entry_high, color: tokens.accent, title: "entry", dashed: true },
    { price: c.entry_low, color: tokens.accent, title: "entry", dashed: true },
    { price: c.sl, color: tokens.down, title: "SL" },
    ...c.targets.map((x, i) => ({ price: x, color: tokens.up, title: `TP${i + 1}`, dashed: i < c.targets.length - 1 })),
  ], [c, tokens]);
  if (q.error) return <Alert severity="error">{q.error.message}</Alert>;
  if (!q.isLoading && bars.length === 0)
    return <Typography variant="body2" sx={{ opacity: 0.7 }}>No candles recorded for {c.symbol} on {c.trading_day}.</Typography>;
  return <CandleChart candles={bars} intraday height={320} levels={levels} />;
}

export function CardDetail({ c }: { c: Schemas["TradeCardOut"] }) {
  const qc = useQueryClient();
  const j = useQuery({
    queryKey: ["card-journal", c.id],
    queryFn: async () => unwrap(await api.GET("/api/v1/cards/{card_id}/journal", { params: { path: { card_id: c.id } } })),
  });
  const [notes, setNotes] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: async (body: Schemas["JournalUpdate"]) =>
      unwrap(await api.PUT("/api/v1/cards/{card_id}/journal", { params: { path: { card_id: c.id } }, body })),
    onSuccess: (data) => {
      qc.setQueryData(["card-journal", c.id], data);
      qc.invalidateQueries({ queryKey: ["journal"] });
      setNotes(null);
    },
  });
  const jr = j.data?.journal;
  const taken = jr?.taken == null ? null : jr.taken ? "taken" : "skipped";

  return (
    <Stack spacing={2} sx={{ mt: 2 }}>
      <CardChart c={c} />
      <Stack direction={{ xs: "column", md: "row" }} spacing={3}>
        <Box sx={{ flex: 1 }}>
          <Typography variant="subtitle2" gutterBottom>Lifecycle (theoretical, from 1-minute candles)</Typography>
          <Stack spacing={0.5}>
            <Typography variant="body2">{fmtIst(c.approved_at)} · issued</Typography>
            {(j.data?.events ?? []).map((e) => (
              <Typography key={e.status} variant="body2">
                {fmtIst(e.ts)} · {cardStatusText(e.status, c.cancel_reason)}{e.price != null && ` at ${e.price}`}
              </Typography>
            ))}
            {c.theoretical_r != null && (
              <Typography variant="body2" sx={{ fontWeight: 600 }}>Result {fmtR(c.theoretical_r)} (equal parts at each target, SL trailing one behind)</Typography>
            )}
          </Stack>
        </Box>
        <Box sx={{ flex: 1 }}>
          <Typography variant="subtitle2" gutterBottom>Journal</Typography>
          <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
            <ToggleButtonGroup size="small" exclusive value={taken}
              onChange={(_, v) => v && save.mutate({ taken: v === "taken" })}>
              <ToggleButton value="taken">Taken</ToggleButton>
              <ToggleButton value="skipped">Skipped</ToggleButton>
            </ToggleButtonGroup>
            {jr?.source === "kite" && <Chip size="small" variant="outlined" label="fills from Kite" />}
          </Stack>
          {jr?.entry_fill != null && (
            <Typography variant="body2" sx={{ mt: 1 }}>
              In {jr.entry_qty} @ {jr.entry_fill} ({fmtIst(jr.entry_fill_ts)})
              {jr.exit_fill != null && ` · out ${jr.exit_qty} @ ${jr.exit_fill} (${fmtIst(jr.exit_fill_ts)})`}
              {jr.pnl != null && ` · P&L ₹${jr.pnl.toLocaleString("en-IN")} · ${fmtR(jr.r_multiple)}`}
            </Typography>
          )}
          <TextField size="small" fullWidth multiline minRows={2} sx={{ mt: 1 }} placeholder="Notes"
            value={notes ?? jr?.notes ?? ""} onChange={(e) => setNotes(e.target.value)} />
          {notes != null && notes !== (jr?.notes ?? "") && (
            <Button size="small" sx={{ mt: 0.5 }} onClick={() => save.mutate({ notes })} disabled={save.isPending}>
              Save notes
            </Button>
          )}
          {save.error && <Alert severity="error" sx={{ mt: 1 }}>{save.error.message}</Alert>}
        </Box>
      </Stack>
      {(j.data?.fills.length ?? 0) > 0 && (
        <Table size="small">
          <TableHead>
            <TableRow><TableCell>Fill</TableCell><TableCell>Side</TableCell><TableCell>Qty</TableCell><TableCell>Price</TableCell><TableCell>Match</TableCell></TableRow>
          </TableHead>
          <TableBody>
            {j.data!.fills.map((f) => (
              <TableRow key={f.trade_id}>
                <TableCell>{fmtIst(f.fill_ts)}</TableCell><TableCell>{f.side}</TableCell><TableCell>{f.qty}</TableCell>
                <TableCell>{f.price}</TableCell><TableCell>{f.match}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Stack>
  );
}
