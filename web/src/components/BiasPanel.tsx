import { useQuery } from "@tanstack/react-query";
import { Alert, Chip, Paper, Stack, Tooltip, Typography } from "@mui/material";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";

const LABEL: Record<string, { text: string; color: "success" | "error" | "default" | "warning" }> = {
  bullish: { text: "Bullish", color: "success" },
  bearish: { text: "Bearish", color: "error" },
  neutral: { text: "Neutral", color: "default" },
  risk_off: { text: "Risk-off", color: "warning" },
};

const NAMES: Record<string, string> = {
  us_futures: "US futures",
  gift_premium: "GIFT premium",
  india_vix: "India VIX",
  usd_inr: "USD/INR",
  brent: "Brent",
  fii_flow: "FII flow",
};

function fmtValue(name: string, v: unknown): string {
  if (typeof v !== "number") return "–";
  if (name === "fii_flow") return `${v > 0 ? "+" : ""}${Math.round(v).toLocaleString("en-IN")} cr`;
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function InputChip({ name, i }: { name: string; i: Record<string, unknown> }) {
  const score = i.score as number;
  const missing = i.missing as string | undefined;
  const color = missing ? "default" : score > 0 ? "success" : score < 0 ? "error" : "default";
  const tip = missing
    ? `${missing} (scores 0)`
    : `score ${score > 0 ? "+" : ""}${score} × weight ${i.weight} · ${i.source} · ${fmtIst(i.at as string)}`;
  return (
    <Tooltip title={tip}>
      <Chip
        size="small"
        variant={missing ? "outlined" : "filled"}
        color={color}
        label={`${NAMES[name] ?? name} ${missing ? "n/a" : fmtValue(name, i.value)}`}
        sx={{ opacity: missing ? 0.6 : 1 }}
      />
    </Tooltip>
  );
}

export function BiasSummary({ b }: { b: Schemas["MarketBiasOut"] }) {
  const l = LABEL[b.label] ?? LABEL.neutral;
  const geo = b.geo as { severity?: string; event?: string; confirmed?: boolean } | null;
  // the geo flag changes only when two runs in a row agree (global_analyst.geo_confirm_runs)
  const major = geo?.severity === "major";
  // a warning only: the flag never makes the day risk-off
  const geoNote =
    geo?.confirmed === undefined || geo.confirmed === major
      ? major
        ? " · warning only, not risk-off"
        : ""
      : major
        ? " · not flagged until the next run agrees"
        : " · flag stays on until the next run agrees";
  return (
    <Stack spacing={1}>
      <Stack direction="row" spacing={1.5} useFlexGap sx={{ alignItems: "center", flexWrap: "wrap" }}>
        <Chip color={l.color} label={l.text} sx={{ fontWeight: 600 }} />
        <Typography variant="body2" sx={{ fontVariantNumeric: "tabular-nums" }}>
          B = {b.score > 0 ? "+" : ""}
          {b.score.toFixed(2)}
        </Typography>
        <Typography variant="body2" sx={{ opacity: 0.7 }}>
          {b.trigger} · {fmtIst(b.ts)}
        </Typography>
      </Stack>
      {b.risk_off && <Alert severity="warning">Risk-off: {b.risk_off_reasons.join("; ")}</Alert>}
      <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
        {Object.entries(b.inputs).map(([name, i]) => (
          <InputChip key={name} name={name} i={i as Record<string, unknown>} />
        ))}
      </Stack>
      <Typography variant="caption" sx={{ opacity: 0.75 }}>
        {b.geo_available
          ? `Geopolitics: ${geo?.severity ?? "none"}${geo?.event ? ` (${geo.event})` : ""}${geoNote}`
          : "Geopolitics not checked (no LLM): conviction capped at Medium"}
      </Typography>
    </Stack>
  );
}

const REGIME: Record<string, string> = {
  risk_off: "Risk-off",
  high_vol: "High volatility",
  trending: "Trending",
  range: "Range",
  unknown: "Regime unknown",
};

function RegimeChip() {
  const q = useQuery({
    queryKey: ["regime"],
    queryFn: async () => unwrap(await api.GET("/api/v1/regime")),
    refetchInterval: 60_000,
  });
  const r = q.data;
  if (!r) return null;
  const label = `${REGIME[r.label] ?? r.label}${r.trend ? ` (${r.trend})` : ""}`;
  const tip = [...r.reasons, ...r.event_reasons, ...r.notes].join(" · ") || "Regime is logged for analysis; it does not change the score";
  return (
    <Stack direction="row" spacing={1}>
      <Tooltip title={tip}>
        <Chip size="small" variant="outlined" label={`Regime: ${label}`} />
      </Tooltip>
      {r.event_day && (
        <Tooltip title={r.event_reasons.join(" · ")}>
          <Chip size="small" color="warning" variant="outlined" label="Event day" />
        </Tooltip>
      )}
    </Stack>
  );
}

export function BiasPanel() {
  const q = useQuery({
    queryKey: ["bias-today"],
    queryFn: async () => unwrap(await api.GET("/api/v1/bias/today")),
    refetchInterval: 60_000,
  });
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={2} sx={{ alignItems: "center", mb: 1 }}>
        <Typography variant="subtitle2">Daily market bias</Typography>
        <RegimeChip />
      </Stack>
      {q.error && <Alert severity="error">{q.error.message}</Alert>}
      {q.data?.latest ? (
        <BiasSummary b={q.data.latest} />
      ) : (
        q.data && (
          <Typography variant="body2" sx={{ opacity: 0.7 }}>
            No bias yet today. It runs at 08:45, 11:00 and 13:00 IST on trading days.
          </Typography>
        )
      )}
    </Paper>
  );
}
