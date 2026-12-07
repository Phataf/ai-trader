import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useMemo, useRef, useState } from "react";
import { compareDecimal, isDecimalString } from "@/lib/decimal";
import s from "./DataTable.module.css";

export interface Column<T> {
  id: string;
  header: ReactNode;
  cell: (row: T) => ReactNode;
  /** Sort key: decimal strings sort exactly, ISO instants and text sort lexically, numbers numerically. */
  sortValue?: (row: T) => string | number | null;
  align?: "start" | "end" | "center";
  width?: string;
  /** Hidden below 720 px wide; the most important columns stay. */
  priority?: "high" | "low";
}

interface DataTableProps<T> {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string;
  caption: string;
  selectedKey?: string | null;
  onRowAction?: (row: T) => void;
  initialSort?: { id: string; direction: "asc" | "desc" };
  /** Virtualise from this many rows (journal d'audit). */
  virtualizeAbove?: number;
  maxHeight?: number;
  empty?: ReactNode;
}

function compare(a: string | number | null, b: string | number | null): number {
  if (a === null && b === null) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  const sa = String(a);
  const sb = String(b);
  if (isDecimalString(sa) && isDecimalString(sb)) return compareDecimal(sa, sb);
  return sa.localeCompare(sb, "fr");
}

/**
 * Sortable data table. Headers expose `aria-sort`; rows with an action are reachable with the keyboard
 * (Enter or Space) and announce their selection.
 */
export function DataTable<T>({
  rows,
  columns,
  rowKey,
  caption,
  selectedKey,
  onRowAction,
  initialSort,
  virtualizeAbove = 400,
  maxHeight = 560,
  empty,
}: DataTableProps<T>) {
  const [sort, setSort] = useState(initialSort ?? null);
  const sorted = useMemo(() => {
    if (!sort) return rows;
    const column = columns.find((c) => c.id === sort.id);
    if (!column?.sortValue) return rows;
    const get = column.sortValue;
    const out = [...rows].sort((a, b) => compare(get(a), get(b)));
    return sort.direction === "desc" ? out.reverse() : out;
  }, [rows, columns, sort]);

  const scrollRef = useRef<HTMLDivElement>(null);
  const virtual = sorted.length > virtualizeAbove;
  const virtualizer = useVirtualizer({
    count: virtual ? sorted.length : 0,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 34,
    overscan: 12,
  });

  const toggleSort = (id: string) =>
    setSort((current) =>
      current?.id === id
        ? { id, direction: current.direction === "asc" ? "desc" : "asc" }
        : { id, direction: "desc" },
    );

  const onKey = (event: KeyboardEvent<HTMLTableRowElement>, row: T) => {
    if (!onRowAction) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onRowAction(row);
    }
  };

  const renderRow = (row: T, style?: React.CSSProperties) => {
    const key = rowKey(row);
    const selected = selectedKey === key;
    return (
      <tr
        key={key}
        style={style}
        className={onRowAction ? s.actionRow : undefined}
        data-selected={selected || undefined}
        aria-selected={onRowAction ? selected : undefined}
        tabIndex={onRowAction ? 0 : undefined}
        onClick={onRowAction ? () => onRowAction(row) : undefined}
        onKeyDown={onRowAction ? (e) => onKey(e, row) : undefined}
      >
        {columns.map((c) => (
          <td key={c.id} data-align={c.align} data-priority={c.priority}>
            {c.cell(row)}
          </td>
        ))}
      </tr>
    );
  };

  const items = virtual ? virtualizer.getVirtualItems() : [];
  const padTop = items[0]?.start ?? 0;
  const padBottom = virtual ? virtualizer.getTotalSize() - (items[items.length - 1]?.end ?? 0) : 0;

  return (
    <div className={s.scroll} ref={scrollRef} style={{ maxHeight }} tabIndex={-1}>
      <table className={s.table}>
        <caption className="visually-hidden">{caption}</caption>
        <colgroup>
          {columns.map((c) => (
            <col key={c.id} style={c.width ? { width: c.width } : undefined} data-priority={c.priority} />
          ))}
        </colgroup>
        <thead>
          <tr>
            {columns.map((c) => {
              const active = sort?.id === c.id;
              const ariaSort = active
                ? sort.direction === "asc"
                  ? "ascending"
                  : "descending"
                : c.sortValue
                  ? "none"
                  : undefined;
              return (
                <th
                  key={c.id}
                  scope="col"
                  data-align={c.align}
                  data-priority={c.priority}
                  aria-sort={ariaSort}
                >
                  {c.sortValue ? (
                    <button type="button" className={s.sortButton} onClick={() => toggleSort(c.id)}>
                      {c.header}
                      {active ? (
                        sort.direction === "asc" ? (
                          <ArrowUp size={12} aria-hidden="true" />
                        ) : (
                          <ArrowDown size={12} aria-hidden="true" />
                        )
                      ) : (
                        <ChevronsUpDown size={12} aria-hidden="true" className={s.sortIdle} />
                      )}
                    </button>
                  ) : (
                    c.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.length === 0 ? (
            <tr>
              <td colSpan={columns.length} className={s.emptyCell}>
                {empty}
              </td>
            </tr>
          ) : virtual ? (
            <>
              {padTop > 0 ? (
                // biome-ignore lint/a11y/noAriaHiddenOnFocusable: spacer row of the virtualised body, never focusable
                <tr aria-hidden="true">
                  <td colSpan={columns.length} style={{ height: padTop, padding: 0, border: 0 }} />
                </tr>
              ) : null}
              {items.map((item) => {
                const row = sorted[item.index];
                return row === undefined ? null : renderRow(row);
              })}
              {padBottom > 0 ? (
                // biome-ignore lint/a11y/noAriaHiddenOnFocusable: spacer row of the virtualised body, never focusable
                <tr aria-hidden="true">
                  <td colSpan={columns.length} style={{ height: padBottom, padding: 0, border: 0 }} />
                </tr>
              ) : null}
            </>
          ) : (
            sorted.map((row) => renderRow(row))
          )}
        </tbody>
      </table>
    </div>
  );
}
