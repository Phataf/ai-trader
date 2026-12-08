import { fireEvent, render, screen, within } from "@testing-library/react";
import { vi } from "vitest";
import { Providers } from "@/test/render";
import { ControlChain } from "./ControlChain";
import { type Column, DataTable } from "./DataTable";
import { Amount } from "./Figures";
import { PendingAction } from "./Panel";

describe("ControlChain", () => {
  it("states every station in its accessible name, including where the chain stopped", () => {
    render(
      <Providers>
        <ControlChain
          chain={{
            intent: "passed",
            risk: "refused",
            compliance: "skipped",
            command: "skipped",
            execution: "skipped",
          }}
        />
      </Providers>,
    );
    const chain = screen.getByRole("list");
    expect(chain.getAttribute("aria-label")).toBe(
      "Chaîne de contrôle. Intention : validé, Risk Engine : refusé, Compliance : non atteint, Commande signée : non atteint, Exécution : non atteint",
    );
  });
});

describe("Amount", () => {
  it("prints signed results from the exact string", () => {
    render(
      <Providers>
        <Amount value="-0.10" signed unit="USD" />
      </Providers>,
    );
    expect(screen.getByText("−0,10")).toBeTruthy();
  });
});

describe("PendingAction", () => {
  it("is disabled and says when it will be available, never simulating success", () => {
    render(
      <Providers>
        <PendingAction label="Signer" milestone="4.7" />
      </Providers>,
    );
    const button = screen.getByRole("button", { name: "Signer" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Disponible au jalon 4.7")).toBeTruthy();
  });
});

interface Row {
  id: string;
  pnl: string;
}
const rows: Row[] = [
  { id: "a", pnl: "10.5" },
  { id: "b", pnl: "-2.25" },
  { id: "c", pnl: "9.75" },
  { id: "d", pnl: "100.01" },
];
const columns: Column<Row>[] = [
  { id: "id", header: "Id", cell: (r) => r.id, sortValue: (r) => r.id },
  { id: "pnl", header: "Résultat", cell: (r) => r.pnl, sortValue: (r) => r.pnl, align: "end" },
];

describe("DataTable", () => {
  const bodyOrder = () =>
    within(screen.getAllByRole("rowgroup")[1] as HTMLElement)
      .getAllByRole("row")
      .map((r) => r.textContent);

  it("sorts decimals exactly, largest first on the first press, and exposes aria-sort", () => {
    render(<DataTable rows={rows} columns={columns} rowKey={(r) => r.id} caption="Test" />);
    const header = screen.getByRole("columnheader", { name: /Résultat/ });
    fireEvent.click(within(header).getByRole("button"));
    expect(header.getAttribute("aria-sort")).toBe("descending");
    expect(bodyOrder()).toEqual(["d100.01", "a10.5", "c9.75", "b-2.25"]);
    fireEvent.click(within(header).getByRole("button"));
    expect(header.getAttribute("aria-sort")).toBe("ascending");
    expect(bodyOrder()[0]).toBe("b-2.25");
  });

  it("opens a row with the keyboard", () => {
    const onRowAction = vi.fn();
    render(
      <DataTable
        rows={rows}
        columns={columns}
        rowKey={(r) => r.id}
        caption="Test"
        onRowAction={onRowAction}
      />,
    );
    const row = screen.getAllByRole("row")[2] as HTMLElement;
    row.focus();
    fireEvent.keyDown(row, { key: "Enter" });
    expect(onRowAction).toHaveBeenCalledWith(rows[1]);
  });
});

describe("DataTable on a phone", () => {
  const narrow = (matches: boolean) =>
    vi.spyOn(window, "matchMedia").mockImplementation(
      (query: string) =>
        ({
          matches: matches && query.includes("max-width: 720px"),
          media: query,
          onchange: null,
          addEventListener: () => undefined,
          removeEventListener: () => undefined,
          addListener: () => undefined,
          removeListener: () => undefined,
          dispatchEvent: () => false,
        }) as MediaQueryList,
    );

  it("shows every field, labelled, with low-priority ones in an expandable section", () => {
    narrow(true);
    const withLow: Column<Row>[] = [
      ...columns,
      { id: "x", header: "Détail", cell: () => "secondaire", priority: "low" },
    ];
    render(
      <Providers>
        <DataTable rows={rows} columns={withLow} rowKey={(r) => r.id} caption="Positions" />
      </Providers>,
    );
    expect(screen.queryByRole("table")).toBeNull();
    const region = screen.getByRole("region", { name: "Positions" });
    const cards = within(region).getAllByRole("listitem");
    expect(cards).toHaveLength(4);
    const first = cards[0] as HTMLElement;
    expect(within(first).getByText("Résultat")).toBeTruthy();
    expect(within(first).getByText("1 champ de plus")).toBeTruthy();
    expect(within(first).getByText("secondaire")).toBeTruthy();
    vi.restoreAllMocks();
  });

  it("sorts through a labelled select and opens a card with a real button", () => {
    narrow(true);
    const onRowAction = vi.fn();
    render(
      <Providers>
        <DataTable
          rows={rows}
          columns={columns}
          rowKey={(r) => r.id}
          caption="Test"
          onRowAction={onRowAction}
        />
      </Providers>,
    );
    fireEvent.change(screen.getByLabelText("Trier par"), { target: { value: "pnl:desc" } });
    const cards = screen.getAllByRole("listitem");
    expect(cards[0]?.textContent).toContain("100.01");
    fireEvent.click(within(cards[0] as HTMLElement).getByRole("button", { name: "Détails" }));
    expect(onRowAction).toHaveBeenCalledWith(rows[3]);
    vi.restoreAllMocks();
  });
});
