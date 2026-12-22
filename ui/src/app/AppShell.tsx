import { Link, Outlet, useRouterState } from "@tanstack/react-router";
import {
  Clock,
  Ellipsis,
  FlaskConical,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  TriangleAlert,
} from "lucide-react";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useApiEnvironment } from "@/api/hooks";
import type { ApiKind } from "@/data/apiTarget";
import { useDataSource } from "@/data/hooks";
import type { Environment } from "@/domain/types";
import { useI18n } from "@/i18n";
import { useClockQualified } from "@/lib/clock";
import { formatUtc } from "@/lib/time";
import s from "./AppShell.module.css";
import { GROUP_ORDER, NAV, type NavItem, type NavKey } from "./nav";
import { usePreferences } from "./preferences";

function apiKind(): ApiKind {
  return import.meta.env.VITE_API_TARGET === "simulation" ? "simulation" : "owner";
}

/** Loaded on first use (and prefetched when the browser is idle) to keep the initial bundle small. */
const loadPalette = () => import("./CommandPalette");
const CommandPalette = lazy(() => loadPalette().then((module) => ({ default: module.CommandPalette })));

function isActive(item: NavItem, pathname: string): boolean {
  return item.path === "/" ? pathname === "/" : pathname.startsWith(item.path);
}

function NavLink({
  item,
  collapsed,
  onNavigate,
}: {
  item: NavItem;
  collapsed: boolean;
  onNavigate?: () => void;
}) {
  const { m } = useI18n();
  const pathname = useRouterState({ select: (st) => st.location.pathname });
  const Icon = item.icon;
  const label = m.nav[item.key];
  const active = isActive(item, pathname);
  return (
    <Link
      to={item.path}
      className={s.navLink}
      aria-current={active ? "page" : undefined}
      data-active={active || undefined}
      title={collapsed ? label : undefined}
      onClick={onNavigate}
    >
      <Icon size={17} strokeWidth={1.75} aria-hidden="true" />
      <span className={collapsed ? "visually-hidden" : s.navLabel}>{label}</span>
    </Link>
  );
}

