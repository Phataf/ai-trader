import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useId, useMemo, useRef, useState } from "react";
import { useI18n } from "@/i18n";
import { compareDecimal, isDecimalString } from "@/lib/decimal";
import { useMediaQuery } from "@/lib/useMediaQuery";
import s from "./DataTable.module.css";

export interface Column<T> {
  id: string;
  header: ReactNode;
  cell: (row: T) => ReactNode;
  /** Sort key: decimal strings sort exactly, ISO instants and text sort lexically, numbers numerically. */
  sortValue?: (row: T) => string | number | null;
  align?: "start" | "end" | "center";
  width?: string;
  /** Below 720 px the table becomes a list of cards: low-priority fields move into an expandable section. */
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

const CARD_PAGE = 30;

/**
 * Narrow-screen form of the table: one card per row, every field labelled, nothing hidden. The first column heads
 * the card, the other high-priority fields follow, and low-priority ones sit in an expandable section. Sorting goes
 * through a native select; long lists are shown by pages.
 */
function CardList<T>({
  rows,
  columns,
  rowKey,
  caption,
  selectedKey,
  onRowAction,
  sort,
  onSort,
  empty,
}: {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string;
  caption: string;
  selectedKey?: string | null;
  onRowAction?: (row: T) => void;
  sort: { id: string; direction: "asc" | "desc" } | null;
  onSort: (sort: { id: string; direction: "asc" | "desc" } | null) => void;
  empty?: ReactNode;
}) {
  const { m } = useI18n();
  const id = useId();
  const [shown, setShown] = useState(CARD_PAGE);
  const [head, ...rest] = columns;
  const primary = rest.filter((c) => c.priority !== "low");
  const secondary = rest.filter((c) => c.priority === "low");
  const sortable = columns.filter((c) => c.sortValue);
  const field = (c: Column<T>, row: T) => (
    <div key={c.id} className={s.cardField}>
      <dt>{c.header}</dt>
      <dd data-align={c.align}>{c.cell(row)}</dd>
    </div>
  );
  return (
    <section className={s.cards} aria-label={caption}>
      {sortable.length > 0 ? (
        <label className={s.cardSort}>
          <span>{m.common.sortBy}</span>
          <select
            value={sort ? `${sort.id}:${sort.direction}` : ""}
            onChange={(e) => {
              const [col, direction] = e.target.value.split(":");
              onSort(col ? { id: col, direction: direction === "asc" ? "asc" : "desc" } : null);
            }}
          >
            <option value="">{m.common.defaultOrder}</option>
            {sortable.flatMap((c) => [
              <option key={`${c.id}:desc`} value={`${c.id}:desc`}>
                {typeof c.header === "string" ? c.header : c.id} · {m.common.sortDesc}
              </option>,
              <option key={`${c.id}:asc`} value={`${c.id}:asc`}>
                {typeof c.header === "string" ? c.header : c.id} · {m.common.sortAsc}
              </option>,
            ])}
          </select>
        </label>
      ) : null}
      {rows.length === 0 ? (
        <div className={s.cardEmpty}>{empty}</div>
      ) : (
        <ul className={s.cardList}>
          {rows.slice(0, shown).map((row) => {
            const key = rowKey(row);
            const headId = `${id}-${key}`;
            return (
              <li key={key} className={s.card} data-selected={selectedKey === key || undefined}>
                {head ? (
                  <div className={s.cardHead} id={headId}>
                    {head.cell(row)}
                  </div>
                ) : null}
                <dl className={s.cardFields}>{primary.map((c) => field(c, row))}</dl>
                {secondary.length > 0 ? (
                  <details className={s.cardMore}>
                    <summary>{m.common.moreFields(secondary.length)}</summary>
                    <dl className={s.cardFields}>{secondary.map((c) => field(c, row))}</dl>
                  </details>
                ) : null}
                {onRowAction ? (
                  <button
                    type="button"
                    className={s.cardAction}
                    aria-describedby={headId}
                    aria-current={selectedKey === key || undefined}
                    onClick={() => onRowAction(row)}
                  >
                    {m.common.details}
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
      {rows.length > shown ? (
        <button type="button" className={s.cardAction} onClick={() => setShown((n) => n + CARD_PAGE)}>
          {m.common.showMore(Math.min(CARD_PAGE, rows.length - shown), rows.length - shown)}
        </button>
      ) : null}
    </section>
  );
}

/**
 * Sortable data table. Headers expose `aria-sort`; rows with an action are reachable with the keyboard
 * (Enter or Space) and announce their selection. Below 720 px it renders as a list of cards (`CardList`).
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

  const compact = useMediaQuery("(max-width: 720px)");
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtual = !compact && sorted.length > virtualizeAbove;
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

  if (compact) {
    return (
      <CardList
        rows={sorted}
        columns={columns}
        rowKey={rowKey}
        caption={caption}
        selectedKey={selectedKey}
        onRowAction={onRowAction}
        sort={sort}
        onSort={setSort}
        empty={empty}
      />
    );
  }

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
