import { auditEvents } from "@/mocks/fixtures";
import { chainLinked } from "./GovernanceScreens";

describe("audit chain linkage", () => {
  it("accepts a chain where each event cites its predecessor's hash", () => {
    expect(chainLinked(auditEvents(200))).toEqual({ ok: true, breakAt: null });
  });

  it("reports the first event whose link is broken", () => {
    const events = auditEvents(200).map((e) => (e.seq === 57 ? { ...e, prev_hash: "f".repeat(64) } : e));
    expect(chainLinked(events)).toEqual({ ok: false, breakAt: 57 });
  });
});
