import React, { useMemo, useState } from "react";
import { Link as RouterLink } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert, Box, Button, Checkbox, Chip, FormControlLabel, FormGroup, IconButton, InputAdornment, Link, MenuItem,
  Paper, Stack, Switch, Table, TableBody, TableCell, TableHead, TableRow, TextField, Tooltip, Typography,
} from "@mui/material";
import UndoIcon from "@mui/icons-material/Undo";
import FlagOutlined from "@mui/icons-material/FlagOutlined";
import AccountBalanceWalletOutlined from "@mui/icons-material/AccountBalanceWalletOutlined";
import TrackChangesOutlined from "@mui/icons-material/TrackChangesOutlined";
import ScheduleOutlined from "@mui/icons-material/ScheduleOutlined";
import ShieldOutlined from "@mui/icons-material/ShieldOutlined";
import TuneOutlined from "@mui/icons-material/TuneOutlined";
import SmartToyOutlined from "@mui/icons-material/SmartToyOutlined";
import { alpha } from "@mui/material/styles";
import { useTokens } from "../theme";
import { api, unwrap, type Schemas } from "../api/client";
import { fmtIst } from "../format";

type Row = Schemas["SettingOut"];
type Value = Row["value"];
type Draft = string | boolean | number[];

const GROUP_ICON: Record<string, React.ReactElement> = {
  "Cards and daily limits": <FlagOutlined />,
  "Capital and sizing": <AccountBalanceWalletOutlined />,
  "Stop, targets and exit": <TrackChangesOutlined />,
  "Entry window and filters": <ScheduleOutlined />,
  "Safety pause": <ShieldOutlined />,
  Execution: <SmartToyOutlined />,
};

const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/;
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

function show(r: Row, v: Value): string {
  if (v == null) return "—";
  if (r.kind === "bool") return v ? "on" : "off";
  if (r.kind === "multi") {
    const xs = v as number[];
    return xs.length ? xs.map((x) => `veto ${x}`).join(", ") : "none";
  }
  if (r.kind === "number" || r.kind === "integer") {
    const n = Number(v).toLocaleString("en-IN", { maximumFractionDigits: 4 });
    if (r.unit === "₹") return `₹${n}`;
    return r.unit ? `${n} ${r.unit}` : n;
  }
  return String(v);
}

function toDraft(r: Row, v: Value): Draft {
  if (r.kind === "bool") return Boolean(v);
  if (r.kind === "multi") return [...((v as number[]) ?? [])];
  return v == null ? "" : String(v);
}

/** The draft as a value to send, or the reason it cannot be sent. */
function parse(r: Row, d: Draft): { value?: Value; error?: string } {
  if (r.kind === "bool") return { value: d as boolean };
  if (r.kind === "multi") return { value: [...(d as number[])].sort((a, b) => a - b) };
  const s = String(d).trim();
  if (r.kind === "choice") return { value: s };
  if (r.kind === "time") {
    if (!HHMM.test(s)) return { error: "HH:MM" };
    if (s < String(r.min) || s > String(r.max)) return { error: `${r.min}–${r.max}` };
    return { value: s };
  }
  if (s === "") return { error: "required" };
  const n = Number(s);
  if (!Number.isFinite(n)) return { error: "a number" };
  if (r.kind === "integer" && !Number.isInteger(n)) return { error: "a whole number" };
  if (n < Number(r.min) || n > Number(r.max)) return { error: `${r.min}–${r.max}` };
  return { value: n };
}

function Field({ r, d, error, onChange }: { r: Row; d: Draft; error?: string; onChange: (d: Draft) => void }) {
  if (r.kind === "bool")
    return <Switch checked={d as boolean} onChange={(e) => onChange(e.target.checked)} />;
  if (r.kind === "multi") {
    const xs = d as number[];
    return (
      <FormGroup row>
        {r.choices.map((c) => (
          <FormControlLabel key={c} label={`veto ${c}`} control={
            <Checkbox size="small" checked={xs.includes(Number(c))}
              onChange={(e) => onChange(e.target.checked ? [...xs, Number(c)] : xs.filter((x) => x !== Number(c)))} />
          } />
        ))}
      </FormGroup>
    );
  }
  if (r.kind === "choice")
    return (
      <TextField select size="small" value={d} onChange={(e) => onChange(e.target.value)} sx={{ width: 180 }}>
        {r.choices.map((c) => <MenuItem key={c} value={String(c)}>{String(c)}</MenuItem>)}
      </TextField>
    );
  const unit = r.unit && r.kind !== "time" ? r.unit : "";
  return (
    <TextField size="small" value={d} onChange={(e) => onChange(e.target.value)} error={!!error}
      helperText={error ?? (r.kind === "time" ? `${r.min}–${r.max} IST` : `${r.min}–${r.max}`)}
      type={r.kind === "time" ? "time" : "number"} sx={{ width: 180 }}
      slotProps={{
        htmlInput: r.kind === "time" ? { min: r.min, max: r.max } : { min: r.min, max: r.max, step: r.kind === "integer" ? 1 : "any" },
        input: unit ? { endAdornment: <InputAdornment position="end">{unit}</InputAdornment> } : undefined,
      }} />
  );
}

