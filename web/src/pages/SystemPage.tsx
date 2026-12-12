import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Paper, Stack, Table, TableBody, TableCell,
  TableContainer, TableHead, TableRow, Tooltip, Typography,
} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import { api, unwrap, type Schemas } from "../api/client";
import { useHealth } from "../components/Layout";
import { StatusChip } from "../components/StatusChip";
import { fmtAgo, fmtInt, fmtIst } from "../format";

function Tile({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Paper variant="outlined" sx={{ p: 2, flex: "1 1 220px", minWidth: 220 }}>
      <Typography variant="overline" sx={{ opacity: 0.7 }}>
        {title}
      </Typography>
      <Box sx={{ mt: 0.5 }}>{children}</Box>
    </Paper>
  );
}

function BrokerTile({ b }: { b: Schemas["BrokerSessionStatus"] }) {
  const status = b.valid ? "valid" : b.obtained_at ? "expired" : "missing";
  return (
    <Tile title={`${b.broker} login`}>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
        <StatusChip status={status} />
        {b.user_id && <Typography variant="body2">{b.user_id}</Typography>}
      </Stack>
      <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
        {b.valid
          ? `valid until ${fmtIst(b.expires_at)}`
          : `run: uv run python -m app.ingest.login ${b.broker}`}
      </Typography>
    </Tile>
  );
}

function Coverage() {
  const [open, setOpen] = useState(false);
  const q = useQuery({
    queryKey: ["coverage"],
    queryFn: async () => unwrap(await api.GET("/api/v1/data/coverage")),
    enabled: open,
    staleTime: 300_000,
  });
  const rows = q.data?.symbols ?? [];
  const with1m = rows.filter((r) => r.bars_1m > 0).length;
  return (
    <Accordion expanded={open} onChange={(_, v) => setOpen(v)} variant="outlined" disableGutters>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}>
        <Typography sx={{ fontWeight: 600 }}>Candle history (backfill coverage)</Typography>
        {q.data && (
          <Typography sx={{ ml: 2, opacity: 0.7 }}>
            {with1m} symbols with 1-minute history · computed {fmtAgo(q.data.computed_at)}
          </Typography>
        )}
      </AccordionSummary>
      <AccordionDetails>
        {q.isLoading && <Typography>Counting candles…</Typography>}
        {q.data && rows.length === 0 && (
          <Alert severity="info">No candles yet. Run the backfill: uv run python -m app.ingest.backfill --days 1095</Alert>
        )}
        {rows.length > 0 && (
          <TableContainer sx={{ maxHeight: 420 }}>
            <Table size="small" stickyHeader>
              <TableHead>
                <TableRow>
                  <TableCell>Symbol</TableCell>
                  <TableCell align="right">1m bars</TableCell>
                  <TableCell>1m from</TableCell>
                  <TableCell>1m to</TableCell>
                  <TableCell align="right">Daily bars</TableCell>
                  <TableCell>Daily from</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {rows.map((r) => (
                  <TableRow key={r.symbol} hover>
                    <TableCell>{r.symbol}</TableCell>
                    <TableCell align="right">{fmtInt(r.bars_1m)}</TableCell>
                    <TableCell>{fmtIst(r.first_1m)}</TableCell>
                    <TableCell>{fmtIst(r.last_1m)}</TableCell>
                    <TableCell align="right">{fmtInt(r.bars_1d)}</TableCell>
                    <TableCell>{fmtIst(r.first_1d)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        )}
      </AccordionDetails>
    </Accordion>
  );
}

export function SystemPage() {
  const { data: h, error } = useHealth();
  if (error) return <Alert severity="error">{error.message}</Alert>;
  if (!h) return null;
  const today = h.sources.reduce((n, s) => n + s.items_today, 0);
  const stale = h.sources.filter((s) => s.status === "stale").length;

  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={2} useFlexGap sx={{ flexWrap: "wrap" }}>
        <Tile title="Session">
          <Typography variant="h6">{h.trading_day ? "Trading day" : "Market holiday / weekend"}</Typography>
          <Typography variant="body2" sx={{ opacity: 0.8 }}>
            polling tier: {h.tier} · config {h.config_version}
          </Typography>
        </Tile>
        <Tile title="Kite market feed">
          <StatusChip status={h.feed.status} />
          <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
            {h.feed.detail ?? (h.feed.at ? `since ${fmtIst(h.feed.at)}` : "not started")}
          </Typography>
        </Tile>
        {h.brokers.map((b) => (
          <BrokerTile key={b.broker} b={b} />
        ))}
        <Tile title="Recorded today">
          <Typography variant="h6">{fmtInt(today)} items</Typography>
          <Typography variant="body2" sx={{ opacity: 0.8 }}>
            {stale ? `${stale} source(s) stale` : "all sources healthy"}
          </Typography>
        </Tile>
      </Stack>

      <Paper variant="outlined">
        <TableContainer>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Source</TableCell>
                <TableCell>Type</TableCell>
                <TableCell>Status</TableCell>
                <TableCell>Last OK</TableCell>
                <TableCell align="right">Today</TableCell>
                <TableCell align="right">Total</TableCell>
                <TableCell>Last error</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {h.sources.map((s) => (
                <TableRow key={s.name} hover sx={{ opacity: s.enabled ? 1 : 0.5 }}>
                  <TableCell>
                    <Typography variant="body2" sx={{ fontWeight: 600 }}>
                      {s.name}
                    </Typography>
                    <Typography variant="caption" sx={{ opacity: 0.7 }}>
                      {s.publisher ?? s.kind}
                    </Typography>
                  </TableCell>
                  <TableCell>{s.source_type}</TableCell>
                  <TableCell>
                    <StatusChip status={s.status} />
                    {s.failures > 0 && (
                      <Typography variant="caption" sx={{ ml: 1 }}>
                        {s.failures} failures
                      </Typography>
                    )}
                  </TableCell>
                  <TableCell>
                    <Tooltip title={s.last_ok ?? ""}>
                      <span>{fmtAgo(s.last_ok)}</span>
                    </Tooltip>
                  </TableCell>
                  <TableCell align="right">{fmtInt(s.items_today)}</TableCell>
                  <TableCell align="right">{fmtInt(s.total_items)}</TableCell>
                  <TableCell sx={{ maxWidth: 320, color: "error.main" }}>{s.last_error}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      </Paper>

      <Coverage />
    </Stack>
  );
}
