import { Box, Chip } from "@mui/material";
import { alpha, keyframes, useTheme } from "@mui/material/styles";

type Tone = "success" | "warning" | "info" | "error" | "default";
const TONE: Record<string, Tone> = {
  ok: "success", up: "success", valid: "success", running: "success",
  failing: "warning", degraded: "warning", "needs key": "info", unknown: "default", disabled: "default",
  stale: "error", down: "error", expired: "error", missing: "error", failed: "error", rejected: "error",
};

const pulse = keyframes`
  0% { box-shadow: 0 0 0 0 currentColor; }
  70% { box-shadow: 0 0 0 5px transparent; }
  100% { box-shadow: 0 0 0 0 transparent; }
`;

/** A status pill: a coloured dot and a label; ``pulse`` for something live. */
export function StatusChip({ status, label, pulse: live }: { status: string; label?: string; pulse?: boolean }) {
  const theme = useTheme();
  const tone = TONE[status] ?? "default";
  const color = tone === "default" ? theme.palette.text.secondary : theme.palette[tone].main;
  return (
    <Chip
      size="small"
      variant="outlined"
      label={label ?? status}
      icon={
        <Box component="span" sx={{
          width: 7, height: 7, borderRadius: "50%", bgcolor: color, color: alpha(color, 0.6), ml: "8px !important",
          animation: live ? `${pulse} 2s infinite` : undefined,
        }} />
      }
      sx={{
        borderColor: alpha(color, 0.35), bgcolor: alpha(color, 0.08), color: "text.primary", fontWeight: 600,
        "& .MuiChip-label": { pl: 0.9 },
      }}
    />
  );
}
