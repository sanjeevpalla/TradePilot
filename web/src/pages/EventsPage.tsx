import { useEffect, useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import {
  Alert, Box, Button, Chip, Divider, Drawer, FormControlLabel, IconButton, Link, MenuItem, Paper, Stack,
  Switch, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Tooltip, Typography,
} from "@mui/material";
import CloseIcon from "@mui/icons-material/Close";
import { api, unwrap, type Schemas } from "../api/client";
import { ReactionTable } from "../components/ReactionTable";
import { fmtIst } from "../format";

const SCOPES = ["", "stock", "macro"] as const;
const TYPES = [
  "", "results", "mna", "regulatory", "order_win", "litigation", "block_deal", "promoter", "rating",
  "management", "sector_macro", "other", "routine",
] as const;

const TIER_COLOR: Record<string, "success" | "info" | "default" | "warning"> = {
  exchange: "success", wire: "info", media: "default", research: "default", social: "warning",
};

const DEDUP_TIP: Record<string, string> = {
  new: "started this event",
  semantic: "joined as a new source (same ticker, similar meaning)",
  near: "syndicated copy: counted with its original, not as a new source",
  exact: "exact copy (same URL or headline): ignored",
};

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

const GRADE_TIP: Record<string, string> = {
  A: "A: exchange filing, matched entity, LLM reading, facts checked — normal conviction",
  B: "B: conviction capped at Medium (media source, FinBERT-only reading, or a fact dropped)",
  C: "C: counts in S for reporting but cannot produce a card",
};

export function GradeChip({ grade }: { grade: string | null | undefined }) {
  if (!grade) return <Typography variant="caption" sx={{ opacity: 0.5 }}>—</Typography>;
  const color = grade === "A" ? "success" : grade === "B" ? "info" : "default";
  return (
    <Tooltip title={GRADE_TIP[grade] ?? ""}>
      <Chip size="small" color={color} variant={grade === "C" ? "outlined" : "filled"} label={grade} />
    </Tooltip>
  );
}

export function DirectionChip({ d, tip }: { d: number | null | undefined; tip?: string }) {
  if (d == null) return <Typography variant="caption" sx={{ opacity: 0.5 }}>pending</Typography>;
  const label = d > 0 ? "positive" : d < 0 ? "negative" : "neutral";
  const color = d > 0 ? "success" : d < 0 ? "error" : "default";
  return (
    <Tooltip title={tip ?? ""}>
      <Chip size="small" variant={d === 0 ? "outlined" : "filled"} color={color} label={label} />
    </Tooltip>
  );
}

function readingTip(v: Schemas["EventVersionOut"]): string {
  const ev = v.evidence as Record<string, any>;
  const parts: string[] = [];
  if (ev.finbert) parts.push(`FinBERT ${ev.finbert.margin > 0 ? "+" : ""}${ev.finbert.margin}`);
  if (ev.llm) parts.push(`LLM ${ev.llm.status}${ev.llm.reused ? " (stored)" : ""}`);
  else parts.push("no LLM reading");
  if (v.novelty != null && v.novelty < 1) parts.push(`repeat: novelty ${v.novelty}`);
  return parts.join(" · ");
}

function TypeChip({ v }: { v: Schemas["EventVersionOut"] }) {
  const tip =
    v.event_type_origin === "rule"
      ? "type set by rule from the exchange filing category"
      : v.event_type_origin === "llm"
        ? "type set by the LLM (media news or unmapped filing)"
        : "type not classified (no LLM reading)";
  return (
    <Tooltip title={`${tip} · default materiality ${v.materiality}`}>
      <Chip size="small" variant={v.event_type_origin === "rule" ? "filled" : "outlined"}
        label={v.event_type.replace("_", " ")} sx={{ opacity: v.materiality > 0 ? 1 : 0.6 }} />
    </Tooltip>
  );
}

function Sources({ v }: { v: Schemas["EventVersionOut"] }) {
  return (
    <Tooltip title={`${v.source_count} independent source(s), ${v.item_count} item(s); best source tier ${v.source_tier}; credibility w = ${v.credibility_max}`}>
      <Chip size="small" variant="outlined" color={TIER_COLOR[v.source_tier] ?? "default"}
        label={`${v.source_tier} · ${v.source_count}`} />
    </Tooltip>
  );
}

function EventDrawer({ id, onClose }: { id: number | null; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["event", id],
    enabled: id != null,
    queryFn: async () => unwrap(await api.GET("/api/v1/events/{cluster_id}", { params: { path: { cluster_id: id! } } })),
  });
  const e = q.data;
  return (
    <Drawer anchor="right" open={id != null} onClose={onClose} slotProps={{ paper: { sx: { width: { xs: "100%", md: 640 } } } }}>
      <Box sx={{ p: 2 }}>
        <Stack direction="row" sx={{ alignItems: "center", mb: 1 }}>
          <Typography variant="h6" sx={{ flex: 1 }}>
            Event {id}
          </Typography>
          <IconButton onClick={onClose} aria-label="close">
            <CloseIcon />
          </IconButton>
        </Stack>
        {q.error && <Alert severity="error">{q.error.message}</Alert>}
        {e && (
          <Stack spacing={2}>
            <Typography>{e.latest.headline}</Typography>
            <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
              {e.scope === "macro" ? <Chip size="small" label="macro" color="secondary" /> : e.symbols.map((s) => <Chip key={s} size="small" label={s} />)}
              <TypeChip v={e.latest} />
              <Sources v={e.latest} />
              <DirectionChip d={e.latest.direction} tip={readingTip(e.latest)} />
              <GradeChip grade={e.latest.evidence_grade} />
              {e.held && <Chip size="small" color="warning" label="held: social only" />}
            </Stack>
            <Typography variant="body2" sx={{ opacity: 0.8 }}>
              First published {fmtIst(e.first_seen)} · first usable {fmtIst(e.first_available_at)}
            </Typography>

            <Divider />
            <Typography variant="subtitle2">Versions (append-only; a replay at time t sees the version available then)</Typography>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>v</TableCell>
                  <TableCell>Available</TableCell>
                  <TableCell>Type</TableCell>
                  <TableCell>Sources</TableCell>
                  <TableCell>Direction</TableCell>
                  <TableCell>Grade</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {e.versions.map((v) => (
                  <TableRow key={v.version}>
                    <TableCell>{v.version}</TableCell>
                    <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtIst(v.available_at)}</TableCell>
                    <TableCell><TypeChip v={v} /></TableCell>
                    <TableCell><Sources v={v} /></TableCell>
                    <TableCell>
                      <DirectionChip d={v.direction} tip={readingTip(v)} />
                      {v.stage === "gatekeeper" && v.direction != null && (
                        <Typography component="span" variant="caption" sx={{ ml: 0.5, opacity: 0.6 }}>carried</Typography>
                      )}
                    </TableCell>
                    <TableCell><GradeChip grade={v.evidence_grade} /></TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>

            {e.latest.facts && e.latest.facts.length > 0 && (
              <>
                <Divider />
                <Typography variant="subtitle2">
                  Facts (results figures from the exchange XBRL; every other number checked against the source text)
                </Typography>
                <Box component="ul" sx={{ m: 0, pl: 3 }}>
                  {e.latest.facts.map((f, i) => (
                    <li key={i}>
                      <Typography component="div" variant="body2" sx={{ fontWeight: f.material ? 600 : 400 }}>
                        {f.statement}
                        {f.source === "xbrl" && <Chip size="small" variant="outlined" label="exchange XBRL" sx={{ ml: 1 }} />}
                        {f.conflict && <Chip size="small" color="warning" variant="outlined" label="sources disagree" sx={{ ml: 1 }} />}
                        {f.sources && f.sources.length > 0 && (
                          <Typography component="span" variant="caption" sx={{ ml: 1, opacity: 0.7 }}>
                            {f.sources.join(", ")}
                          </Typography>
                        )}
                      </Typography>
                    </li>
                  ))}
                </Box>
              </>
            )}
            {e.latest.facts_dropped > 0 && (
              <Typography variant="body2" sx={{ color: "warning.main" }}>
                {e.latest.facts_dropped} extracted fact(s) dropped: a number was not in any source
              </Typography>
            )}

            {e.scope === "stock" && id != null && (
              <>
                <Divider />
                <ReactionTable clusterId={id} />
              </>
            )}

            <Divider />
            <Typography variant="subtitle2">Items</Typography>
            {e.items.map((n) => (
              <Paper key={n.id} variant="outlined" sx={{ p: 1.5 }}>
                <Stack direction="row" spacing={1} sx={{ alignItems: "center", mb: 0.5 }}>
                  <Typography variant="caption" sx={{ fontWeight: 600 }}>{n.publisher ?? n.source}</Typography>
                  <Typography variant="caption" sx={{ opacity: 0.7 }}>{fmtIst(n.published_at)}</Typography>
                  {n.dedup_kind && (
                    <Tooltip title={DEDUP_TIP[n.dedup_kind] ?? ""}>
                      <Chip size="small" variant="outlined" label={n.dedup_kind} />
                    </Tooltip>
                  )}
                </Stack>
                {n.url ? (
                  <Link href={n.url} target="_blank" rel="noopener noreferrer" underline="hover" color="inherit">
                    <Typography variant="body2">{n.headline}</Typography>
                  </Link>
                ) : (
                  <Typography variant="body2">{n.headline}</Typography>
                )}
              </Paper>
            ))}
          </Stack>
        )}
      </Box>
    </Drawer>
  );
}

export function EventsPage() {
  const [scope, setScope] = useState<(typeof SCOPES)[number]>("");
  const [type, setType] = useState<(typeof TYPES)[number]>("");
  const [materialOnly, setMaterialOnly] = useState(true);
  const [symbolInput, setSymbolInput] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const symbol = useDebounced(symbolInput.trim().toUpperCase());

  const events = useInfiniteQuery({
    queryKey: ["events", scope, type, materialOnly, symbol],
    initialPageParam: undefined as number | undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/events", {
          params: {
            query: {
              scope: scope || undefined,
              event_type: type || undefined,
              material_only: materialOnly,
              symbol: symbol || undefined,
              before_id: pageParam,
              limit: 50,
            },
          },
        }),
      ),
    getNextPageParam: (last) => last.next_before_id ?? undefined,
    refetchInterval: 15_000,
  });
  const items = events.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={1.5} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
        <TextField select size="small" label="Scope" value={scope} sx={{ width: 120 }}
          onChange={(e) => setScope(e.target.value as (typeof SCOPES)[number])}>
          {SCOPES.map((s) => (
            <MenuItem key={s} value={s}>{s || "all"}</MenuItem>
          ))}
        </TextField>
        <TextField select size="small" label="Event type" value={type} sx={{ width: 160 }}
          onChange={(e) => setType(e.target.value as (typeof TYPES)[number])}>
          {TYPES.map((t) => (
            <MenuItem key={t} value={t}>{t ? t.replace("_", " ") : "all"}</MenuItem>
          ))}
        </TextField>
        <TextField size="small" label="Symbol" value={symbolInput} sx={{ width: 140 }}
          onChange={(e) => setSymbolInput(e.target.value)} />
        <FormControlLabel control={<Switch checked={materialOnly} onChange={(e) => setMaterialOnly(e.target.checked)} />}
          label="Hide routine filings" />
        <Box sx={{ flex: 1 }} />
        <Typography variant="body2" sx={{ opacity: 0.7 }}>
          one row per real-world event · newest first · times in IST
        </Typography>
      </Stack>

      {events.error && <Alert severity="error">{events.error.message}</Alert>}

      <Paper variant="outlined">
        <TableContainer>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ width: 110 }}>First seen</TableCell>
                <TableCell sx={{ width: 160 }}>Stock</TableCell>
                <TableCell sx={{ width: 130 }}>Type</TableCell>
                <TableCell>Headline</TableCell>
                <TableCell sx={{ width: 120 }}>Sources</TableCell>
                <TableCell sx={{ width: 100 }}>Direction</TableCell>
                <TableCell sx={{ width: 60 }}>Grade</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {items.map((e) => (
                <TableRow key={e.id} hover onClick={() => setOpen(e.id)} sx={{ cursor: "pointer" }}>
                  <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtIst(e.first_seen)}</TableCell>
                  <TableCell>
                    {e.scope === "macro" ? (
                      <Chip size="small" label="macro" color="secondary" variant="outlined" />
                    ) : (
                      <Stack direction="row" spacing={0.5} useFlexGap sx={{ flexWrap: "wrap" }}>
                        {e.symbols.map((s) => (
                          <Chip key={s} size="small" label={s}
                            onClick={(ev) => { ev.stopPropagation(); setSymbolInput(s); }} />
                        ))}
                      </Stack>
                    )}
                  </TableCell>
                  <TableCell><TypeChip v={e.latest} /></TableCell>
                  <TableCell>
                    {e.latest.headline}
                    {e.latest.version > 1 && (
                      <Typography component="span" variant="caption" sx={{ ml: 1, opacity: 0.7 }}>
                        v{e.latest.version}
                      </Typography>
                    )}
                  </TableCell>
                  <TableCell><Sources v={e.latest} /></TableCell>
                  <TableCell><DirectionChip d={e.latest.direction} tip={readingTip(e.latest)} /></TableCell>
                  <TableCell><GradeChip grade={e.latest.evidence_grade} /></TableCell>
                </TableRow>
              ))}
              {!events.isLoading && items.length === 0 && (
                <TableRow>
                  <TableCell colSpan={7}>
                    <Typography sx={{ opacity: 0.7, py: 2 }}>No events match these filters.</Typography>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </TableContainer>
      </Paper>
      {events.hasNextPage && (
        <Button onClick={() => events.fetchNextPage()} disabled={events.isFetchingNextPage} sx={{ alignSelf: "center" }}>
          {events.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
      <EventDrawer id={open} onClose={() => setOpen(null)} />
    </Stack>
  );
}
