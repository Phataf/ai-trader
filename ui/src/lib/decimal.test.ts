import {
  addDecimal,
  compareDecimal,
  formatAmount,
  formatExact,
  formatPercent,
  isDecimalString,
  signOf,
  subtractDecimal,
} from "./decimal";

const fr = "fr-FR";
const MINUS = "−";
/** French grouping uses a narrow no-break space; compare on visible characters only. */
const plain = (s: string) => s.replace(/[  ]/g, " ");

describe("decimal strings", () => {
  it("recognises decimal strings only", () => {
    expect(isDecimalString("12.40")).toBe(true);
    expect(isDecimalString("-0.0001")).toBe(true);
    expect(isDecimalString("1e3")).toBe(false);
    expect(isDecimalString("12,4")).toBe(false);
    expect(() => signOf("abc")).toThrow(TypeError);
  });

  it("reads the sign without conversion", () => {
    expect(signOf("-0.00")).toBe(0);
    expect(signOf("0.000")).toBe(0);
    expect(signOf("-0.01")).toBe(-1);
    expect(signOf("7")).toBe(1);
  });

  it("compares and adds exactly where binary floating point fails", () => {
    expect(addDecimal("0.1", "0.2")).toBe("0.3");
    expect(subtractDecimal("100.00", "0.01")).toBe("99.99");
    expect(addDecimal("-48.20", "48.20")).toBe("0.00");
    expect(compareDecimal("1.10", "1.1")).toBe(0);
    expect(compareDecimal("-2.5", "-2.49")).toBe(-1);
    expect(compareDecimal("12345678901234567890.123", "12345678901234567890.122")).toBe(1);
  });
});

describe("formatting", () => {
  it("always signs results and uses the typographic minus", () => {
    expect(formatAmount("12.4", { signed: true, locale: fr })).toBe("+12,40");
    expect(formatAmount("-8.15", { signed: true, locale: fr })).toBe(`${MINUS}8,15`);
    expect(formatAmount("-8.15", { locale: fr })).toBe(`${MINUS}8,15`);
    expect(formatAmount("0.00", { signed: true, locale: fr })).toBe("0,00");
  });

  it("rounds half away from zero on the decimal digits, not on a float", () => {
    // 1.005 is 1.00499999… in binary: a float-based formatter would print 1,00.
    expect(formatAmount("1.005", { locale: fr })).toBe("1,01");
    expect(formatAmount("-1.005", { locale: fr })).toBe(`${MINUS}1,01`);
  });

  it("keeps every digit of prices and volumes", () => {
    expect(formatExact("1.084725", fr)).toBe("1,084725");
    expect(plain(formatExact("2641.30", fr))).toBe("2 641,30");
    expect(plain(formatExact("12345678901234567.25", fr))).toBe("12 345 678 901 234 567,25");
  });

  it("formats fractions as percentages", () => {
    expect(plain(formatPercent("0.1234", { digits: 2, locale: fr }))).toBe("12,34 %");
    expect(plain(formatPercent("-0.05", { signed: true, locale: fr }))).toBe(`${MINUS}5,0 %`);
  });
});
