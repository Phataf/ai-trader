import { scaleBand, scaleLinear } from "d3-scale";
import { line as d3line } from "d3-shape";
import { useId, useState } from "react";
import { toNumberForGeometry } from "@/lib/decimal";
import s from "./charts.module.css";

/** Recent history next to a headline figure (never on its own). Geometry only: the figure is printed beside it. */
export function Sparkline({
  points,
  color,
  width = 120,
  height = 32,
  label,
}: {
  points: string[];
  color: string;
  width?: number;
  height?: number;
  label: string;
}) {
  const values = points.map(toNumberForGeometry);
  const x = scaleLinear()
    .domain([0, Math.max(1, values.length - 1)])
    .range([1, width - 3]);
  const y = scaleLinear()
    .domain([Math.min(...values), Math.max(...values)])
    .nice()
    .range([height - 3, 3]);
  const path = d3line<number>()
    .x((_, i) => x(i))
    .y((v) => y(v))(values);
  const last = values[values.length - 1] ?? 0;
  return (
    <svg
      className={s.spark}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={label}
    >
      <path
        d={path ?? ""}
        fill="none"
        stroke={color}
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      <circle cx={x(values.length - 1)} cy={y(last)} r={2.5} fill={color} />
    </svg>
  );
}

interface BarDatum {
  key: string;
  label: string;
  value: string;
  display: string;
}

/**
 * Vertical bars around a zero baseline (daily results) or from zero (histogram counts). Every bar has a hover
 * and focus read-out with the exact value; a table alternative is rendered for screen readers.
 */
export function BarChart({
  data,
  height = 180,
  diverging = false,
  title,
  colorPos = "var(--pos)",
  colorNeg = "var(--neg)",
  colorNeutral = "var(--series-neutral)",
}: {
  data: BarDatum[];
  height?: number;
  diverging?: boolean;
  title: string;
  colorPos?: string;
  colorNeg?: string;
  colorNeutral?: string;
}) {
  const [active, setActive] = useState<string | null>(null);
  const tableId = useId();
  const width = 640;
  const margin = { top: 8, right: 8, bottom: 22, left: 8 };
  const values = data.map((d) => toNumberForGeometry(d.value));
  const extent = Math.max(...values.map(Math.abs), 1e-9);
  const y = scaleLinear()
    .domain(diverging ? [-extent, extent] : [0, extent])
    .nice()
    .range([height - margin.bottom, margin.top]);
  const x = scaleBand<string>()
    .domain(data.map((d) => d.key))
    .range([margin.left, width - margin.right])
    .paddingInner(0.22)
    .paddingOuter(0.05);
  const zero = y(0);
  const activeDatum = data.find((d) => d.key === active);
  const labelEvery = Math.ceil(data.length / 8);

  return (
    <figure className={s.figure}>
      <div className={s.readout} aria-hidden="true">
        {activeDatum ? (
          <span className={s.readoutRow}>
            {activeDatum.label} <strong className="num">{activeDatum.display}</strong>
          </span>
        ) : (
          <span className={s.readoutHint}>
            Survolez ou parcourez les barres au clavier pour lire les valeurs.
          </span>
        )}
      </div>
      {/* biome-ignore lint/a11y/useSemanticElements: an SVG drawing cannot be a fieldset; it groups the focusable bars */}
      <svg
        className={s.bars}
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        role="group"
        aria-label={title}
        aria-describedby={tableId}
      >
        <line x1={margin.left} x2={width - margin.right} y1={zero} y2={zero} className={s.baseline} />
        {data.map((d, i) => {
          const v = values[i] ?? 0;
          const top = Math.min(y(v), zero);
          const h = Math.max(1, Math.abs(y(v) - zero));
          const fill = !diverging ? colorNeutral : v >= 0 ? colorPos : colorNeg;
          const bx = x(d.key) ?? 0;
          return (
            // biome-ignore lint/a11y/noInteractiveElementToNoninteractiveRole: an SVG bar is an image of one value, focusable so that keyboard users can read it
            <g
              key={d.key}
              tabIndex={0}
              role="img"
              aria-label={`${d.label} : ${d.display}`}
              onMouseEnter={() => setActive(d.key)}
              onMouseLeave={() => setActive(null)}
              onFocus={() => setActive(d.key)}
              onBlur={() => setActive(null)}
              className={s.barGroup}
              data-active={active === d.key || undefined}
            >
              <rect
                x={bx - 2}
                y={margin.top}
                width={x.bandwidth() + 4}
                height={height - margin.top - margin.bottom}
                className={s.hit}
              />
              <rect x={bx} y={top} width={x.bandwidth()} height={h} rx={2} fill={fill} />
              {i % labelEvery === 0 ? (
                <text x={bx + x.bandwidth() / 2} y={height - 6} className={s.tick} textAnchor="middle">
                  {d.label}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
      <table id={tableId} className="visually-hidden">
        <caption>{title}</caption>
        <tbody>
          {data.map((d) => (
            <tr key={d.key}>
              <th scope="row">{d.label}</th>
              <td>{d.display}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
