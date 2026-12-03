import { test } from "node:test";
import assert from "node:assert/strict";
import { toEthiopian, toGregorianIso, formatEc, formatEcPeriod } from "./ethiopian.ts";

// Same reference dates as the Python tests (tests/test_ethiopian_calendar.py)
const KNOWN: [string, [number, number, number]][] = [
  ["2024-09-11", [2017, 1, 1]],
  ["2023-09-12", [2016, 1, 1]],
  ["2023-09-11", [2015, 13, 6]],
  ["2024-01-07", [2016, 4, 28]],
  ["1896-03-01", [1888, 6, 23]],
];

test("known dates", () => {
  for (const [iso, [y, m, d]] of KNOWN) {
    assert.deepEqual(toEthiopian(iso), { year: y, month: m, day: d }, iso);
    assert.equal(toGregorianIso({ year: y, month: m, day: d }), iso);
  }
});

test("round trip 1950-2050", () => {
  for (let t = Date.UTC(1950, 0, 1); t <= Date.UTC(2050, 11, 31); t += 86_400_000) {
    const iso = new Date(t).toISOString().slice(0, 10);
    assert.equal(toGregorianIso(toEthiopian(iso)), iso);
  }
});

test("formatting", () => {
  assert.equal(formatEc("2024-10-20", "en"), "10 Tikimt 2017 EC");
  assert.equal(formatEc("2024-10-20", "am"), "ጥቅምት 10 ቀን 2017 ዓ.ም.");
  assert.equal(formatEcPeriod("201701", "en"), "Meskerem 2017");
  assert.equal(formatEcPeriod("201613", "am"), "ጳጉሜን 2016 ዓ.ም.");
});
