import { useMemo } from "react";
import { usePreferences } from "@/app/preferences";

export interface ChartColors {
  text: string;
  text3: string;
  line: string;
  lineStrong: string;
  surface: string;
  pos: string;
  neg: string;
  seriesA: string;
  seriesB: string;
  seriesC: string;
  neutral: string;
  accent: string;
  warning: string;
  critical: string;
}

function read(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888888";
}

/** Canvas charts cannot read CSS variables: resolve them, again on every theme or palette change. */
export function useThemeColors(): ChartColors {
  const { resolvedTheme, pnl } = usePreferences();
  // biome-ignore lint/correctness/useExhaustiveDependencies: values come from the document, keyed on theme and palette
  return useMemo(
    () => ({
      text: read("--text-2"),
      text3: read("--text-3"),
      line: read("--line"),
      lineStrong: read("--line-strong"),
      surface: read("--surface"),
      pos: read("--pos"),
      neg: read("--neg"),
      seriesA: read("--series-a"),
      seriesB: read("--series-b"),
      seriesC: read("--series-c"),
      neutral: read("--series-neutral"),
      accent: read("--accent"),
      warning: read("--warning"),
      critical: read("--critical"),
    }),
    [resolvedTheme, pnl],
  );
}
