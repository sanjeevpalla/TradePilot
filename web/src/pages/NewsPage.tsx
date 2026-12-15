import { useEffect, useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  Alert, Box, Button, Chip, FormControlLabel, Link, MenuItem, Paper, Stack, Switch, Table, TableBody, TableCell,
  TableContainer, TableHead, TableRow, TextField, Tooltip, Typography,
} from "@mui/material";
import { api, unwrap } from "../api/client";
import { useHealth } from "../components/Layout";
import { fmtDuration, fmtIst } from "../format";

const TYPES = ["", "filing", "news", "policy"] as const;

const QUALITY: Record<string, { color: "success" | "info" | "warning" | "default"; tip: string }> = {
  exchange_exact: { color: "success", tip: "Exchange dissemination time" },
  feed: { color: "info", tip: "Feed timestamp with time zone" },
  inferred: { color: "warning", tip: "No zone, date only, missing or future: time is inferred" },
  backfill_assumed: { color: "default", tip: "Backfill: first-seen time assumed" },
};

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function NewsPage() {
  const health = useHealth();
  const [sourceType, setSourceType] = useState<(typeof TYPES)[number]>("");
  const [source, setSource] = useState("");
  const [symbolInput, setSymbolInput] = useState("");
  const [qInput, setQInput] = useState("");
  const [linked, setLinked] = useState(false);
  const symbol = useDebounced(symbolInput.trim().toUpperCase());
  const q = useDebounced(qInput.trim());

  const news = useInfiniteQuery({
    queryKey: ["news", sourceType, source, symbol, q, linked],
    initialPageParam: undefined as number | undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/news", {
          params: {
            query: {
              source_type: sourceType || undefined,
              source: source || undefined,
              symbol: symbol || undefined,
              q: q || undefined,
              linked: linked || undefined,
              before_id: pageParam,
              limit: 50,
            },
          },
        }),
      ),
    getNextPageParam: (last) => last.next_before_id ?? undefined,
    refetchInterval: 15_000,
  });

  const items = news.data?.pages.flatMap((p) => p.items) ?? [];
  const sources = (health.data?.sources ?? []).filter((s) => s.enabled);

  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={1.5} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
        <TextField select size="small" label="Type" value={sourceType} sx={{ width: 130 }}
          onChange={(e) => setSourceType(e.target.value as (typeof TYPES)[number])}>
          {TYPES.map((t) => (
            <MenuItem key={t} value={t}>
              {t || "all"}
            </MenuItem>
          ))}
        </TextField>
        <TextField select size="small" label="Source" value={source} sx={{ width: 200 }}
          onChange={(e) => setSource(e.target.value)}>
          <MenuItem value="">all</MenuItem>
          {sources.map((s) => (
            <MenuItem key={s.name} value={s.name}>
              {s.name}
            </MenuItem>
          ))}
        </TextField>
        <TextField size="small" label="Symbol" value={symbolInput} sx={{ width: 140 }}
          onChange={(e) => setSymbolInput(e.target.value)} />
        <TextField size="small" label="Search headlines" value={qInput} sx={{ width: 280 }}
          onChange={(e) => setQInput(e.target.value)} />
        <Tooltip title="Hide items the gatekeeper did not link to a universe stock or to market-wide news">
          <FormControlLabel label="Linked only"
            control={<Switch size="small" checked={linked} onChange={(e) => setLinked(e.target.checked)} />} />
        </Tooltip>
        <Box sx={{ flex: 1 }} />
        <Typography variant="body2" sx={{ opacity: 0.7 }}>
          newest first · refreshes every 15 s · times in IST
        </Typography>
      </Stack>

      {news.error && <Alert severity="error">{news.error.message}</Alert>}

      <Paper variant="outlined">
        <TableContainer>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ width: 110 }}>Published</TableCell>
                <TableCell sx={{ width: 150 }}>Source</TableCell>
                <TableCell sx={{ width: 110 }}>Symbol</TableCell>
                <TableCell>Headline</TableCell>
                <TableCell sx={{ width: 130 }}>Timestamp</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {items.map((n) => {
                const qual = QUALITY[n.ts_quality] ?? QUALITY.inferred;
                return (
                  <TableRow key={n.id} hover>
                    <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtIst(n.published_at)}</TableCell>
                    <TableCell>
                      <Typography variant="body2">{n.publisher ?? n.source}</Typography>
                      <Typography variant="caption" sx={{ opacity: 0.7 }}>
                        {n.source_type}
                      </Typography>
                    </TableCell>
                    <TableCell>
                      <Stack direction="row" spacing={0.5} useFlexGap sx={{ flexWrap: "wrap" }}>
                        {(n.linked_symbols.length ? n.linked_symbols : n.symbol ? [n.symbol] : []).map((sym) => (
                          <Chip key={sym} size="small" label={sym} onClick={() => setSymbolInput(sym)} />
                        ))}
                      </Stack>
                      {n.dedup_kind && (
                        <Typography variant="caption" sx={{ opacity: 0.6 }}>
                          {n.dedup_kind === "dropped" ? "not linked" : n.dedup_kind}
                        </Typography>
                      )}
                    </TableCell>
                    <TableCell>
                      {n.url ? (
                        <Link href={n.url} target="_blank" rel="noopener noreferrer" underline="hover" color="inherit">
                          {n.headline}
                        </Link>
                      ) : (
                        n.headline
                      )}
                      {n.source_category && (
                        <Chip size="small" variant="outlined" label={n.source_category} sx={{ ml: 1 }} />
                      )}
                    </TableCell>
                    <TableCell>
                      <Tooltip title={`${qual.tip}. Fetched ${fmtIst(n.fetched_at)}, ${fmtDuration(n.source_lag_s)} after publication.`}>
                        <Chip size="small" variant="outlined" color={qual.color}
                          label={`${n.ts_quality.replace("_", " ")} · ${fmtDuration(n.source_lag_s)}`} />
                      </Tooltip>
                    </TableCell>
                  </TableRow>
                );
              })}
              {!news.isLoading && items.length === 0 && (
                <TableRow>
                  <TableCell colSpan={5}>
                    <Typography sx={{ opacity: 0.7, py: 2 }}>No items match these filters.</Typography>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </TableContainer>
      </Paper>
      {news.hasNextPage && (
        <Button onClick={() => news.fetchNextPage()} disabled={news.isFetchingNextPage} sx={{ alignSelf: "center" }}>
          {news.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
    </Stack>
  );
}
