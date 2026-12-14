import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Alert, Box, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField,
  ToggleButton, ToggleButtonGroup, Typography,
} from "@mui/material";
import { api, unwrap } from "../api/client";
import { CandleChart } from "../components/CandleChart";
import { useHealth } from "../components/Layout";
import { fmtInt, fmtPct, fmtPrice } from "../format";
import { useTokens } from "../theme";

const INTERVALS = ["1m", "5m", "15m", "1d"] as const;
type Interval = (typeof INTERVALS)[number];

export function MarketPage() {
  const tokens = useTokens();
  const [params, setParams] = useSearchParams();
  const symbol = params.get("symbol") ?? "NIFTY";
  const interval = (params.get("interval") as Interval | null) ?? "5m";
  const [filter, setFilter] = useState("");
  const health = useHealth();
  const live = health.data?.trading_day && health.data.feed.status === "up";

  const universe = useQuery({
    queryKey: ["universe"],
    queryFn: async () => unwrap(await api.GET("/api/v1/market/universe")),
    refetchInterval: live ? 5_000 : 60_000,
  });
  const candles = useQuery({
    queryKey: ["candles", symbol, interval],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/market/candles/{symbol}", { params: { path: { symbol }, query: { interval } } })),
    refetchInterval: live ? 5_000 : false, // the forming bar follows the live price
  });

  const rows = useMemo(() => {
    const f = filter.trim().toUpperCase();
    return (universe.data ?? []).filter((r) => !f || r.symbol.includes(f) || (r.name ?? "").toUpperCase().includes(f));
  }, [universe.data, filter]);
  const selected = universe.data?.find((r) => r.symbol === symbol);
  const select = (s: string) => setParams({ symbol: s, interval });

  return (
    <Stack direction={{ xs: "column", md: "row" }} spacing={2} sx={{ alignItems: "stretch" }}>
      <Paper variant="outlined" sx={{ width: { md: 380 }, flexShrink: 0 }}>
        <Box sx={{ p: 1.5 }}>
          <TextField size="small" fullWidth label="Filter" value={filter} onChange={(e) => setFilter(e.target.value)} />
          <Typography variant="caption" sx={{ opacity: 0.7 }}>
            {universe.data ? `${universe.data.filter((r) => r.kind === "EQ").length} F&O stocks · 12 indices` : ""}
            {live ? " · live" : " · market closed: last stored prices"}
          </Typography>
        </Box>
        {universe.error && <Alert severity="error">{universe.error.message}</Alert>}
        {universe.data?.length === 0 && (
          <Alert severity="info">The universe is built at 06:00 IST on trading days, or by the first backfill.</Alert>
        )}
        <TableContainer sx={{ maxHeight: "calc(100vh - 200px)" }}>
          <Table size="small" stickyHeader>
            <TableHead>
              <TableRow>
                <TableCell>Symbol</TableCell>
                <TableCell align="right">LTP</TableCell>
                <TableCell align="right">Chg</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((r) => (
                <TableRow key={r.symbol} hover selected={r.symbol === symbol} onClick={() => select(r.symbol)}
                  sx={{ cursor: "pointer" }}>
                  <TableCell>
                    <Typography variant="body2" sx={{ fontWeight: r.kind === "INDEX" ? 700 : 500 }}>
                      {r.symbol}
                    </Typography>
                  </TableCell>
                  <TableCell align="right" sx={{ fontVariantNumeric: "tabular-nums" }}>
                    {fmtPrice(r.ltp)}
                  </TableCell>
                  <TableCell align="right" sx={{ color: r.change_pct == null ? undefined : r.change_pct >= 0 ? tokens.up : tokens.down }}>
                    {fmtPct(r.change_pct)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      </Paper>

      <Paper variant="outlined" sx={{ flex: 1, p: 2, minWidth: 0 }}>
        <Stack direction="row" spacing={2} sx={{ alignItems: "center", mb: 1, flexWrap: "wrap" }} useFlexGap>
          <Typography variant="h6" sx={{ fontWeight: 700 }}>
            {symbol}
          </Typography>
          {selected?.name && <Typography sx={{ opacity: 0.7 }}>{selected.name}</Typography>}
          {selected?.future_symbol && (
            <Typography variant="body2" sx={{ opacity: 0.7 }}>
              fut {selected.future_symbol} · lot {fmtInt(selected.lot_size)}
            </Typography>
          )}
          <Box sx={{ flex: 1 }} />
          <ToggleButtonGroup size="small" exclusive value={interval}
            onChange={(_, v: Interval | null) => v && setParams({ symbol, interval: v })}>
            {INTERVALS.map((iv) => (
              <ToggleButton key={iv} value={iv}>
                {iv}
              </ToggleButton>
            ))}
          </ToggleButtonGroup>
        </Stack>
        {candles.error && <Alert severity="error">{candles.error.message}</Alert>}
        {candles.data?.length === 0 && (
          <Alert severity="info" sx={{ mb: 1 }}>
            No {interval} candles stored for {symbol} yet. They arrive with the backfill or the live session.
          </Alert>
        )}
        <CandleChart candles={candles.data ?? []} intraday={interval !== "1d"} fitKey={`${symbol}|${interval}`} />
        {candles.data && candles.data.length > 0 && (
          <Typography variant="caption" sx={{ opacity: 0.7 }}>
            {candles.data.length} candles · source {[...new Set(candles.data.map((c) => c.source))].join(", ")}
            {candles.data.some((c) => c.source === "live") ? " (live: forming bar from 1-minute candles and the last price)" : ""} · IST
          </Typography>
        )}
      </Paper>
    </Stack>
  );
}
