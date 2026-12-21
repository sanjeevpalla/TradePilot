import { useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Paper, Stack, Table, TableBody,
  TableCell, TableContainer, TableHead, TableRow, Tooltip, Typography,
} from "@mui/material";
import LoginIcon from "@mui/icons-material/Login";
import VerifiedUserOutlinedIcon from "@mui/icons-material/VerifiedUserOutlined";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import { api, unwrap, type Schemas } from "../api/client";
import { useHealth } from "../components/Layout";
import { StatusChip } from "../components/StatusChip";
import { fmtAgo, fmtDuration, fmtInt, fmtIst } from "../format";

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

type Broker = "kite" | "fyers";
const BROKER_NAME: Record<Broker, string> = { kite: "Kite", fyers: "Fyers" };
const BROKER_USE: Record<Broker, string> = {
  kite: "needed every trading day for live market data",
  fyers: "only needed on days you run a history backfill",
};

/** Starts the daily broker login: the browser goes to the broker's own page and comes back here. */
function useBrokerLogin() {
  return useMutation({
    mutationFn: async (broker: Broker) =>
      unwrap(await api.POST("/api/v1/broker/{broker}/login", { params: { path: { broker } } })),
    onSuccess: (d) => window.location.assign(d.url),
  });
}

/** Asks the broker now whether the stored token still works (the worker also checks every 10 min). */
function useTokenCheck() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (broker: Broker) =>
      unwrap(await api.POST("/api/v1/broker/{broker}/check", { params: { path: { broker } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["health"] }),
  });
}

const CHECK_TEXT: Record<string, string> = {
  ok: "Token works.",
  rejected: "The broker refused the token: log in again.",
  error: "No answer from the broker; try again in a minute.",
  none: "No stored token to check.",
};

function BrokerTile({ b }: { b: Schemas["BrokerSessionStatus"] }) {
  const broker = b.broker as Broker;
  const login = useBrokerLogin();
  const check = useTokenCheck();
  const live = b.expires_at != null && new Date(b.expires_at) > new Date();
  const status = b.rejected_at ? "rejected" : b.valid ? "valid" : b.obtained_at ? "expired" : "missing";
  return (
    <Tile title={`${BROKER_NAME[broker]} login`}>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
        <StatusChip status={status} />
        {b.user_id && <Typography variant="body2">{b.user_id}</Typography>}
      </Stack>
      <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
        {b.rejected_at
          ? `refused by ${BROKER_NAME[broker]} ${fmtAgo(b.rejected_at)}`
          : b.valid
            ? `valid until ${fmtIst(b.expires_at)}`
            : BROKER_USE[broker]}
      </Typography>
      {live && b.checked_at && !b.rejected_at && (
        <Typography variant="caption" sx={{ display: "block", opacity: 0.6 }}>
          token checked {fmtAgo(b.checked_at)}
        </Typography>
      )}
      {b.rejected_at && b.check_detail && (
        <Typography variant="caption" sx={{ display: "block", opacity: 0.6 }}>
          {b.check_detail}
        </Typography>
      )}
      {b.early && !b.rejected_at && (
        <Alert severity="warning" sx={{ mt: 1, py: 0 }}>
          Logged in during Zerodha's 06:00 reset window: it may cancel this token. If it does, you get a
          Telegram alert; logging in again after 07:30 avoids it.
        </Alert>
      )}
      <Tooltip title={b.configured ? "" : `Add the ${BROKER_NAME[broker]} API keys to .env first`}>
        <span>
          <Button
            size="small"
            variant={b.valid ? "text" : "contained"}
            startIcon={<LoginIcon />}
            sx={{ mt: 1 }}
            disabled={!b.configured || login.isPending}
            onClick={() => login.mutate(broker)}
          >
            {login.isPending ? "Opening…" : b.valid ? "Log in again" : `Log in to ${BROKER_NAME[broker]}`}
          </Button>
        </span>
      </Tooltip>
      {live && (
        <Button
          size="small"
          variant="text"
          startIcon={<VerifiedUserOutlinedIcon />}
          sx={{ mt: 1, ml: 1 }}
          disabled={check.isPending}
          onClick={() => check.mutate(broker)}
        >
          {check.isPending ? "Checking…" : "Check now"}
        </Button>
      )}
      {check.data && (
        <Alert severity={check.data.status === "ok" ? "success" : check.data.status === "error" ? "info" : "error"}
          sx={{ mt: 1, py: 0 }}>
          {CHECK_TEXT[check.data.status]}
        </Alert>
      )}
      {check.error && (
        <Alert severity="error" sx={{ mt: 1 }}>
          {check.error.message}
        </Alert>
      )}
      {login.error && (
        <Alert severity="error" sx={{ mt: 1 }}>
          {login.error.message}
        </Alert>
      )}
    </Tile>
  );
}