export function SettingsPage() {
  const qc = useQueryClient();
  const tokens = useTokens();
  const q = useQuery({ queryKey: ["settings"], queryFn: async () => unwrap(await api.GET("/api/v1/settings")) });
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [resets, setResets] = useState<Set<string>>(new Set());
  const [note, setNote] = useState("");

  const rows = useMemo(() => q.data?.settings ?? [], [q.data]);
  const groups = useMemo(() => [...new Set(rows.map((r) => r.group))], [rows]);

  // what Save would send: edits that differ from what runs now, and settings put back to the file
  const pending = useMemo(() => {
    const changes: Record<string, Value> = {};
    const errors: Record<string, string> = {};
    for (const r of rows) {
      if (resets.has(r.key)) { changes[r.key] = null; continue; }
      if (!(r.key in drafts)) continue;
      const p = parse(r, drafts[r.key]);
      if (p.error) errors[r.key] = p.error;
      else if (!same(p.value, r.value)) changes[r.key] = p.value as Value;
    }
    return { changes, errors };
  }, [rows, drafts, resets]);
  const n = Object.keys(pending.changes).length;
  const blocked = Object.keys(pending.errors).length > 0;

  const done = (data: Schemas["SettingsOut"]) => {
    qc.setQueryData(["settings"], data);
    qc.invalidateQueries({ queryKey: ["learning"] });
    setDrafts({});
    setResets(new Set());
    setNote("");
  };
  const save = useMutation({
    mutationFn: async () => unwrap(await api.PUT("/api/v1/settings", { body: { changes: pending.changes, note } })),
    onSuccess: done,
  });
  const resetAll = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/settings/reset", { body: { note } })),
    onSuccess: done,
  });

  if (q.isLoading) return <Typography>Loading…</Typography>;
  if (q.error) return <Alert severity="error">{q.error.message}</Alert>;
  const data = q.data!;
  const overridden = rows.filter((r) => r.overridden).length;
  const byKey = Object.fromEntries(rows.map((r) => [r.key, r]));

  const edit = (k: string, d: Draft) => {
    setDrafts({ ...drafts, [k]: d });
    if (resets.has(k)) { const s = new Set(resets); s.delete(k); setResets(s); }
  };
  const toFile = (k: string) => {
    const { [k]: _, ...rest } = drafts;
    setDrafts(rest);
    setResets(new Set(resets).add(k));
  };

  return (
    <Stack spacing={2} sx={{ maxWidth: 1180 }}>
      <Box>
        <Typography variant="body2" sx={{ color: "text.secondary", maxWidth: 900 }}>
          Sizing, daily limits, the target ladder, the entry window and the safety pause. Saved over the config file and
          used from the next pipeline run (within a minute in session); cards already sent keep their numbers. Learned
          values (score cut-offs, stop distance, RSI limits) change only through{" "}
          <Link component={RouterLink} to="/proposals">Proposals</Link>, after a replay.
        </Typography>
      </Box>

      <Paper variant="outlined" sx={{
        p: 1.5, position: "sticky", top: 76, zIndex: 2, backdropFilter: "blur(14px)",
        background: alpha(tokens.raised, 0.88), boxShadow: n ? tokens.shadow : "none",
        borderColor: n ? alpha(tokens.accent, 0.45) : tokens.border,
      }}>
        <Stack direction="row" spacing={1.5} useFlexGap sx={{ alignItems: "center", flexWrap: "wrap" }}>
          <Chip size="small" color={overridden ? "primary" : "default"}
            label={overridden ? `${overridden} changed from the file` : "all from the config file"} />
          <Typography variant="caption" sx={{ opacity: 0.7, fontFamily: "monospace" }}>
            config {data.effective_version}{data.effective_version !== data.base_version && ` (file ${data.base_version})`}
          </Typography>
          <Box sx={{ flex: 1 }} />
          <TextField size="small" placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)}
            sx={{ width: 240 }} />
          <Button disabled={!n && !Object.keys(drafts).length && !resets.size}
            onClick={() => { setDrafts({}); setResets(new Set()); }}>Discard</Button>
          <Button variant="contained" disabled={!n || blocked || save.isPending} onClick={() => save.mutate()}>
            {n ? `Save ${n} change${n > 1 ? "s" : ""}` : "Save"}
          </Button>
          <Tooltip title="Every setting back to the config file">
            <span>
              <Button color="warning" disabled={!overridden || resetAll.isPending}
                onClick={() => { if (window.confirm("Put every setting back to the config file?")) resetAll.mutate(); }}>
                Reset all
              </Button>
            </span>
          </Tooltip>
        </Stack>
        {save.error && <Alert severity="error" sx={{ mt: 1 }}>{save.error.message}</Alert>}
        {resetAll.error && <Alert severity="error" sx={{ mt: 1 }}>{resetAll.error.message}</Alert>}
        {blocked && <Alert severity="warning" sx={{ mt: 1 }}>Fix the highlighted values to save.</Alert>}
      </Paper>

      {groups.map((g) => {
        const list = rows.filter((r) => r.group === g);
        const changedHere = list.filter((r) => r.overridden).length;
        return (
          <Paper key={g} variant="outlined" sx={{ p: 0, overflow: "hidden" }}>
            <Stack direction="row" spacing={1.5} sx={{ alignItems: "center", px: 2.5, py: 1.75, borderBottom: 1, borderColor: "divider" }}>
              <Box sx={{
                width: 32, height: 32, borderRadius: "9px", display: "grid", placeItems: "center", color: tokens.mode === "dark" ? "primary.light" : "primary.dark",
                bgcolor: alpha(tokens.accent, 0.12), "& svg": { fontSize: 18 },
              }}>{GROUP_ICON[g] ?? <TuneOutlined />}</Box>
              <Typography variant="subtitle1" sx={{ flex: 1 }}>{g}</Typography>
              {changedHere > 0 && <Chip size="small" color="primary" label={`${changedHere} changed`} />}
            </Stack>
            {list.map((r, i) => {
              const d = r.key in drafts ? drafts[r.key] : toDraft(r, resets.has(r.key) ? r.file_value : r.value);
              const changed = r.key in pending.changes;
              return (
                <Box key={r.key} sx={{
                  display: "grid", gap: 2, alignItems: "start", px: 2.5, py: 1.5,
                  gridTemplateColumns: { xs: "1fr", md: "minmax(0, 1fr) 260px 220px" },
                  borderTop: i ? 1 : 0, borderColor: "divider",
                  bgcolor: changed ? alpha(tokens.accent, 0.07) : undefined,
                  boxShadow: changed ? `inset 3px 0 0 ${tokens.accent}` : undefined,
                  transition: "background-color 120ms",
                }}>
                  <Box sx={{ pt: 0.75 }}>
                    <Typography variant="body2" sx={{ fontWeight: 550 }}>{r.meaning}</Typography>
                    <Typography variant="caption" sx={{ color: "text.secondary", fontFamily: "ui-monospace, monospace", fontSize: 11 }}>
                      {r.key}
                    </Typography>
                  </Box>
                  <Box><Field r={r} d={d} error={pending.errors[r.key]} onChange={(x) => edit(r.key, x)} /></Box>
                  <Box sx={{ pt: 0.75 }}>
                    {resets.has(r.key) ? (
                      <Chip size="small" color="warning" label="back to the file on save" />
                    ) : r.overridden ? (
                      <Stack direction="row" spacing={0.5} sx={{ alignItems: "center" }}>
                        <Tooltip title={r.updated_at ? `changed ${fmtIst(r.updated_at)}` : ""}>
                          <Chip size="small" color="primary" variant="outlined" label={`file: ${show(r, r.file_value)}`} />
                        </Tooltip>
                        <Tooltip title="Back to the config file value">
                          <IconButton size="small" onClick={() => toFile(r.key)}><UndoIcon fontSize="small" /></IconButton>
                        </Tooltip>
                      </Stack>
                    ) : (
                      <Typography variant="caption" sx={{ color: "text.secondary" }}>config file</Typography>
                    )}
                  </Box>
                </Box>
              );
            })}
          </Paper>
        );
      })}

      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle1" sx={{ mb: 1 }}>Change history</Typography>
        {data.history.length === 0 ? (
          <Typography variant="body2" sx={{ opacity: 0.7 }}>No changes yet: everything runs from the config file.</Typography>
        ) : (
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>When</TableCell>
                <TableCell>Setting</TableCell>
                <TableCell>From</TableCell>
                <TableCell>To</TableCell>
                <TableCell>Note</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {data.history.map((h) => {
                const r = byKey[h.key];
                const fmt = (v: Value) => (v == null ? "file" : r ? show(r, v) : JSON.stringify(v));
                return (
                  <TableRow key={h.id}>
                    <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtIst(h.ts)}</TableCell>
                    <TableCell>{r?.meaning ?? h.key}</TableCell>
                    <TableCell>{fmt(h.old)}</TableCell>
                    <TableCell>{fmt(h.new)}</TableCell>
                    <TableCell>{h.note}</TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        )}
      </Paper>
    </Stack>
  );
}
