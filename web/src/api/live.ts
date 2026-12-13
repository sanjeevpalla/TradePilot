import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

export interface CardEvent {
  type: "new" | "status" | "paused" | "ping";
  card_id?: number;
  symbol?: string;
  status?: string;
  price?: number;
  ts?: string;
}

/**
 * Live card updates over /ws/cards (same sign-in cookie). Each event refetches the cards, the journal and
 * the health tiles; the socket reconnects with back-off. Returns whether it is connected.
 */
export function useCardEvents(onEvent?: (e: CardEvent) => void): boolean {
  const qc = useQueryClient();
  const [live, setLive] = useState(false);
  useEffect(() => {
    let ws: WebSocket | null = null;
    let closed = false;
    let wait = 1000;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws/cards`);
      ws.onopen = () => {
        setLive(true);
        wait = 1000;
      };
      ws.onmessage = (m) => {
        const e = JSON.parse(m.data) as CardEvent;
        if (e.type === "ping") return;
        qc.invalidateQueries({ queryKey: ["cards"] });
        qc.invalidateQueries({ queryKey: ["journal"] });
        qc.invalidateQueries({ queryKey: ["card-journal", e.card_id] });
        qc.invalidateQueries({ queryKey: ["health"] });
        qc.invalidateQueries({ queryKey: ["strategy-state"] });
        onEvent?.(e);
      };
      ws.onclose = () => {
        setLive(false);
        if (closed) return;
        timer = setTimeout(connect, wait);
        wait = Math.min(wait * 2, 30_000);
      };
    };
    connect();
    return () => {
      closed = true;
      clearTimeout(timer);
      ws?.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qc]);
  return live;
}
