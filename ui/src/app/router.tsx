import {
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  type RouterHistory,
} from "@tanstack/react-router";
import { EmptyState } from "@/components/Panel";
import { AppShell } from "./AppShell";

/** URL search parameters hold the state of filters: shareable, and the back button restores them. */
const str = (value: unknown): string | undefined =>
  typeof value === "string" && value.length > 0 ? value : undefined;

export type Period = "7d" | "30d" | "all";
const period = (value: unknown): Period | undefined =>
  value === "7d" || value === "30d" || value === "all" ? value : undefined;

const rootRoute = createRootRoute({
  component: AppShell,
  notFoundComponent: () => (
    <EmptyState title="Écran introuvable">
      Cette adresse ne correspond à aucun écran. Utilisez la navigation ou Ctrl K.
    </EmptyState>
  ),
});

const parent = () => rootRoute;

const overviewRoute = createRoute({
  getParentRoute: parent,
  path: "/",
  component: lazyRouteComponent(() => import("@/screens/OverviewScreen"), "OverviewScreen"),
});

const tradersRoute = createRoute({
  getParentRoute: parent,
  path: "/traders",
  validateSearch: (s: Record<string, unknown>): { mode?: "free"; period?: Period } => ({
    mode: s.mode === "free" ? "free" : undefined,
    period: period(s.period),
  }),
  component: lazyRouteComponent(() => import("@/screens/TradersScreen"), "TradersScreen"),
});

const tradingRoute = createRoute({
  getParentRoute: parent,
  path: "/trading",
  validateSearch: (
    s: Record<string, unknown>,
  ): { tab?: "orders" | "performance"; trader?: string; ticket?: string } => ({
    tab: s.tab === "orders" || s.tab === "performance" ? s.tab : undefined,
    trader: str(s.trader),
    ticket: str(s.ticket),
  }),
  component: lazyRouteComponent(() => import("@/screens/TradingScreen"), "TradingScreen"),
});

const decisionsRoute = createRoute({
  getParentRoute: parent,
  path: "/decisions",
  validateSearch: (s: Record<string, unknown>): { id?: string; trader?: string; outcome?: string } => ({
    id: str(s.id),
    trader: str(s.trader),
    outcome: str(s.outcome),
  }),
  component: lazyRouteComponent(() => import("@/screens/DecisionsScreen"), "DecisionsScreen"),
});

const conversationRoute = createRoute({
  getParentRoute: parent,
  path: "/conversation",
  validateSearch: (s: Record<string, unknown>): { thread?: string } => ({ thread: str(s.thread) }),
  component: lazyRouteComponent(() => import("@/screens/ConversationScreen"), "ConversationScreen"),
});

const intelligenceRoute = createRoute({
  getParentRoute: parent,
  path: "/intelligence",
  validateSearch: (s: Record<string, unknown>): { symbol?: string } => ({ symbol: str(s.symbol) }),
  component: lazyRouteComponent(() => import("@/screens/IntelligenceScreen"), "IntelligenceScreen"),
});

const labRoute = createRoute({
  getParentRoute: parent,
  path: "/lab",
  validateSearch: (s: Record<string, unknown>): { tab?: string; exp?: string } => ({
    tab: str(s.tab),
    exp: str(s.exp),
  }),
  component: lazyRouteComponent(() => import("@/screens/LabScreen"), "LabScreen"),
});

const modelsRoute = createRoute({
  getParentRoute: parent,
  path: "/models",
  component: lazyRouteComponent(() => import("@/screens/GovernanceScreens"), "ModelsScreen"),
});

const accountUnitsRoute = createRoute({
  getParentRoute: parent,
  path: "/accounts",
  component: lazyRouteComponent(() => import("@/screens/AccountUnits"), "AccountUnitsScreen"),
});

const costsRoute = createRoute({
  getParentRoute: parent,
  path: "/costs",
  component: lazyRouteComponent(() => import("@/screens/GovernanceScreens"), "CostsScreen"),
});

const riskRoute = createRoute({
  getParentRoute: parent,
  path: "/risk",
  component: lazyRouteComponent(() => import("@/screens/GovernanceScreens"), "RiskScreen"),
});

const mandatesRoute = createRoute({
  getParentRoute: parent,
  path: "/mandates",
  component: lazyRouteComponent(() => import("@/screens/GovernanceScreens"), "MandatesScreen"),
});

const auditRoute = createRoute({
  getParentRoute: parent,
  path: "/audit",
  component: lazyRouteComponent(() => import("@/screens/GovernanceScreens"), "AuditScreen"),
});

const simulationRoute = createRoute({
  getParentRoute: parent,
  path: "/simulation",
  component: lazyRouteComponent(() => import("@/screens/MvpScreens"), "SimulationScreen"),
});

const labResultsRoute = createRoute({
  getParentRoute: parent,
  path: "/lab/results",
  component: lazyRouteComponent(() => import("@/screens/MvpScreens"), "ExploratoryResultsScreen"),
});

const incidentsRoute = createRoute({
  getParentRoute: parent,
  path: "/incidents",
  component: lazyRouteComponent(() => import("@/screens/MvpScreens"), "IncidentsScreen"),
});

const systemRoute = createRoute({
  getParentRoute: parent,
  path: "/system",
  component: lazyRouteComponent(() => import("@/screens/GovernanceScreens"), "SystemScreen"),
});

const settingsRoute = createRoute({
  getParentRoute: parent,
  path: "/settings",
  component: lazyRouteComponent(() => import("@/screens/SettingsScreen"), "SettingsScreen"),
});

const designSystemRoute = createRoute({
  getParentRoute: parent,
  path: "/design-system",
  component: lazyRouteComponent(() => import("@/screens/DesignSystemScreen"), "DesignSystemScreen"),
});

const routeTree = rootRoute.addChildren([
  overviewRoute,
  tradersRoute,
  tradingRoute,
  decisionsRoute,
  conversationRoute,
  intelligenceRoute,
  labRoute,
  modelsRoute,
  costsRoute,
  riskRoute,
  mandatesRoute,
  accountUnitsRoute,
  auditRoute,
  simulationRoute,
  labResultsRoute,
  incidentsRoute,
  systemRoute,
  settingsRoute,
  designSystemRoute,
]);

/** The history is injectable so that tests can mount the application on a memory history. */
export function makeRouter(history?: RouterHistory) {
  return createRouter({ routeTree, history, defaultPreload: "intent", scrollRestoration: true });
}

export const router = makeRouter();

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
