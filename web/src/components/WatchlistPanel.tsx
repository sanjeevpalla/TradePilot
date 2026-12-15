import { useQuery } from "@tanstack/react-query";
import { Alert, Chip, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, Tooltip, Typography } from "@mui/material";
import TrendingUpRounded from "@mui/icons-material/TrendingUpRounded";
import TrendingDownRounded from "@mui/icons-material/TrendingDownRounded";
import { api, unwrap } from "../api/client";
import { fmtTime } from "../format";
import { GradeChip } from "../pages/EventsPage";

/** Pre-market watchlist (HLD §7.1): top stocks by |S| at 09:05. Informational: every stock is still scanned. */
export function WatchlistPanel() {
  const q = useQuery({
    queryKey: ["watchlist"],
    queryFn: async () => unwrap(await api.GET("/api/v1/watchlist/today")),
    refetchInterval: 60_000,
  });
  const w = q.data;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", mb: 1 }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
          Watchlist
        </Typography>
        {w && (
          <Tooltip
            title={
              w.built
                ? "Stored at 09:05 and sent to Telegram"
                : "Preview: the list is stored and sent at 09:05"
            }
          >
            <Chip
              size="small"
              variant={w.built ? "filled" : "outlined"}
              label={`${w.built ? "" : "preview · "}S as of ${fmtTime(w.as_of)}`}
            />
          </Tooltip>
        )}
        <Typography variant="caption" sx={{ opacity: 0.7 }}>
          strongest overnight news by |S|; every stock is still scanned all day
        </Typography>
      </Stack>
      {q.error && <Alert severity="error">{q.error.message}</Alert>}
      {w?.no_trade && (
        <Alert severity="warning" sx={{ mb: 1 }}>
          Market bias was risk-off at {fmtTime(w.as_of)}: a No-Trade Day if it holds.
        </Alert>
      )}
      {w && w.items.length === 0 && (
        <Typography variant="body2" sx={{ opacity: 0.7 }}>
          No stock has overnight news sentiment.
        </Typography>
      )}
      {w && w.items.length > 0 && (
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>Stock</TableCell>
              <TableCell>S</TableCell>
              <TableCell>Grade</TableCell>
              <TableCell>Strongest news</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {w.items.map((i) => (
              <TableRow key={i.symbol}>
                <TableCell sx={{ whiteSpace: "nowrap" }}>
                  <Stack direction="row" spacing={0.75} sx={{ alignItems: "center" }}>
                    {i.side === "long" ? (
                      <TrendingUpRounded fontSize="small" color="success" />
                    ) : (
                      <TrendingDownRounded fontSize="small" color="error" />
                    )}
                    <Typography variant="body2" sx={{ fontWeight: 600 }}>
                      {i.symbol}
                    </Typography>
                    {i.results_today && <Chip size="small" color="warning" variant="outlined" label="results today" />}
                  </Stack>
                </TableCell>
                <TableCell sx={{ fontVariantNumeric: "tabular-nums" }}>
                  {i.s > 0 ? "+" : ""}
                  {i.s.toFixed(2)}
                </TableCell>
                <TableCell>
                  <GradeChip grade={i.evidence_grade} />
                </TableCell>
                <TableCell>
                  <Typography variant="body2">{i.headline ?? "—"}</Typography>
                  {(i.event_type || i.news_count > 1) && (
                    <Typography variant="caption" sx={{ opacity: 0.7 }}>
                      {[i.event_type?.replace(/_/g, " "), i.news_count > 1 ? `${i.news_count} news events` : null]
                        .filter(Boolean)
                        .join(" · ")}
                    </Typography>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Paper>
  );
}
