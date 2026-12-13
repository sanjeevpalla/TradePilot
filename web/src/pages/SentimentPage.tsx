import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Alert, Box, Collapse, IconButton, Paper, Slider, Stack, Table, TableBody, TableCell, TableContainer,
  TableHead, TableRow, TextField, Tooltip, Typography,
} from "@mui/material";
import KeyboardArrowDownIcon from "@mui/icons-material/KeyboardArrowDown";
import KeyboardArrowUpIcon from "@mui/icons-material/KeyboardArrowUp";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";
import { DirectionChip, GradeChip } from "./EventsPage";
import { BiasPanel } from "../components/BiasPanel";

function SBar({ s }: { s: number }) {
  const pct = Math.min(Math.abs(s), 1) * 50;
  const color = s > 0 ? "success.main" : "error.main";
  return (
    <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
      <Box sx={{ position: "relative", width: 140, height: 10, bgcolor: "action.hover", borderRadius: 1 }}>
        <Box sx={{ position: "absolute", left: "50%", top: -2, bottom: -2, width: "1px", bgcolor: "divider" }} />
        <Box
          sx={{
            position: "absolute", top: 0, bottom: 0, bgcolor: color, borderRadius: 1,
            left: s >= 0 ? "50%" : `${50 - pct}%`, width: `${pct}%`,
          }}
        />
      </Box>
      <Typography variant="body2" sx={{ fontVariantNumeric: "tabular-nums", width: 52 }}>
        {s > 0 ? "+" : ""}
        {s.toFixed(3)}
      </Typography>
    </Stack>
  );
}

function fmtAge(min: number): string {
  if (min < 60) return `${Math.round(min)} min`;
  if (min < 48 * 60) return `${(min / 60).toFixed(1)} h`;
  return `${Math.round(min / 1440)} d`;
}

function Row({ t }: { t: Schemas["TickerSentimentOut"] }) {
  const [open, setOpen] = useState(false);
  const top = t.contributions[0];
  return (
    <>
      <TableRow hover onClick={() => setOpen(!open)} sx={{ cursor: "pointer", "& > td": { borderBottom: open ? "unset" : undefined } }}>
        <TableCell sx={{ width: 40 }}>
          <IconButton size="small" aria-label="details">
            {open ? <KeyboardArrowUpIcon fontSize="small" /> : <KeyboardArrowDownIcon fontSize="small" />}
          </IconButton>
        </TableCell>
        <TableCell sx={{ fontWeight: 600 }}>{t.symbol}</TableCell>
        <TableCell><SBar s={t.s} /></TableCell>
        <TableCell><GradeChip grade={t.evidence_grade} /></TableCell>
        <TableCell align="right">{t.contributions.length}</TableCell>
        <TableCell sx={{ opacity: 0.85 }}>{top?.headline}</TableCell>
      </TableRow>
      <TableRow>
        <TableCell colSpan={6} sx={{ py: 0 }}>
          <Collapse in={open} unmountOnExit>
            <Table size="small" sx={{ my: 1 }}>
              <TableHead>
                <TableRow>
                  <TableCell>Contribution</TableCell>
                  <TableCell>Direction</TableCell>
                  <TableCell>Grade</TableCell>
                  <TableCell>Type</TableCell>
                  <TableCell>
                    <Tooltip title="d·m·n·w: direction × materiality × novelty × best source credibility">
                      <span>d·m·n·w</span>
                    </Tooltip>
                  </TableCell>
                  <TableCell>
                    <Tooltip title="c: corroboration from the number of independent sources">
                      <span>c</span>
                    </Tooltip>
                  </TableCell>
                  <TableCell>
                    <Tooltip title="decay 0.5^(age / 120 min); overnight news is aged from 09:15">
                      <span>Decay (age)</span>
                    </Tooltip>
                  </TableCell>
                  <TableCell>Headline</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {t.contributions.map((c) => (
                  <TableRow key={`${c.cluster_id}-${c.version}`}>
                    <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>
                      {c.contribution > 0 ? "+" : ""}
                      {c.contribution.toFixed(3)}
                    </TableCell>
                    <TableCell><DirectionChip d={c.direction} /></TableCell>
                    <TableCell><GradeChip grade={c.evidence_grade} /></TableCell>
                    <TableCell>{c.event_type.replace("_", " ")}</TableCell>
                    <TableCell>{c.value.toFixed(3)}</TableCell>
                    <TableCell>{c.corroboration.toFixed(2)}</TableCell>
                    <TableCell sx={{ whiteSpace: "nowrap" }}>
                      {c.decay.toFixed(2)} ({fmtAge(c.age_min)})
                    </TableCell>
                    <TableCell>{c.headline}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Collapse>
        </TableCell>
      </TableRow>
    </>
  );
}

export function SentimentPage() {
  const [minAbs, setMinAbs] = useState(0.1);
  const [symbol, setSymbol] = useState("");
  const q = useQuery({
    queryKey: ["sentiment", minAbs],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/sentiment", { params: { query: { min_abs: minAbs } } })),
    refetchInterval: 30_000,
  });
  const sym = symbol.trim().toUpperCase();
  const items = (q.data?.items ?? []).filter((t) => !sym || t.symbol.includes(sym));

  return (
    <Stack spacing={2}>
      <BiasPanel />
      <Stack direction="row" spacing={3} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
        <TextField size="small" label="Symbol" value={symbol} sx={{ width: 140 }}
          onChange={(e) => setSymbol(e.target.value)} />
        <Stack sx={{ width: 220 }}>
          <Typography variant="caption" sx={{ opacity: 0.7 }}>Minimum |S|: {minAbs.toFixed(2)}</Typography>
          <Slider size="small" min={0} max={0.6} step={0.05} value={minAbs}
            onChange={(_, v) => setMinAbs(v as number)} />
        </Stack>
        <Box sx={{ flex: 1 }} />
        <Typography variant="body2" sx={{ opacity: 0.7 }}>
          S = news sentiment per stock (−1…+1), fading with a 120 min half-life · card minimum |S| ≥ 0.30
          {q.data && ` · as of ${fmtIst(q.data.as_of)}`}
        </Typography>
      </Stack>

      {q.error && <Alert severity="error">{q.error.message}</Alert>}

      <Paper variant="outlined">
        <TableContainer>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell />
                <TableCell sx={{ width: 120 }}>Stock</TableCell>
                <TableCell sx={{ width: 220 }}>S</TableCell>
                <TableCell sx={{ width: 70 }}>
                  <Tooltip title="Evidence grade of the strongest contribution">
                    <span>Grade</span>
                  </Tooltip>
                </TableCell>
                <TableCell align="right" sx={{ width: 70 }}>Events</TableCell>
                <TableCell>Strongest event</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {items.map((t) => (
                <Row key={t.symbol} t={t} />
              ))}
              {!q.isLoading && items.length === 0 && (
                <TableRow>
                  <TableCell colSpan={6}>
                    <Typography sx={{ opacity: 0.7, py: 2 }}>No stock has news sentiment above this level.</Typography>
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
