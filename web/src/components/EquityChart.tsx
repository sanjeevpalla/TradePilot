import { useEffect, useRef } from "react";
import { ColorType, LineSeries, LineStyle, createChart, type IChartApi, type IPriceLine, type ISeriesApi } from "lightweight-charts";
import { useTokens } from "../theme";

/**
 * Cumulative R after costs, one point per day (the day's last trade). One series: no legend; the crosshair
 * gives the value; a dashed zero line marks break-even. The monthly table beside it is the table view.
 */
export function EquityChart({ equity, height = 220 }: { equity: [string, number][]; height?: number }) {
  const t = useTokens();
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const line = useRef<ISeriesApi<"Line"> | null>(null);
  const zero = useRef<IPriceLine | null>(null);

  useEffect(() => {
    if (!el.current) return;
    const c = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, fontSize: 11 },
      grid: { vertLines: { visible: false } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false },
      crosshair: { mode: 0 },
    });
    line.current = c.addSeries(LineSeries, {
      lineWidth: 2, priceFormat: { type: "custom", formatter: (v: number) => `${v.toFixed(2)} R` },
    });
    zero.current = line.current.createPriceLine({ price: 0, color: "rgba(140,150,170,0.5)", lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false, title: "" });
    chart.current = c;
    return () => {
      c.remove();
      chart.current = line.current = null;
      zero.current = null;
    };
  }, []);

  // the theme's colours (light / dark)
  useEffect(() => {
    chart.current?.applyOptions({
      layout: { textColor: t.muted, fontFamily: t.font }, grid: { horzLines: { color: t.wash(0.07) } },
    });
    line.current?.applyOptions({ color: t.accent });
    zero.current?.applyOptions({ color: t.wash(0.4) });
  }, [t]);

  useEffect(() => {
    const byDay = new Map<string, number>();
    equity.forEach(([d, v]) => byDay.set(d, v));
    line.current?.setData([...byDay].map(([time, value]) => ({ time, value })));
    chart.current?.timeScale().fitContent();
  }, [equity]);

  return <div ref={el} style={{ width: "100%", height }} role="img" aria-label="Cumulative R after costs by day" />;
}