const DATASET_GROUPS = new Set(["exchange", "derivatives", "macro"]);

function DatasetTables() {
  const [open, setOpen] = useState(false);
  const q = useQuery({
    queryKey: ["datasets"],
    queryFn: async () => unwrap(await api.GET("/api/v1/data/datasets")),
    enabled: open,
    refetchInterval: open ? 60_000 : false,
  });
  return (
    <Accordion expanded={open} onChange={(_, v) => setOpen(v)} variant="outlined" disableGutters>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}>
        <Typography sx={{ fontWeight: 600 }}>Recorded datasets (exchange, derivatives, macro)</Typography>
      </AccordionSummary>
      <AccordionDetails>
        {q.isLoading && <Typography>Counting rows…</Typography>}
        {q.data && (
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Table</TableCell>
                <TableCell align="right">Rows</TableCell>
                <TableCell>Latest</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {q.data.tables.map((t) => (
                <TableRow key={t.table} hover>
                  <TableCell>{t.table}</TableCell>
                  <TableCell align="right">{fmtInt(t.rows)}</TableCell>
                  <TableCell>{t.latest ? (t.latest.length === 10 ? t.latest : fmtIst(t.latest)) : "—"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </AccordionDetails>
    </Accordion>
  );
}

/** When the ingestor was not running (PC off, power cut, crash, restart). Every source catches up its
 *  own gap from what it stored; this list shows the gaps so the recovery can be checked. */
function Downtime() {
  const q = useQuery({
    queryKey: ["downtime"],
    queryFn: async () => unwrap(await api.GET("/api/v1/data/downtime")),
    refetchInterval: 60_000,
  });
  const d = q.data;
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography sx={{ fontWeight: 600, mb: 1 }}>Recorder uptime</Typography>
      {d && (
        <Typography variant="body2" sx={{ mb: d.downtimes.length ? 1 : 0 }}>
          Running since {fmtIst(d.running_since)} · last heartbeat {fmtAgo(d.last_seen_at)}.{" "}
          {d.downtimes.length === 0
            ? "No downtime recorded."
            : "Sources catch up the gaps below by themselves (see the recovery notes in the README)."}
        </Typography>
      )}
      {d && d.downtimes.length > 0 && (
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>Down from</TableCell>
              <TableCell>Back at</TableCell>
              <TableCell align="right">For</TableCell>
              <TableCell>Cause</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {d.downtimes.map((g) => (
              <TableRow key={g.start} hover>
                <TableCell>{fmtIst(g.start)}</TableCell>
                <TableCell>{fmtIst(g.end)}</TableCell>
                <TableCell align="right">{fmtDuration(g.seconds)}</TableCell>
                <TableCell>{g.clean_stop ? "stopped (restart / shutdown)" : "power cut, crash or PC off"}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Paper>
  );
}

function DatasetHealth({ rows }: { rows: Schemas["SourceHealth"][] }) {
  return (
    <Paper variant="outlined">
      <Typography sx={{ fontWeight: 600, px: 2, pt: 1.5 }}>Datasets</Typography>
      <TableContainer>
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>Dataset</TableCell>
              <TableCell>Group</TableCell>
              <TableCell>Status</TableCell>
              <TableCell>Last OK</TableCell>
              <TableCell align="right">Rows last run</TableCell>
              <TableCell>Last error</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {rows.map((s) => (
              <TableRow key={s.name} hover sx={{ opacity: s.enabled ? 1 : 0.5 }}>
                <TableCell>
                  <Typography variant="body2" sx={{ fontWeight: 600 }}>
                    {s.name}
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
                <TableCell align="right">{s.last_new == null ? "—" : fmtInt(s.last_new)}</TableCell>
                <TableCell sx={{ maxWidth: 320, color: s.status === "needs key" ? "info.main" : "error.main" }}>
                  {s.last_error}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
    </Paper>
  );
}

/** Result of the broker redirect: /system?broker=kite&login=ok|error&detail=... */
function LoginResult() {
  const [params, setParams] = useSearchParams();
  const result = params.get("login");
  if (!result) return null;
  const broker = BROKER_NAME[params.get("broker") as Broker] ?? params.get("broker");
  const clear = () => setParams({}, { replace: true });
  return result === "ok" ? (
    <Stack spacing={1}>
      <Alert severity="success" onClose={clear}>
        {broker} login stored{params.get("user") ? ` for ${params.get("user")}` : ""}. It is valid until 06:00
        IST tomorrow; the market feed picks it up within a minute.
      </Alert>
      {params.get("early") === "1" && (
        <Alert severity="warning">
          You logged in before 07:30 IST, during Zerodha's 06:00 token reset. Zerodha sometimes cancels tokens
          made then. TradePilot checks the token every 10 minutes and alerts on Telegram if it stops working;
          to be safe, log in again after 07:30.
        </Alert>
      )}
    </Stack>
  ) : (
    <Alert severity="error" onClose={clear}>
      {broker} login failed: {params.get("detail") ?? "unknown error"}
    </Alert>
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

/** News -> event clusters (HLD §5.2): worker heartbeat, queue, and what happened to the last 24 h of items. */
function GatekeeperTile({ g }: { g: Schemas["GatekeeperStatus"] }) {
  const k = g.by_kind_24h;
  const clustered = (k.new ?? 0) + (k.semantic ?? 0) + (k.near ?? 0);
  const unmapped = Object.entries(g.unmapped_categories);
  return (
    <Tile title="Gatekeeper (news → events)">
      <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
        <StatusChip status={g.status} label={g.status === "ok" ? "running" : g.status} />
        {g.backlog > 0 && <Typography variant="body2">{fmtInt(g.backlog)} queued</Typography>}
      </Stack>
      <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
        24 h: {fmtInt(k.new ?? 0)} new events · {fmtInt((k.semantic ?? 0) + (k.near ?? 0))} joined ·{" "}
        {fmtInt(k.exact ?? 0)} exact copies · {fmtInt(k.dropped ?? 0)} not linked
      </Typography>
      <Typography variant="caption" sx={{ opacity: 0.7 }}>
        {clustered ? `last processed ${fmtAgo(g.last_processed_at)}` : "nothing processed in 24 h"}
      </Typography>
      {unmapped.length > 0 && (
        <Tooltip title={unmapped.map(([c, n]) => `${c} (${n})`).join(", ")}>
          <Typography variant="body2" sx={{ mt: 0.5, color: "warning.main" }}>
            {unmapped.length} filing categor{unmapped.length === 1 ? "y" : "ies"} not in filing_categories.yaml
          </Typography>
        </Tooltip>
      )}
    </Tile>
  );
}

function ResearcherTile({ r }: { r: Schemas["ResearcherStatus"] }) {
  const g = r.by_grade_24h;
  const d = r.by_direction_24h;
  const llm =
    r.llm_mode === "live"
      ? "LLM on"
      : r.llm_mode === "off"
        ? "LLM off (no API key): FinBERT only, grade at most B"
        : r.llm_mode === "key_rejected"
          ? "LLM key rejected by Anthropic: fix TP_ANTHROPIC_API_KEY and restart the worker"
        : `LLM ${r.llm_mode}`;
  return (
    <Tile title="Researcher (events → sentiment)">
      <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
        <StatusChip status={r.status} label={r.status === "ok" ? "running" : r.status} />
        {r.pending > 0 && <Typography variant="body2">{fmtInt(r.pending)} queued</Typography>}
      </Stack>
      <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
        24 h: {fmtInt(d.positive ?? 0)} positive · {fmtInt(d.negative ?? 0)} negative ·{" "}
        {fmtInt(d.neutral ?? 0)} neutral · grades A {fmtInt(g.A ?? 0)} / B {fmtInt(g.B ?? 0)} / C{" "}
        {fmtInt(g.C ?? 0)}
      </Typography>
      <Typography
        variant="caption"
        sx={{ color: r.llm_mode === "live" ? undefined : "warning.main", opacity: 0.9 }}
      >
        {llm}
        {r.last_assessed_at ? ` · last ${fmtAgo(r.last_assessed_at)}` : ""}
      </Typography>
    </Tile>
  );
}

function GlobalAnalystTile({ g }: { g: Schemas["GlobalAnalystStatus"] }) {
  const label = g.label ? g.label.replace("_", "-") : null;
  return (
    <Tile title="Global Analyst (market bias)">
      <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
        <StatusChip status={g.status} label={g.status === "ok" ? "running" : g.status} />
        {label && <Typography variant="body2">today: {label}</Typography>}
      </Stack>
      <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
        {g.runs_today} run(s) today{g.last_run_at ? ` · last ${fmtAgo(g.last_run_at)}` : ""}
      </Typography>
      {g.next_run_at && (
        <Typography variant="caption" sx={{ opacity: 0.8 }}>
          next {fmtIst(g.next_run_at)}
        </Typography>
      )}
    </Tile>
  );
}

function StrategyTile({ g }: { g: Schemas["StrategyStatus"] }) {
  return (
    <Tile title="Strategy pipeline (cards)">
      <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
        <StatusChip status={g.status} label={g.status === "ok" ? "running" : g.status} />
        <Typography variant="body2">{g.cards_today} card(s) today</Typography>
      </Stack>
      <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
        {g.runs_today} run(s) today
        {g.last_run_at ? ` · last ${fmtAgo(g.last_run_at)} (${g.last_run_status})` : " · runs in session on candle closes"}
      </Typography>
    </Tile>
  );
}

function DeliveryTile({ d }: { d: Schemas["DeliveryStatus"] }) {
  return (
    <Tile title="Delivery (lifecycle, Telegram, journal)">
      <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
        <StatusChip status={d.status} label={d.status === "ok" ? "running" : d.status} />
        <StatusChip status={d.telegram === "on" ? "ok" : "unknown"} label={`Telegram ${d.telegram}`} />
      </Stack>
      <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
        {d.open_cards} open card(s) · {d.fills_today} Kite fill(s) today
        {d.unmatched_fills > 0 && ` · ${d.unmatched_fills} unmatched (Journal)`}
      </Typography>
      {d.telegram === "off" && (
        <Typography variant="body2" sx={{ mt: 0.5, opacity: 0.7 }}>
          set TP_TELEGRAM_BOT_TOKEN and TP_TELEGRAM_CHAT_ID in .env for phone alerts
        </Typography>
      )}
      {d.alerts_open.length > 0 && (
        <Typography variant="body2" sx={{ mt: 0.5, color: "warning.main" }}>
          open alerts: {d.alerts_open.join(", ")}
        </Typography>
      )}
    </Tile>
  );
}

export function SystemPage() {
  const { data: h, error } = useHealth();
  if (error) return <Alert severity="error">{error.message}</Alert>;
  if (!h) return null;
  const news = h.sources.filter((s) => !DATASET_GROUPS.has(s.source_type));
  const sets = h.sources.filter((s) => DATASET_GROUPS.has(s.source_type));
  const today = news.reduce((n, s) => n + s.items_today, 0);
  const stale = h.sources.filter((s) => s.status === "stale").length;
  const kite = h.brokers.find((b) => b.broker === "kite");

  return (
    <Stack spacing={2}>
      <LoginResult />
      {kite && !kite.valid && h.trading_day && (
        <Alert severity="warning">
          Kite is not logged in today, so there is no live market data. Use “Log in to Kite” below.
        </Alert>
      )}
      <Stack direction="row" spacing={2} useFlexGap sx={{ flexWrap: "wrap" }}>
        <Tile title="Session">
          <Typography variant="h6">{h.trading_day ? "Trading day" : "Market holiday / weekend"}</Typography>
          <Typography variant="body2" sx={{ opacity: 0.8 }}>
            polling tier: {h.tier} · config {h.config_version}
          </Typography>
        </Tile>
        <Tile title={h.feed.source === "fyers" ? "Market feed: Fyers backup" : "Kite market feed"}>
          {h.market_open ? (
            <>
              <StatusChip status={h.feed.status} />
              <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
                {h.feed.detail ?? (h.feed.at ? `since ${fmtIst(h.feed.at)}` : "not started")}
              </Typography>
            </>
          ) : (
            <>
              <StatusChip status="unknown" label="market closed" />
              <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
                {h.feed.at
                  ? `last: ${h.feed.status}${h.feed.detail ? ` (${h.feed.detail})` : ""} at ${fmtIst(h.feed.at)}`
                  : "not started"}
              </Typography>
            </>
          )}
        </Tile>
        {h.brokers.map((b) => (
          <BrokerTile key={b.broker} b={b} />
        ))}
        <Tile title="Recorded today">
          <Typography variant="h6">{fmtInt(today)} items</Typography>
          <Typography variant="body2" sx={{ opacity: 0.8 }}>
            {stale ? `${stale} source(s) stale` : "all sources and datasets healthy"}
          </Typography>
        </Tile>
        <GatekeeperTile g={h.gatekeeper} />
        <ResearcherTile r={h.researcher} />
        <GlobalAnalystTile g={h.global_analyst} />
        <StrategyTile g={h.strategy} />
        <DeliveryTile d={h.delivery} />
        <Tile title="Database backup">
          <StatusChip status={h.backup.status} />
          <Typography variant="body2" sx={{ mt: 1, opacity: 0.8 }}>
            {h.backup.status === "unknown"
              ? "no backup yet (backup container not running?)"
              : `last good: ${fmtIst(h.backup.last_ok_at)} (${fmtAgo(h.backup.last_ok_at)})` +
                (h.backup.size_bytes ? ` · ${(h.backup.size_bytes / 1048576).toFixed(1)} MB` : "")}
          </Typography>
          {h.backup.error && (
            <Typography variant="body2" sx={{ mt: 0.5, color: "error.main" }}>
              {h.backup.error}
            </Typography>
          )}
          <Stack direction="row" spacing={1} sx={{ mt: 1.5, alignItems: "center" }}>
            <Typography variant="body2" sx={{ fontWeight: 600 }}>Off-site</Typography>
            <StatusChip status={h.backup.offsite.status} />
          </Stack>
          <Typography variant="body2" sx={{ mt: 0.5, opacity: 0.8 }}>
            {h.backup.offsite.status === "off"
              ? "not set up: run scripts/offsite_setup.ps1 (encrypted copy to Google Drive)"
              : h.backup.offsite.status === "unknown"
                ? "no off-site result yet"
                : h.backup.offsite.last_ok_at
                  ? `Google Drive, encrypted: backup of ${fmtIst(h.backup.offsite.last_ok_at)}` +
                    (h.backup.offsite.kept ? ` · ${h.backup.offsite.kept} copies kept` : "")
                  : "no copy off-site yet"}
          </Typography>
          {h.backup.offsite.error && (
            <Typography variant="body2" sx={{ mt: 0.5, color: "error.main" }}>
              {h.backup.offsite.error}
            </Typography>
          )}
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
              {news.map((s) => (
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

      <DatasetHealth rows={sets} />

      <Downtime />

      <DatasetTables />

      <Coverage />
    </Stack>
  );
}
