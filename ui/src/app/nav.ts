import {
  Activity,
  ChartCandlestick,
  Component,
  Cpu,
  FileSignature,
  FlaskConical,
  GitCompareArrows,
  LayoutDashboard,
  LockKeyhole,
  type LucideIcon,
  MessagesSquare,
  Newspaper,
  Receipt,
  ScrollText,
  Server,
  ShieldAlert,
  Siren,
  SlidersHorizontal,
  TestTubes,
  Workflow,
} from "lucide-react";
import type { Messages } from "@/i18n/fr";

export type NavKey = Exclude<keyof Messages["nav"], "groups" | "more" | "collapse" | "expand" | "mainNav">;
export type GroupKey = keyof Messages["nav"]["groups"];

export interface NavItem {
  key: NavKey;
  path: string;
  icon: LucideIcon;
  group: GroupKey;
  /** Shown in the phone tab bar. */
  mobile?: boolean;
  /** Words matched by the command palette. */
  keywords: string;
}

export const NAV: NavItem[] = [
  {
    key: "overview",
    path: "/",
    icon: LayoutDashboard,
    group: "supervision",
    mobile: true,
    keywords: "accueil tableau de bord état services alertes",
  },
  {
    key: "traders",
    path: "/traders",
    icon: GitCompareArrows,
    group: "trading",
    mobile: true,
    keywords: "comparaison a b c campagne équité",
  },
  {
    key: "trading",
    path: "/trading",
    icon: ChartCandlestick,
    group: "trading",
    keywords: "positions ordres transactions performances registre graphique",
  },
  {
    key: "simulation",
    path: "/simulation",
    icon: Activity,
    group: "trading",
    keywords: "simulation chaîne intention risk compliance commande signée exécution fakebroker provenance",
  },
  {
    key: "decisions",
    path: "/decisions",
    icon: Workflow,
    group: "decisions",
    mobile: true,
    keywords: "justification chaîne de contrôle refus preuves",
  },
  {
    key: "conversation",
    path: "/conversation",
    icon: MessagesSquare,
    group: "decisions",
    mobile: true,
    keywords: "agent chat question trader ia",
  },
  {
    key: "intelligence",
    path: "/intelligence",
    icon: Newspaper,
    group: "intelligence",
    keywords: "actualités calendrier sources régimes",
  },
  {
    key: "models",
    path: "/models",
    icon: Cpu,
    group: "intelligence",
    keywords: "modèles fournisseurs ia budget",
  },
  {
    key: "lab",
    path: "/lab",
    icon: FlaskConical,
    group: "research",
    keywords: "laboratoire expériences stratégies connaissances",
  },
  {
    key: "labResults",
    path: "/lab/results",
    icon: TestTubes,
    group: "research",
    keywords: "résultats exploratoires profondeur trades non admissible",
  },
  {
    key: "risk",
    path: "/risk",
    icon: ShieldAlert,
    group: "governance",
    keywords: "risques incidents limites budget de perte",
  },
  {
    key: "mandates",
    path: "/mandates",
    icon: FileSignature,
    group: "governance",
    keywords: "mandats autorisations brouillons signature",
  },
  {
    key: "accountUnits",
    path: "/accounts",
    icon: LockKeyhole,
    group: "governance",
    keywords: "comptes démo réel verrou motifs qualification a b c r labo",
  },
  {
    key: "costs",
    path: "/costs",
    icon: Receipt,
    group: "governance",
    keywords: "coûts abonnements comptabilité",
  },
  {
    key: "audit",
    path: "/audit",
    icon: ScrollText,
    group: "governance",
    keywords: "journal audit empreintes",
  },
  {
    key: "incidents",
    path: "/incidents",
    icon: Siren,
    group: "governance",
    keywords: "incidents arrêt d'urgence boucle refus blocages durables audit",
  },
  {
    key: "system",
    path: "/system",
    icon: Server,
    group: "system",
    keywords: "services intégrité points de contrôle",
  },
  {
    key: "settings",
    path: "/settings",
    icon: SlidersHorizontal,
    group: "system",
    keywords: "préférences thème densité couleurs",
  },
  {
    key: "designSystem",
    path: "/design-system",
    icon: Component,
    group: "system",
    keywords: "composants tokens",
  },
];

export const GROUP_ORDER: GroupKey[] = [
  "supervision",
  "trading",
  "decisions",
  "intelligence",
  "research",
  "governance",
  "system",
];
