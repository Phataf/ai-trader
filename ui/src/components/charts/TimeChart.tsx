import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  createChart,
  type IChartApi,
  LineSeries,
  LineStyle,
  type MouseEventParams,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { useI18n } from "@/i18n";
import { formatUtc } from "@/lib/time";
import s from "./charts.module.css";
import { type ChartColors, useThemeColors } from "./useThemeColors";

export interface LineSpec {
  id: string;
  label: string;
  color: keyof ChartColors;
  points: { t: string; v: string }[];
}

export interface CandleSpec {
  label: string;
  points: { t: string; o: string; h: string; l: string; c: string }[];
  priceLines?: { price: string; label: string; tone: "neutral" | "neg" | "pos" | "accent" }[];
}

interface TimeChartProps {
  lines?: LineSpec[];
  candles?: CandleSpec;
  height?: number;
  /** Text alternative read by screen readers. */
  summary: string;
  /** Formats an exact decimal string for the hover read-out. */
  format: (value: string) => string;
  footer?: ReactNode;
}

const toTime = (iso: string) => Math.floor(Date.parse(iso) / 1000) as UTCTimestamp;

interface Readout {
  at: string;
  rows: { label: string; value: string; color: string }[];
}

/**
 * Time series chart (canvas, lightweight-charts). Geometry uses numbers; the hover read-out shows the exact
 * decimal strings of the source, never a float. One y-axis only.
 */
export function TimeChart({ lines = [], candles, height = 280, summary, format, footer }: TimeChartProps) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const colors = useThemeColors();
  const { locale } = useI18n();
  const [readout, setReadout] = useState<Readout | null>(null);
  const describedBy = useId();

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // Axis and price-line labels: same number of decimals as the source, French separators.
    const sample = candles?.points[0]?.c ?? lines[0]?.points[0]?.v ?? "0";
    const decimals = sample.includes(".") ? (sample.split(".")[1]?.length ?? 0) : 0;
    const axisFormat = new Intl.NumberFormat(locale, {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: colors.text3,
        fontFamily: "IBM Plex Sans, system-ui, sans-serif",
        fontSize: 11,
        attributionLogo: true,
      },
      grid: { vertLines: { visible: false }, horzLines: { color: colors.line, style: LineStyle.Solid } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.12, bottom: 0.08 } },
      timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false },
      crosshair: {
        mode: CrosshairMode.Magnet,
        vertLine: {
          color: colors.lineStrong,
          labelBackgroundColor: colors.lineStrong,
          width: 1,
          style: LineStyle.Dashed,
        },
        horzLine: {
          color: colors.lineStrong,
          labelBackgroundColor: colors.lineStrong,
          width: 1,
          style: LineStyle.Dashed,
        },
      },
      localization: { locale, priceFormatter: (price: number) => axisFormat.format(price) },
      handleScale: { axisPressedMouseMove: { time: true, price: false } },
    });
    chartRef.current = chart;

    const lookup = new Map<number, Readout["rows"]>();
    const push = (t: number, row: Readout["rows"][number]) => {
      const rows = lookup.get(t) ?? [];
      rows.push(row);
      lookup.set(t, rows);
    };

    for (const line of lines) {
      const series = chart.addSeries(LineSeries, {
        color: colors[line.color],
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: true,
        title: line.label,
        crosshairMarkerRadius: 4,
        crosshairMarkerBorderColor: colors.surface,
        crosshairMarkerBorderWidth: 2,
      });
      series.setData(line.points.map((p) => ({ time: toTime(p.t), value: Number(p.v) })));
      for (const p of line.points)
        push(toTime(p.t), { label: line.label, value: format(p.v), color: colors[line.color] });
    }

    if (candles) {
      const series = chart.addSeries(CandlestickSeries, {
        upColor: colors.pos,
        downColor: colors.neg,
        borderVisible: false,
        wickUpColor: colors.pos,
        wickDownColor: colors.neg,
        priceLineVisible: false,
      });
      series.setData(
        candles.points.map((p) => ({
          time: toTime(p.t),
          open: Number(p.o),
          high: Number(p.h),
          low: Number(p.l),
          close: Number(p.c),
        })),
      );
      for (const line of candles.priceLines ?? []) {
        const color =
          line.tone === "neg"
            ? colors.neg
            : line.tone === "pos"
              ? colors.pos
              : line.tone === "accent"
                ? colors.accent
                : colors.text;
        series.createPriceLine({
          price: Number(line.price),
          color,
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: line.label,
        });
      }
      for (const p of candles.points)
        push(toTime(p.t), {
          label: candles.label,
          value: `O ${format(p.o)}  H ${format(p.h)}  B ${format(p.l)}  C ${format(p.c)}`,
          color: colors.text,
        });
    }
    chart.timeScale().fitContent();

    const onMove = (param: MouseEventParams<Time>) => {
      if (param.time === undefined) {
        setReadout(null);
        return;
      }
      const t = Number(param.time);
      setReadout({ at: new Date(t * 1000).toISOString(), rows: lookup.get(t) ?? [] });
    };
    chart.subscribeCrosshairMove(onMove);
    return () => {
      chart.unsubscribeCrosshairMove(onMove);
      chart.remove();
      chartRef.current = null;
    };
  }, [lines, candles, colors, locale, format]);

  return (
    <figure className={s.figure}>
      <div className={s.readout} aria-hidden="true">
        {readout ? (
          <>
            <span className={s.readoutTime}>{formatUtc(readout.at, locale)} UTC</span>
            {readout.rows.map((row) => (
              <span key={row.label} className={s.readoutRow}>
                <span className={s.swatch} style={{ background: row.color }} />
                {row.label} <strong className="num">{row.value}</strong>
              </span>
            ))}
          </>
        ) : (
          <span className={s.readoutHint}>
            Survolez ou touchez le graphique pour lire les valeurs exactes.
          </span>
        )}
      </div>
      <div
        ref={ref}
        className={s.canvas}
        style={{ height }}
        role="img"
        aria-label={summary}
        aria-describedby={describedBy}
      />
      <figcaption id={describedBy} className="visually-hidden">
        {summary}
      </figcaption>
      {footer}
    </figure>
  );
}
