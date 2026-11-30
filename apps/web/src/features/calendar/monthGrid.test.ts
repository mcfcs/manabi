import { describe, expect, it } from "vitest";

import { gridDates, gridRange, monthBounds, shiftYm } from "./monthGrid";

describe("month grid (Mon-first, whole weeks)", () => {
  it("fills the first and last week with the neighbouring months' days", () => {
    // November 2026 as Gio saw it: Sun Nov 1 alone on the first row, Mon Nov 30
    // alone on the last — Oct 26–31 and Dec 1–6 were blank cells.
    const cells = gridDates("2026-11");
    expect(cells).toHaveLength(42);
    expect(cells[0]).toEqual({ date: "2026-10-26", inMonth: false });
    expect(cells[6]).toEqual({ date: "2026-11-01", inMonth: true });
    expect(cells[35]).toEqual({ date: "2026-11-30", inMonth: true });
    expect(cells[36]).toEqual({ date: "2026-12-01", inMonth: false });
    expect(cells[41]).toEqual({ date: "2026-12-06", inMonth: false });
  });

  it("adds no extra week when the month already fills its rows", () => {
    // February 2027 starts on a Monday and ends on a Sunday: exactly 4 rows
    const cells = gridDates("2027-02");
    expect(cells).toHaveLength(28);
    expect(cells.every((c) => c.inMonth)).toBe(true);
  });

  it("asks the server for the whole grid, not just the month", () => {
    expect(gridRange("2026-11")).toEqual(["2026-10-26", "2026-12-06"]);
  });

  it("crosses year ends", () => {
    expect(gridRange("2026-12")).toEqual(["2026-11-30", "2027-01-03"]);
    expect(shiftYm("2026-12", 1)).toBe("2027-01");
    expect(shiftYm("2027-01", -1)).toBe("2026-12");
  });
});

describe("month navigation bounds", () => {
  it("runs from the semester's first month to December of next year", () => {
    expect(monthBounds("2026-08-05", "2026-11-30")).toEqual({ min: "2026-08", max: "2027-12" });
  });

  it("has no lower bound until the semester is known", () => {
    expect(monthBounds(undefined, "2026-11-30")).toEqual({ min: null, max: "2027-12" });
  });
});
