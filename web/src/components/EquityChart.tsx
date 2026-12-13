import { useEffect, useRef } from "react";
import { ColorType, LineSeries, LineStyle, createChart, type IChartApi, type ISeriesApi } from "lightweight-charts";

/**
 * Cumulative R after costs, one point per day (the day's last trade). One series: no legend; the crosshair
 * gives the value; a dashed zero line marks break-even. The monthly table beside it is the table view.
 */
export function EquityChart({ equity, height = 220 }: { equity: [string, number][]; height?: number }) {
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const line = useRef<ISeriesApi<"Line"> | null>(null);

  useEffect(() => {
    if (!el.current) return;
    const c = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#c9d1d9" },
      grid: { vertLines: { visible: false }, horzLines: { color: "rgba(255,255,255,0.05)" } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false },
      crosshair: { mode: 0 },
    });
    line.current = c.addSeries(LineSeries, {
      color: "#4f9cf9", lineWidth: 2, priceFormat: { type: "custom", formatter: (v: number) => `${v.toFixed(2)} R` },
    });
    line.current.createPriceLine({ price: 0, color: "rgba(201,209,217,0.4)", lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false, title: "" });
    chart.current = c;
    return () => {
      c.remove();
      chart.current = line.current = null;
    };
  }, []);

  useEffect(() => {
    const byDay = new Map<string, number>();
    equity.forEach(([d, v]) => byDay.set(d, v));
    line.current?.setData([...byDay].map(([time, value]) => ({ time, value })));
    chart.current?.timeScale().fitContent();
  }, [equity]);

  return <div ref={el} style={{ width: "100%", height }} role="img" aria-label="Cumulative R after costs by day" />;
}
