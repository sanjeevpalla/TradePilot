import { useEffect, useState, type ReactElement } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AppBar, Box, Drawer, IconButton, List, ListItemButton, ListItemIcon, ListItemText, Stack, Toolbar, Tooltip,
  Typography, useMediaQuery, useTheme,
} from "@mui/material";
import { alpha } from "@mui/material/styles";
import ViewAgendaOutlined from "@mui/icons-material/ViewAgendaOutlined";
import MenuBookOutlined from "@mui/icons-material/MenuBookOutlined";
import HistoryOutlined from "@mui/icons-material/HistoryOutlined";
import RateReviewOutlined from "@mui/icons-material/RateReviewOutlined";
import ScienceOutlined from "@mui/icons-material/ScienceOutlined";
import FactCheckOutlined from "@mui/icons-material/FactCheckOutlined";
import InsightsOutlined from "@mui/icons-material/InsightsOutlined";
import CandlestickChartOutlined from "@mui/icons-material/CandlestickChartOutlined";
import SentimentSatisfiedAltOutlined from "@mui/icons-material/SentimentSatisfiedAltOutlined";
import NewspaperOutlined from "@mui/icons-material/NewspaperOutlined";
import EventNoteOutlined from "@mui/icons-material/EventNoteOutlined";
import LinkOutlined from "@mui/icons-material/LinkOutlined";
import TuneOutlined from "@mui/icons-material/TuneOutlined";
import MonitorHeartOutlined from "@mui/icons-material/MonitorHeartOutlined";
import LogoutOutlined from "@mui/icons-material/LogoutOutlined";
import MenuOutlined from "@mui/icons-material/MenuOutlined";
import ShowChartRounded from "@mui/icons-material/ShowChartRounded";
import { api, unwrap } from "../api/client";
import { useAuth } from "../store/auth";
import { useCardEvents } from "../api/live";
import { useTokens } from "../theme";
import { useThemeMode } from "../store/themeMode";
import LightModeOutlined from "@mui/icons-material/LightModeOutlined";
import DarkModeOutlined from "@mui/icons-material/DarkModeOutlined";
import { StatusChip } from "./StatusChip";

type NavItem = { path: string; label: string; icon: ReactElement; hint: string };
const NAV: { group: string; items: NavItem[] }[] = [
  {
    group: "Trading",
    items: [
      { path: "/cards", label: "Cards", icon: <ViewAgendaOutlined />, hint: "Today's trade cards and candidates" },
      { path: "/history", label: "History", icon: <HistoryOutlined />, hint: "Every card, by date" },
      { path: "/journal", label: "Journal", icon: <MenuBookOutlined />, hint: "What you took, from Kite" },
      { path: "/reviews", label: "Reviews", icon: <RateReviewOutlined />, hint: "Why each closed card won or lost" },
      { path: "/proposals", label: "Proposals", icon: <ScienceOutlined />, hint: "Champion and challengers" },
    ],
  },
  {
    group: "Analysis",
    items: [
      { path: "/metrics", label: "Metrics", icon: <InsightsOutlined />, hint: "Paper results and go-live gates" },
      { path: "/evaluation", label: "Evaluation", icon: <FactCheckOutlined />, hint: "Labels, accuracy and alpha decay" },
      { path: "/market", label: "Market", icon: <CandlestickChartOutlined />, hint: "Indices, breadth and the universe" },
      { path: "/sentiment", label: "Sentiment", icon: <SentimentSatisfiedAltOutlined />, hint: "Per-stock sentiment" },
      { path: "/news", label: "News", icon: <NewspaperOutlined />, hint: "Every item the sources recorded" },
      { path: "/events", label: "Events", icon: <EventNoteOutlined />, hint: "News clustered into events" },
      { path: "/entities", label: "Entities", icon: <LinkOutlined />, hint: "Confirm LLM stock links and aliases" },
    ],
  },
  {
    group: "System",
    items: [
      { path: "/settings", label: "Settings", icon: <TuneOutlined />, hint: "Sizing, limits, ladder and entry window" },
      { path: "/system", label: "System", icon: <MonitorHeartOutlined />, hint: "Services, sources and logins" },
    ],
  },
];
const ITEMS = NAV.flatMap((g) => g.items);
const WIDTH = 236;

