import { useState, type FormEvent } from "react";
import { Alert, Box, Button, Paper, Stack, TextField, Typography } from "@mui/material";
import { api, unwrap, ApiError } from "../api/client";
import { useAuth } from "../store/auth";

export function LoginPage() {
  const setAuthed = useAuth((s) => s.setAuthed);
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
    <Box sx={{ display: "grid", placeItems: "center", height: "100vh" }}>
      <Paper component="form" onSubmit={submit} sx={{ p: 4, width: 360 }} variant="outlined">
        <Stack spacing={2}>
          <Typography variant="h5" sx={{ fontWeight: 700 }}>
            TradePilot
          </Typography>
          <TextField
            label="Password"
            type="password"
            autoFocus
            fullWidth
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {error && <Alert severity="error">{error}</Alert>}
          <Button type="submit" variant="contained" disabled={busy || !password}>
            Sign in
          </Button>
        </Stack>
      </Paper>
    </Box>
  );
}
