import { Chip, type ChipProps } from "@mui/material";

const COLORS: Record<string, ChipProps["color"]> = {
  ok: "success", up: "success", valid: "success",
  failing: "warning", degraded: "warning", "needs key": "info", unknown: "default", disabled: "default",
  stale: "error", down: "error", expired: "error", missing: "error", failed: "error",
};

export function StatusChip({ status, label }: { status: string; label?: string }) {
  return <Chip size="small" variant="outlined" color={COLORS[status] ?? "default"} label={label ?? status} />;
}
