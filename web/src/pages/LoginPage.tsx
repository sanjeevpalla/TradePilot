import { useState, type FormEvent } from "react";
import { Alert, Box, Button, InputAdornment, Paper, Stack, TextField, Typography } from "@mui/material";
import { alpha } from "@mui/material/styles";
import LockOutlined from "@mui/icons-material/LockOutlined";
import ShowChartRounded from "@mui/icons-material/ShowChartRounded";
import { useTokens } from "../theme";
import { api, unwrap, ApiError } from "../api/client";
import { useAuth } from "../store/auth";

export function LoginPage() {
  const setAuthed = useAuth((s) => s.setAuthed);
  const tokens = useTokens();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      unwrap(await api.POST("/api/v1/auth/login", { body: { password } }));
      setAuthed(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "API unreachable");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Box sx={{
      display: "grid", placeItems: "center", minHeight: "100vh", p: 2, position: "relative", overflow: "hidden",
      "&::before": {
        content: '""', position: "absolute", width: 720, height: 720, borderRadius: "50%", top: "-30%", right: "-10%",
        background: `radial-gradient(circle, ${alpha(tokens.accent, 0.22)}, transparent 65%)`, filter: "blur(10px)",
      },
      "&::after": {
        content: '""', position: "absolute", width: 600, height: 600, borderRadius: "50%", bottom: "-30%", left: "-10%",
        background: `radial-gradient(circle, ${alpha(tokens.accent2, 0.16)}, transparent 65%)`, filter: "blur(10px)",
      },
    }}>
      <Paper component="form" onSubmit={submit} variant="outlined" sx={{
        p: 4, width: "100%", maxWidth: 380, position: "relative", zIndex: 1, backdropFilter: "blur(16px)",
        background: alpha(tokens.raised, 0.75), boxShadow: tokens.mode === "dark" ? `0 24px 80px ${alpha("#000", 0.45)}` : "0 24px 70px rgba(30, 41, 80, 0.14)",
      }}>
        <Stack spacing={2.5}>
          <Stack spacing={1.5} sx={{ alignItems: "center", textAlign: "center" }}>
            <Box sx={{
              width: 52, height: 52, borderRadius: "14px", display: "grid", placeItems: "center", color: tokens.onAccent,
              background: `linear-gradient(135deg, ${tokens.accent}, ${tokens.accent2})`,
              boxShadow: `0 10px 30px ${alpha(tokens.accent, 0.4)}`,
            }}>
              <ShowChartRounded />
            </Box>
            <Box>
              <Typography variant="h5">TradePilot</Typography>
              <Typography variant="body2" sx={{ color: "text.secondary" }}>
                News-driven trade cards for NSE intraday
              </Typography>
            </Box>
          </Stack>
          <TextField
            label="Password"
            type="password"
            autoFocus
            fullWidth
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            slotProps={{ input: { startAdornment: <InputAdornment position="start"><LockOutlined fontSize="small" /></InputAdornment> } }}
          />
          {error && <Alert severity="error">{error}</Alert>}
          <Button type="submit" variant="contained" size="large" disabled={busy || !password}>
            {busy ? "Signing in…" : "Sign in"}
          </Button>
        </Stack>
      </Paper>
    </Box>
  );
}
