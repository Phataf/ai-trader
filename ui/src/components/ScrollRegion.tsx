import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { useI18n } from "@/i18n";
import s from "./Panel.module.css";

/**
 * Horizontally scrollable region for content wider than a phone screen. It is reachable with the keyboard
 * (WCAG 2.1.1) and, only when its content really overflows, announces it with a visible hint tied to the region.
 */
export function ScrollRegion({ label, children }: { label: string; children: ReactNode }) {
  const { m } = useI18n();
  const ref = useRef<HTMLElement>(null);
  const hintId = useId();
  const [overflowing, setOverflowing] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const measure = () => setOverflowing(el.scrollWidth > el.clientWidth + 1);
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    measure();
    return () => observer.disconnect();
  }, []);
  return (
    <>
      {overflowing ? (
        <p id={hintId} className={s.scrollHint}>
          {m.common.scrollHint}
        </p>
      ) : null}
      <section
        ref={ref}
        className={s.scrollRegion}
        aria-label={label}
        aria-describedby={overflowing ? hintId : undefined}
        // biome-ignore lint/a11y/noNoninteractiveTabindex: focusable scroll region, named by its label (WCAG 2.1.1)
        tabIndex={0}
      >
        {children}
      </section>
    </>
  );
}
