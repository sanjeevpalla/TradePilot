import { useEffect, useState } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AppBar, Box, Button, Stack, Tab, Tabs, Toolbar, Tooltip, Typography } from "@mui/material";
import { api, unwrap } from "../api/client";
import { useAuth } from "../store/auth";
import { useCardEvents } from "../api/live";
import { StatusChip } from "./StatusChip";

const TABS = [
  { path: "/cards", label: "Cards" },
  { path: "/journal", label: "Journal" },
  { path: "/reviews", label: "Reviews" },
  { path: "/proposals", label: "Proposals" },
  { path: "/evaluation", label: "Evaluation" },
  { path: "/metrics", label: "Metrics" },
  { path: "/settings", label: "Settings" },
  { path: "/system", label: "System" },
  { path: "/news", label: "News" },
  { path: "/events", label: "Events" },
  { path: "/sentiment", label: "Sentiment" },
  { path: "/market", label: "Market" },
];
// Screens of later milestones (HLD §5.6), shown so the roadmap is visible.
const LATER = ["Reviews"];

function IstClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);
  const text = now.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false });
  return <Typography sx={{ fontVariantNumeric: "tabular-nums", opacity: 0.8 }}>{text} IST</Typography>;
}

export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: async () => unwrap(await api.GET("/api/v1/health")),
    refetchInterval: 15_000,
  });
}

export function Layout() {
  const nav = useNavigate();
  const { pathname } = useLocation();
  const qc = useQueryClient();
  const setAuthed = useAuth((s) => s.setAuthed);
  const health = useHealth();
  const live = useCardEvents();
  const current = TABS.find((t) => pathname.startsWith(t.path))?.path ?? false;

  const logout = async () => {
    await api.POST("/api/v1/auth/logout");
    qc.clear();
    setAuthed(false);
  };

  return (
    <Box sx={{ minHeight: "100vh" }}>
      <AppBar position="sticky" color="default" elevation={0} sx={{ borderBottom: 1, borderColor: "divider" }}>
        <Toolbar variant="dense" sx={{ gap: 2 }}>
          <Typography variant="h6" sx={{ fontWeight: 700, mr: 2 }}>
            TradePilot
          </Typography>
          <Tabs value={current} onChange={(_, v) => nav(v)} textColor="inherit">
            {TABS.map((t) => (
              <Tab key={t.path} value={t.path} label={t.label} />
            ))}
            {LATER.map((l) => (
              <Tooltip key={l} title="Arrives with the pipeline milestones">
                <span>
                  <Tab label={l} disabled />
                </span>
              </Tooltip>
            ))}
          </Tabs>
          <Box sx={{ flex: 1 }} />
          <Stack direction="row" spacing={1.5} sx={{ alignItems: "center" }}>
            {health.data && (
              <>
                <StatusChip status={health.data.status} label={`system ${health.data.status}`} />
                <StatusChip
                  status={health.data.trading_day ? health.data.feed.status : "unknown"}
                  label={health.data.trading_day ? `feed ${health.data.feed.status}` : "market closed"}
                />
              </>
            )}
            {health.isError && <StatusChip status="down" label="API unreachable" />}
            <Tooltip title={live ? "Cards update live" : "Live updates reconnecting; cards still refresh every minute"}>
              <span>
                <StatusChip status={live ? "ok" : "unknown"} label={live ? "live" : "offline"} />
              </span>
            </Tooltip>
            <IstClock />
            <Button size="small" onClick={logout}>
              Sign out
            </Button>
          </Stack>
        </Toolbar>
      </AppBar>
      <Box component="main" sx={{ p: 2 }}>
        <Outlet />
      </Box>
    </Box>
  );
}
