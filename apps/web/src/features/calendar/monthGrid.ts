/** Month-view geometry: whole Mon-first weeks, and how far the month view goes.
 * Dates are local "YYYY-MM-DD" strings, months "YYYY-MM". */

function ymd(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export interface GridCell {
  date: string;
  /** false for the neighbouring months' days that complete the first/last week */
  inMonth: boolean;
}

/** Every day of the weeks the month touches, like Google Calendar: the first
 * row starts on the Monday on or before the 1st and the last row ends on the
 * Sunday on or after the last day — November 2026 shows Oct 26 … Dec 6 instead
 * of blank cells around Nov 1 and Nov 30. */
export function gridDates(ym: string): GridCell[] {
  const [y, m] = ym.split("-").map(Number);
  const first = new Date(y, m - 1, 1);
  const last = new Date(y, m, 0);
  const lead = (first.getDay() + 6) % 7; // days back to Monday
  const trail = (7 - last.getDay()) % 7; // days on to Sunday
  const cells: GridCell[] = [];
  for (let i = -lead; i < last.getDate() + trail; i++) {
    const d = new Date(y, m - 1, 1 + i);
    cells.push({ date: ymd(d), inMonth: d.getMonth() === m - 1 });
  }
  return cells;
}

/** The [start, end] dates to fetch so the neighbouring days carry their events. */
export function gridRange(ym: string): [string, string] {
  const cells = gridDates(ym);
  return [cells[0].date, cells[cells.length - 1].date];
}

export function shiftYm(ym: string, delta: number): string {
  const [y, m] = ym.split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

/** How far the month view goes: back to the semester's first month, forward to
 * December of next year. It used to stop at the semester's last month by
 * clamping only what was drawn — Next then fetched January while still drawing
 * December, so December repeated with nothing in it. */
export function monthBounds(
  semesterStart: string | undefined,
  today: string,
): { min: string | null; max: string } {
  return {
    min: semesterStart ? semesterStart.slice(0, 7) : null,
    max: `${Number(today.slice(0, 4)) + 1}-12`,
  };
}

export function clampYm(ym: string, bounds: { min: string | null; max: string }): string {
  if (bounds.min && ym < bounds.min) return bounds.min;
  return ym > bounds.max ? bounds.max : ym;
}