function IstClock() {
  const tokens = useTokens();
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);
  const text = now.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false });
  return (
    <Box sx={{
      px: 1.25, py: 0.5, borderRadius: "9px", border: 1, borderColor: "divider", bgcolor: tokens.wash(0.04),
      fontVariantNumeric: "tabular-nums", fontWeight: 600, fontSize: 12.5, whiteSpace: "nowrap",
    }}>
      {text} <Box component="span" sx={{ color: "text.secondary", fontWeight: 500 }}>IST</Box>
    </Box>
  );
}

export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: async () => unwrap(await api.GET("/api/v1/health")),
    refetchInterval: 15_000,
  });
}

function Brand() {
  const tokens = useTokens();
  return (
    <Stack direction="row" spacing={1.25} sx={{ alignItems: "center", px: 1, py: 0.5 }}>
      <Box sx={{
        width: 34, height: 34, borderRadius: "10px", display: "grid", placeItems: "center", color: tokens.onAccent,
        background: `linear-gradient(135deg, ${tokens.accent}, ${tokens.accent2})`,
        boxShadow: `0 6px 20px ${alpha(tokens.accent, 0.35)}`,
      }}>
        <ShowChartRounded fontSize="small" />
      </Box>
      <Box>
        <Typography sx={{ fontWeight: 750, fontSize: 16, letterSpacing: "-0.02em", lineHeight: 1.1 }}>TradePilot</Typography>
        <Typography variant="caption" sx={{ color: "text.secondary", fontSize: 11 }}>NSE intraday co-pilot</Typography>
      </Box>
    </Stack>
  );
}

function Sidebar({ current, onPick }: { current?: string; onPick: (path: string) => void }) {
  const tokens = useTokens();
  return (
    <Stack sx={{ height: "100%", p: 1.5, gap: 2 }}>
      <Brand />
      <Box sx={{ flex: 1, overflowY: "auto", overflowX: "hidden", pl: 1.5, ml: -1.5 }}>
        {NAV.map((g) => (
          <Box key={g.group} sx={{ mb: 1.5 }}>
            <Typography variant="overline" sx={{ color: "text.secondary", px: 1.5, opacity: 0.8 }}>{g.group}</Typography>
            <List dense disablePadding>
              {g.items.map((t) => {
                const on = current === t.path;
                return (
                  <Tooltip key={t.path} title={t.hint} placement="right" enterDelay={600}>
                    <ListItemButton selected={on} onClick={() => onPick(t.path)} sx={{
                      mb: 0.25, py: 0.75, position: "relative",
                      color: on ? (tokens.mode === "dark" ? "primary.light" : "primary.dark") : "text.secondary",
                      "&.Mui-selected": { bgcolor: alpha(tokens.accent, 0.12) },
                      "&.Mui-selected:hover": { bgcolor: alpha(tokens.accent, 0.18) },
                      "&:hover": { color: "text.primary" },
                      "&::before": on ? {
                        content: '""', position: "absolute", left: -12, top: 8, bottom: 8, width: 3, borderRadius: 3,
                        bgcolor: "primary.main",
                      } : {},
                    }}>
                      <ListItemIcon sx={{ minWidth: 34, color: "inherit", "& svg": { fontSize: 19 } }}>{t.icon}</ListItemIcon>
                      <ListItemText primary={t.label} slotProps={{ primary: { sx: { fontWeight: on ? 650 : 550, fontSize: 13.5 } } }} />
                    </ListItemButton>
                  </Tooltip>
                );
              })}
            </List>
          </Box>
        ))}
      </Box>
    </Stack>
  );
}

