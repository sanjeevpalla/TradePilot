import { useQuery } from "@tanstack/react-query";
import { Chip, Table, TableBody, TableCell, TableHead, TableRow, Tooltip, Typography } from "@mui/material";
import { api, unwrap } from "../api/client";

const STATE: Record<string, { label: string; color: "success" | "error" | "warning" | "default"; tip: string }> = {
  confirming: { label: "confirming", color: "success", tip: "Price moved with the news on heavy volume" },
  contradicting: { label: "contradicting", color: "error", tip: "Price moved against the news on heavy volume" },
  priced_in: { label: "priced in", color: "warning", tip: "The stock had already moved with the news before it broke" },
  unreacted: { label: "unreacted", color: "default", tip: "No clear reaction yet" },
};

function num(v: number | null | undefined, digits = 2): string {
  if (v == null) return "–";
  return `${v > 0 ? "+" : ""}${v.toFixed(digits)}`;
}

/** How the price has reacted to the event, per stock (HLD §5.3.2). Logged; it does not change the score. */
export function ReactionTable({ clusterId }: { clusterId: number }) {
  const q = useQuery({
    queryKey: ["reaction", clusterId],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/events/{cluster_id}/reaction", { params: { path: { cluster_id: clusterId } } })),
    refetchInterval: 60_000,
  });
  if (!q.data || q.data.items.length === 0) return null;
  return (
    <>
      <Typography variant="subtitle2">Market reaction</Typography>
      <Table size="small">
        <TableHead>
          <TableRow>
            <TableCell>Stock</TableCell>
            <TableCell>State</TableCell>
            <TableCell>
              <Tooltip title="Move since the first report, in 5-minute ATR (late above 2)"><span>Move</span></Tooltip>
            </TableCell>
            <TableCell>
              <Tooltip title="Return since the news net of the sector index (else Nifty), in ATR"><span>Abnormal</span></Tooltip>
            </TableCell>
            <TableCell>
              <Tooltip title="Volume since the news vs the 20-day average for the same time of day"><span>RVOL</span></Tooltip>
            </TableCell>
            <TableCell>
              <Tooltip title="Drift before the news: last hour (ATR) / 5 days (daily ATR), net of Nifty"><span>Pre-drift</span></Tooltip>
            </TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {q.data.items.map((r) => {
            const s = STATE[r.state] ?? STATE.unreacted;
            const why = [...r.reasons, ...r.notes].join(" · ");
            return (
              <TableRow key={r.symbol}>
                <TableCell sx={{ fontWeight: 600 }}>{r.symbol}</TableCell>
                <TableCell>
                  <Tooltip title={why || s.tip}>
                    <Chip size="small" color={s.color} label={s.label} />
                  </Tooltip>
                  {r.late && (
                    <Tooltip title="Moved more than 2 ATR with the news since the first report: S is halved unless T confirms the news (Spec §7.5)">
                      <Chip size="small" variant="outlined" color="warning" label="late" sx={{ ml: 0.5 }} />
                    </Tooltip>
                  )}
                </TableCell>
                <TableCell>{num(r.move_atr)}</TableCell>
                <TableCell>{num(r.abnormal_sector_atr ?? r.abnormal_nifty_atr)}</TableCell>
                <TableCell>{r.rvol == null ? "–" : r.rvol.toFixed(1)}</TableCell>
                <TableCell>
                  {num(r.pre_drift_60m_atr)} / {num(r.pre_drift_5d_atr)}
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </>
  );
}
