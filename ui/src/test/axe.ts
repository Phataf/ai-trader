import axe from "axe-core";

/**
 * Runs axe-core on a rendered tree and returns readable violations. Colour contrast is checked in the browser
 * (jsdom computes no styles); every other WCAG 2.2 A/AA rule runs here.
 */
export async function axeViolations(root: Element): Promise<string[]> {
  const result = await axe.run(root, {
    runOnly: {
      type: "tag",
      values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"],
    },
    rules: {
      "color-contrast": { enabled: false },
      // The test mounts the app into a bare container: landmarks are checked on the real page.
      region: { enabled: false },
    },
  });
  return result.violations.map(
    (v) =>
      `${v.id} (${v.impact ?? "n/a"}): ${v.help}\n  ${v.nodes.map((n) => n.target.join(" ")).join("\n  ")}`,
  );
}