export function Layout() {
  const nav = useNavigate();
  const { pathname } = useLocation();
  const qc = useQueryClient();
  const setAuthed = useAuth((s) => s.setAuthed);
  const health = useHealth();
  const live = useCardEvents();
  const muiTheme = useTheme();
  const wide = useMediaQuery(muiTheme.breakpoints.up("md"));
  const [open, setOpen] = useState(false);
  const tokens = useTokens();
  const { mode, toggle } = useThemeMode();
  const item = ITEMS.find((t) => pathname.startsWith(t.path));

  const logout = async () => {
    await api.POST("/api/v1/auth/logout");
    qc.clear();
    setAuthed(false);
  };
  const pick = (path: string) => {
    nav(path);
    setOpen(false);
  };
  const paper = { width: WIDTH, bgcolor: alpha(tokens.surface, tokens.mode === "dark" ? 0.9 : 0.8), borderRight: 1, borderColor: "divider", backdropFilter: "blur(12px)" };

  return (
    <Box sx={{ display: "flex", minHeight: "100vh" }}>
      {wide ? (
        <Drawer variant="permanent" sx={{ width: WIDTH, flexShrink: 0, "& .MuiDrawer-paper": paper }}>
          <Sidebar current={item?.path} onPick={pick} />
        </Drawer>
      ) : (
        <Drawer open={open} onClose={() => setOpen(false)} sx={{ "& .MuiDrawer-paper": paper }}>
          <Sidebar current={item?.path} onPick={pick} />
        </Drawer>
      )}
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <AppBar position="sticky" color="transparent" elevation={0} sx={{
          borderBottom: 1, borderColor: "divider", bgcolor: alpha(tokens.bg, 0.75), backdropFilter: "blur(14px)",
        }}>
          <Toolbar sx={{ gap: 1.5, minHeight: { xs: 60 } }}>
            {!wide && (
              <IconButton onClick={() => setOpen(true)} aria-label="menu"><MenuOutlined /></IconButton>
            )}
            <Box sx={{ minWidth: 0 }}>
              <Typography sx={{ fontWeight: 700, fontSize: 17, letterSpacing: "-0.015em", lineHeight: 1.2 }} noWrap>
                {item?.label ?? "TradePilot"}
              </Typography>
              {item && (
                <Typography variant="caption" sx={{ color: "text.secondary", display: { xs: "none", sm: "block" } }} noWrap>
                  {item.hint}
                </Typography>
              )}
            </Box>
            <Box sx={{ flex: 1 }} />
            <Stack direction="row" spacing={1} sx={{ alignItems: "center", display: { xs: "none", sm: "flex" } }}>
              {health.data && (
                <>
                  <StatusChip status={health.data.status} label={`System ${health.data.status}`} />
                  <StatusChip
                    status={health.data.trading_day ? health.data.feed.status : "unknown"}
                    label={
                      !health.data.trading_day
                        ? "Market closed"
                        : `Feed ${health.data.feed.status}${health.data.feed.source === "fyers" ? " · Fyers backup" : ""}`
                    }
                  />
                </>
              )}
              {health.isError && <StatusChip status="down" label="API unreachable" />}
              <Tooltip title={live ? "Cards update live" : "Live updates reconnecting; cards still refresh every minute"}>
                <span>
                  <StatusChip status={live ? "ok" : "unknown"} label={live ? "Live" : "Offline"} pulse={live} />
                </span>
              </Tooltip>
            </Stack>
            <IstClock />
            <Tooltip title={mode === "light" ? "Dark theme" : "Light theme"}>
              <IconButton onClick={toggle} size="small" sx={{ border: 1, borderColor: "divider" }} aria-label="switch theme">
                {mode === "light" ? <DarkModeOutlined fontSize="small" /> : <LightModeOutlined fontSize="small" />}
              </IconButton>
            </Tooltip>
            <Tooltip title="Sign out">
              <IconButton onClick={logout} size="small" sx={{ border: 1, borderColor: "divider" }} aria-label="sign out">
                <LogoutOutlined fontSize="small" />
              </IconButton>
            </Tooltip>
          </Toolbar>
        </AppBar>
        <Box component="main" sx={{ p: { xs: 1.5, md: 3 }, maxWidth: 1680, mx: "auto" }}>
          <Outlet />
        </Box>
      </Box>
    </Box>
  );
}