function NavGroups({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { m } = useI18n();
  return (
    <>
      {GROUP_ORDER.map((group) => {
        const items = NAV.filter((n) => n.group === group);
        return (
          // biome-ignore lint/a11y/useSemanticElements: labelled group of navigation links; fieldset is for form controls
          <div key={group} className={s.navGroup} role="group" aria-label={m.nav.groups[group]}>
            {collapsed ? (
              <span className={s.navRule} aria-hidden="true" />
            ) : (
              <span className={s.navGroupLabel}>{m.nav.groups[group]}</span>
            )}
            {items.map((item) => (
              <NavLink key={item.key} item={item} collapsed={collapsed} onNavigate={onNavigate} />
            ))}
          </div>
        );
      })}
    </>
  );
}

/**
 * Environment shown by the band and the chip. Mock mode: the fixtures' declared environment. Operational mode: the
 * type of the database as read by the API (an operational base expects XM demo data), « inconnu » until then or on
 * failure — never guessed from fixtures.
 */
function useEnvironment(): Environment {
  const { info } = useDataSource();
  const query = useApiEnvironment(!info.mock);
  if (info.mock) return info.environment;
  if (query.isError || !query.data) return "UNKNOWN";
  const env = query.data.environment;
  if (env.availability !== "AVAILABLE") return "UNKNOWN";
  if (env.expected_data_origin === "XM_DEMO") return "DEMO";
  if (env.expected_data_origin === "SIMULATED") return "SIMULATION";
  return "UNKNOWN";
}

function EnvironmentChip({ environment }: { environment: Environment }) {
  const { m } = useI18n();
  return (
    <span className={s.envChip} data-env={environment}>
      <span className={s.envDot} aria-hidden="true" />
      <span className="visually-hidden">{m.env.label} : </span>
      {m.env[environment]}
      {environment === "REAL" ? <strong> — {m.env.realWarning}</strong> : null}
    </span>
  );
}

/**
 * Which local API the screens read, shown at all times in operational mode, and called out when the type of the base it
 * reads is not the expected one. Nothing is claimed while the base type is unknown.
 */
function ApiChip() {
  const { m } = useI18n();
  const { info } = useDataSource();
  if (info.mock) return null;
  return (
    <span className={s.apiChip} data-api={apiKind()}>
      <span className="visually-hidden">{m.api.label} : </span>
      {m.api[apiKind()]}
    </span>
  );
}

function ApiBanner({ environment }: { environment: Environment }) {
  const { m } = useI18n();
  const { info } = useDataSource();
  if (info.mock || environment === "UNKNOWN") return null;
  const simulation = apiKind() === "simulation";
  if (simulation === (environment === "SIMULATION")) return null;
  return (
    <section className={s.clockBanner} aria-label={m.api.warning}>
      <TriangleAlert size={15} strokeWidth={2} aria-hidden="true" />
      <strong>{simulation ? m.api.simulationElsewhere : m.api.ownerOnSimulation}</strong>
    </section>
  );
}

function MockBanner() {
  const { m, locale } = useI18n();
  const { info } = useDataSource();
  if (!info.mock) return null;
  return (
    <section className={s.mockBanner} aria-label={m.mock.banner}>
      <FlaskConical size={15} strokeWidth={2} aria-hidden="true" />
      <strong>{m.mock.banner}</strong>
      <span className={s.mockDetail}>{m.mock.detail}</span>
      {info.frozenAt ? (
        <span className={s.mockClock}>
          {m.mock.frozenClock} : <time dateTime={info.frozenAt}>{formatUtc(info.frozenAt, locale)} UTC</time>
        </span>
      ) : null}
    </section>
  );
}

/**
 * Bandeau permanent tant que D3 n'a pas qualifié les horloges : sur tout affichage en lecture seule, aucune donnée
 * n'est présentée comme fraîche, et aucune action financière n'est possible (décision du propriétaire, 2026-12-17).
 */
function ClockBanner() {
  const { m } = useI18n();
  if (useClockQualified()) return null;
  return (
    <section className={s.clockBanner} aria-label={m.clock.banner}>
      <Clock size={15} strokeWidth={2} aria-hidden="true" />
      <strong>{m.clock.banner}</strong>
      <span className={s.mockDetail}>{m.clock.detail}</span>
      <span className={s.mockDetail}>{m.clock.readOnly}</span>
    </section>
  );
}

export function AppShell() {
  const { m } = useI18n();
  const environment = useEnvironment();
  const prefs = usePreferences();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteLoaded, setPaletteLoaded] = useState(false);
  useEffect(() => {
    if (paletteOpen) setPaletteLoaded(true);
  }, [paletteOpen]);
  useEffect(() => {
    const idle = window.requestIdleCallback ?? ((fn: () => void) => window.setTimeout(fn, 1500));
    idle(() => void loadPalette());
  }, []);
  const [moreOpen, setMoreOpen] = useState(false);
  const pathname = useRouterState({ select: (st) => st.location.pathname });
  const collapsed = prefs.sidebarCollapsed;

  useEffect(() => {
    document.documentElement.dataset.env = environment;
  }, [environment]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Move focus to the page heading after a route change, for keyboard and screen reader users. Not on the first
  // load: there the skip link stays the first tab stop.
  const firstPath = useRef(true);
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs on path change only
  useEffect(() => {
    if (firstPath.current) {
      firstPath.current = false;
      return;
    }
    const heading = document.querySelector<HTMLElement>("main h1");
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
    }
  }, [pathname]);

  return (
    <div className={s.app} data-collapsed={collapsed || undefined}>
      <a href="#content" className={s.skip}>
        {m.app.skipToContent}
      </a>
      <div className={s.envBand} data-env={environment} aria-hidden="true" />

      <aside className={s.sidebar}>
        <div className={s.brand}>
          <svg width="22" height="22" viewBox="0 0 64 64" aria-hidden="true">
            <path
              d="M12 44h8l6-12 8 10 7-18 5 8h6"
              fill="none"
              stroke="var(--accent)"
              strokeWidth="5"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
          {collapsed ? null : (
            <span className={s.brandText}>
              {m.app.name}
              <span className={s.brandSub}>{m.app.tagline}</span>
            </span>
          )}
        </div>
        <nav aria-label={m.nav.mainNav} className={s.nav}>
          <NavGroups collapsed={collapsed} />
        </nav>
        <Button
          className={s.collapse}
          onPress={() => prefs.set("sidebarCollapsed", !collapsed)}
          aria-label={collapsed ? m.nav.expand : m.nav.collapse}
        >
          {collapsed ? (
            <PanelLeftOpen size={16} aria-hidden="true" />
          ) : (
            <PanelLeftClose size={16} aria-hidden="true" />
          )}
          {collapsed ? null : <span>{m.nav.collapse}</span>}
        </Button>
      </aside>

      <div className={s.main}>
        <header className={s.header}>
          <Button className={s.search} onPress={() => setPaletteOpen(true)} aria-keyshortcuts="Control+K">
            <Search size={15} aria-hidden="true" />
            <span className={s.searchText}>{m.palette.placeholder}</span>
            <kbd className={s.kbd}>{m.palette.shortcut}</kbd>
          </Button>
          <div className={s.headerRight}>
            <ApiChip />
            <EnvironmentChip environment={environment} />
          </div>
        </header>
        <MockBanner />
        <ApiBanner environment={environment} />
        <ClockBanner />
        <main id="content" className={s.content}>
          <Outlet />
        </main>
      </div>

      <nav className={s.tabbar} aria-label={m.nav.mobileNav}>
        {NAV.filter((n) => n.mobile).map((item) => {
          const Icon = item.icon;
          const active = isActive(item, pathname);
          return (
            <Link
              key={item.key}
              to={item.path}
              className={s.tab}
              aria-current={active ? "page" : undefined}
              data-active={active || undefined}
            >
              <Icon size={20} strokeWidth={1.75} aria-hidden="true" />
              <span>{(m.navShort as Partial<Record<NavKey, string>>)[item.key] ?? m.nav[item.key]}</span>
            </Link>
          );
        })}
        <Button className={s.tab} onPress={() => setMoreOpen(true)}>
          <Ellipsis size={20} strokeWidth={1.75} aria-hidden="true" />
          <span>{m.nav.more}</span>
        </Button>
      </nav>

      <ModalOverlay isOpen={moreOpen} onOpenChange={setMoreOpen} isDismissable className={s.sheetOverlay}>
        <Modal className={s.sheet}>
          <Dialog className={s.sheetDialog} aria-label={m.nav.mainNav}>
            <span className={s.sheetHandle} aria-hidden="true" />
            <Heading slot="title" className="visually-hidden">
              {m.nav.mainNav}
            </Heading>
            <NavGroups collapsed={false} onNavigate={() => setMoreOpen(false)} />
          </Dialog>
        </Modal>
      </ModalOverlay>

      {paletteLoaded ? (
        <Suspense fallback={null}>
          <CommandPalette isOpen={paletteOpen} onOpenChange={setPaletteOpen} />
        </Suspense>
      ) : null}
    </div>
  );
}
