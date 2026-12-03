// Ethiopian (Ge'ez) calendar: same JDN arithmetic as ethhealth/common/ethiopian_calendar.py,
// so the website and the data platform always agree on dates.

const EPOCH = 1724220; // JDN of the day before 1 Meskerem 1 (Amete Mihret)
const UNIX_EPOCH_JDN = 2440588; // JDN of 1970-01-01

export type EthiopianDate = { year: number; month: number; day: number };

export const MONTHS = {
  am: ["መስከረም", "ጥቅምት", "ኅዳር", "ታኅሣሥ", "ጥር", "የካቲት", "መጋቢት", "ሚያዝያ", "ግንቦት", "ሰኔ", "ሐምሌ", "ነሐሴ", "ጳጉሜን"],
  en: ["Meskerem", "Tikimt", "Hidar", "Tahsas", "Tir", "Yekatit", "Megabit", "Miyazya", "Ginbot", "Sene", "Hamle", "Nehase", "Pagume"],
} as const;

/** Parse "YYYY-MM-DD" as a calendar date (no time zone shifts). */
function jdnFromIso(iso: string): number {
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return Math.floor(Date.UTC(y, m - 1, d) / 86_400_000) + UNIX_EPOCH_JDN;
}

export function toEthiopian(iso: string): EthiopianDate {
  const n = jdnFromIso(iso) - EPOCH - 1;
  const cycle = Math.floor((n + 365) / 1461);
  const r = (n + 365) - cycle * 1461;
  const yearInCycle = Math.min(Math.floor(r / 365), 3);
  const dayOfYear = r - 365 * yearInCycle;
  return { year: 4 * cycle + yearInCycle, month: Math.floor(dayOfYear / 30) + 1, day: (dayOfYear % 30) + 1 };
}

export function toGregorianIso(ec: EthiopianDate): string {
  const jdn = EPOCH + 365 * (ec.year - 1) + Math.floor(ec.year / 4) + 30 * (ec.month - 1) + ec.day;
  return new Date((jdn - UNIX_EPOCH_JDN) * 86_400_000).toISOString().slice(0, 10);
}

export type Locale = "am" | "en";

/** "10 Tikimt 2017" / "ጥቅምት 10 ቀን 2017 ዓ.ም." */
export function formatEc(iso: string | null | undefined, locale: Locale): string {
  if (!iso) return "–";
  const ec = toEthiopian(iso);
  return locale === "am"
    ? `${MONTHS.am[ec.month - 1]} ${ec.day} ቀን ${ec.year} ዓ.ም.`
    : `${ec.day} ${MONTHS.en[ec.month - 1]} ${ec.year} EC`;
}

/** Short label for chart axes: "ጥቅ 10" / "Tik 10". */
export function shortEc(iso: string, locale: Locale): string {
  const ec = toEthiopian(iso);
  const name = MONTHS[locale][ec.month - 1];
  return `${locale === "am" ? name.slice(0, 3) : name.slice(0, 3)} ${ec.day}`;
}

/** DHIS2 monthly period "201701" on an Ethiopian-calendar instance -> "Meskerem 2017". */
export function formatEcPeriod(period: string, locale: Locale): string {
  const m = /^(\d{4})(\d{2})$/.exec(period);
  if (!m) return period;
  const month = Number(m[2]);
  return `${MONTHS[locale][month - 1] ?? m[2]} ${m[1]}${locale === "am" ? " ዓ.ም." : ""}`;
}
