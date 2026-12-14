import { useEffect, useRef } from "react";
import {
  CandlestickSeries, ColorType, HistogramSeries, LineStyle, createChart, type IChartApi, type IPriceLine,
  type ISeriesApi, type UTCTimestamp,
} from "lightweight-charts";
import type { Schemas } from "../api/client";
import { useTokens, type Tokens } from "../theme";

/** Lightweight Charts shows UTC; shift by +05:30 so the axis reads IST (daily bars land on their date). */
const IST_OFFSET_S = 19_800;
const toTime = (iso: string) => (Math.floor(Date.parse(iso) / 1000) + IST_OFFSET_S) as UTCTimestamp;

/** A horizontal price line: a Trade Card's entry zone, SL, TP1, TP2 (HLD §5.6). */
export interface Level {
  price: number;
  color: string;
  title: string;
  dashed?: boolean;
}

interface Props {
  candles: Schemas["CandleOut"][];
  intraday: boolean;
  height?: number;
  levels?: Level[];
  fitKey?: string; // the view is fitted again only when this changes (e.g. symbol and interval)
}

function look(t: Tokens) {
  return {
    layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: t.muted, fontFamily: t.font, fontSize: 11 },
    grid: { vertLines: { color: t.wash(0.06) }, horzLines: { color: t.wash(0.06) } },
    rightPriceScale: { borderColor: t.border },
  } as const;
}

/**
 * Candle chart with volume; on a Trade Card the entry zone, SL, TP1 and TP2 are price lines (HLD §5.6).
 * TradingView attribution stays on, as the Apache 2.0 licence notes require.
 */
export function CandleChart({ candles, intraday, height = 520, levels, fitKey }: Props) {
  const t = useTokens();
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const price = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volume = useRef<ISeriesApi<"Histogram"> | null>(null);
  const lines = useRef<IPriceLine[]>([]);
  const fitted = useRef<string | null>(null);

  useEffect(() => {
    if (!el.current) return;
    const c = createChart(el.current, {
      autoSize: true,
      ...look(t),
      timeScale: { borderColor: t.border, timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
    });
    price.current = c.addSeries(CandlestickSeries, {});
    volume.current = c.addSeries(HistogramSeries, { priceScaleId: "", priceFormat: { type: "volume" } });
    volume.current.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    chart.current = c;
    return () => {
      c.remove();
      chart.current = price.current = volume.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- created once; the look follows the theme below
  }, []);

  // the theme's colours (light / dark)
  useEffect(() => {
    chart.current?.applyOptions({ ...look(t), timeScale: { borderColor: t.border } });
    price.current?.applyOptions({
      upColor: t.up, downColor: t.down, borderUpColor: t.up, borderDownColor: t.down, wickUpColor: t.up, wickDownColor: t.down,
    });
  }, [t]);

  useEffect(() => {
    chart.current?.applyOptions({ timeScale: { timeVisible: intraday } });
    price.current?.setData(candles.map((b) => ({ time: toTime(b.ts), open: b.o, high: b.h, low: b.l, close: b.c })));
    volume.current?.setData(
      candles.map((b) => ({ time: toTime(b.ts), value: b.volume, color: b.c >= b.o ? `${t.up}66` : `${t.down}66` })),
    );
    // refreshes (the live price, the forming bar) keep the trader's zoom; a new series is fitted once
    const key = `${fitKey ?? ""}|${intraday}|${candles.length ? candles[0].ts : ""}`;
    if (candles.length && fitted.current !== key) {
      chart.current?.timeScale().fitContent();
      fitted.current = key;
    }
  }, [candles, intraday, fitKey, t]);

  useEffect(() => {
    const s = price.current;
    if (!s) return;
    lines.current.forEach((l) => s.removePriceLine(l));
    lines.current = (levels ?? []).map((l) =>
      s.createPriceLine({
        price: l.price, color: l.color, title: l.title, lineWidth: 1, axisLabelVisible: true,
        lineStyle: l.dashed ? LineStyle.Dashed : LineStyle.Solid,
      }),
    );
  }, [levels]);

  return <div ref={el} style={{ width: "100%", height }} />;
}
