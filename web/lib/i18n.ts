// UI text in Amharic (default) and English.
// The Amharic strings were written by Claude: have a native speaker and a health
// communications officer review them before the site goes public.
import type { Locale } from "./ethiopian";

export const LOCALES: Locale[] = ["am", "en"];
export const isLocale = (v: string): v is Locale => (LOCALES as string[]).includes(v);

const en = {
  siteName: "Ethiopia Health Data",
  tagline: "Weekly disease surveillance and health service indicators",
  nav: { home: "Overview", surveillance: "Disease surveillance", indicators: "Health indicators", completeness: "Reporting" },
  language: "አማርኛ",
  thisWeek: "Week starting",
  alertsThisWeek: "Woredas on alert",
  watchThisWeek: "Woredas on watch",
  diseasesWithAlerts: "Diseases with alerts",
  mapTitle: "Alert level by woreda",
  mapNoBoundaries: "Points show woreda centres. Add woreda boundaries to draw areas.",
  level: { alert: "Alert", watch: "Watch", none: "No signal" },
  latestAlerts: "Latest alerts",
  disease: "Disease",
  region: "Region",
  zone: "Zone",
  woreda: "Woreda",
  week: "Week",
  cases: "Cases",
  threshold: "Threshold",
  method: "Why",
  allRegions: "All regions",
  show: "Show",
  weeklyCases: "Weekly cases",
  last26Weeks: "last 26 weeks",
  hiddenNote: (n: number) =>
    `${n} small count${n === 1 ? "" : "s"} (1–4 cases) hidden to protect privacy; totals are at least the value shown.`,
  forecastTitle: "Forecast: next 4 weeks",
  forecastNote: "Most likely number of cases, with an 80% range. Model estimates, not reports.",
  forecastNone: "No forecast published yet: a woreda needs about a year of weekly data.",
  expected: "Expected",
  range80: "80% range",
  indicator: "Indicator",
  period: "Period",
  value: "Value",
  numerator: "Numerator",
  denominator: "Denominator",
  hidden: "hidden",
  completenessTitle: "Monthly reporting completeness",
  completenessNote: "Share of open health facilities that sent their monthly report.",
  dataSet: "Data set",
  noData: "No data published yet.",
  apiDown: "The data service is not reachable right now. Please try again later.",
  updated: "Data as of",
  privacy: "Only aggregated figures are shown. Counts from 1 to 4 are hidden to protect privacy.",
  methods: { ears_c1: "sudden jump", ears_c2: "jump vs earlier weeks", ears_c3: "sustained rise", historical_limits: "above seasonal norm" },
  phase3: "above alert threshold",
};

type Dict = typeof en;

const am: Dict = {
  siteName: "የኢትዮጵያ የጤና መረጃ",
  tagline: "ሳምንታዊ የበሽታ ቅኝትና የጤና አገልግሎት አመልካቾች",
  nav: { home: "አጠቃላይ እይታ", surveillance: "የበሽታ ቅኝት", indicators: "የጤና አመልካቾች", completeness: "ሪፖርት" },
  language: "English",
  thisWeek: "የሚጀምርበት ሳምንት",
  alertsThisWeek: "ማስጠንቀቂያ ላይ ያሉ ወረዳዎች",
  watchThisWeek: "ክትትል ላይ ያሉ ወረዳዎች",
  diseasesWithAlerts: "ማስጠንቀቂያ ያላቸው በሽታዎች",
  mapTitle: "የማስጠንቀቂያ ደረጃ በወረዳ",
  mapNoBoundaries: "ነጥቦቹ የወረዳ ማዕከሎችን ያሳያሉ። ቦታዎችን ለመሳል የወረዳ ወሰኖችን ያክሉ።",
  level: { alert: "ማስጠንቀቂያ", watch: "ክትትል", none: "ምልክት የለም" },
  latestAlerts: "የቅርብ ጊዜ ማስጠንቀቂያዎች",
  disease: "በሽታ",
  region: "ክልል",
  zone: "ዞን",
  woreda: "ወረዳ",
  week: "ሳምንት",
  cases: "ታማሚዎች",
  threshold: "ወሰን",
  method: "ምክንያት",
  allRegions: "ሁሉም ክልሎች",
  show: "አሳይ",
  weeklyCases: "ሳምንታዊ ታማሚዎች",
  last26Weeks: "ያለፉት 26 ሳምንታት",
  hiddenNote: (n: number) =>
    `ግላዊነትን ለመጠበቅ ${n} ትናንሽ ቁጥሮች (ከ1–4 ታማሚዎች) ተደብቀዋል፤ ድምሩ ቢያንስ የሚታየው ነው።`,
  forecastTitle: "ትንበያ፡ የሚቀጥሉት 4 ሳምንታት",
  forecastNote: "በጣም ሊሆን የሚችለው የታማሚዎች ቁጥርና 80% ክልሉ። የሞዴል ግምት እንጂ ሪፖርት አይደለም።",
  forecastNone: "እስካሁን ትንበያ አልታተመም፤ አንድ ወረዳ የአንድ ዓመት ገደማ ሳምንታዊ መረጃ ያስፈልገዋል።",
  expected: "የሚጠበቅ",
  range80: "80% ክልል",
  indicator: "አመልካች",
  period: "ጊዜ",
  value: "ዋጋ",
  numerator: "አኃዝ",
  denominator: "አካፋይ",
  hidden: "ተደብቋል",
  completenessTitle: "ወርሃዊ የሪፖርት ሙሉነት",
  completenessNote: "ወርሃዊ ሪፖርታቸውን የላኩ ክፍት የጤና ተቋማት ድርሻ።",
  dataSet: "የመረጃ ስብስብ",
  noData: "እስካሁን የታተመ መረጃ የለም።",
  apiDown: "የመረጃ አገልግሎቱ አሁን አይገኝም። እባክዎ ቆይተው ይሞክሩ።",
  updated: "መረጃው የተወሰደበት",
  privacy: "የሚታዩት ድምር አኃዞች ብቻ ናቸው። ግላዊነትን ለመጠበቅ ከ1 እስከ 4 ያሉ ቁጥሮች ተደብቀዋል።",
  methods: { ears_c1: "ድንገተኛ ጭማሪ", ears_c2: "ካለፉት ሳምንታት ጭማሪ", ears_c3: "የቀጠለ ጭማሪ", historical_limits: "ከወቅቱ የተለመደ በላይ" },
  phase3: "ከማስጠንቀቂያ ወሰን በላይ",
};

export const DICT: Record<Locale, Dict> = { am, en };
export const t = (locale: Locale) => DICT[locale];

const DISEASES: Record<string, { am: string; en: string }> = {
  malaria: { am: "ወባ", en: "Malaria" },
  cholera: { am: "ኮሌራ", en: "Cholera" },
  measles: { am: "ኩፍኝ", en: "Measles" },
  acute_watery_diarrhoea: { am: "አጣዳፊ ውሃማ ተቅማጥ", en: "Acute watery diarrhoea" },
  dysentery: { am: "ደም ተቅማጥ", en: "Dysentery" },
  meningitis: { am: "ማጅራት ገትር", en: "Meningitis" },
  meningococcal_meningitis: { am: "ማጅራት ገትር (ሜኒንጎኮካል)", en: "Meningococcal meningitis" },
  typhoid_fever: { am: "ታይፎይድ", en: "Typhoid fever" },
  relapsing_fever: { am: "የሚያገረሽ ትኩሳት", en: "Relapsing fever" },
  typhus: { am: "ታይፈስ", en: "Typhus" },
  rabies: { am: "የእብድ ውሻ በሽታ", en: "Rabies" },
  rabies_exposure: { am: "የውሻ ንክሻ", en: "Dog bites (rabies exposure)" },
  anthrax: { am: "አንትራክስ", en: "Anthrax" },
  acute_flaccid_paralysis: { am: "ድንገተኛ ልምሻ", en: "Acute flaccid paralysis" },
  neonatal_tetanus: { am: "የጨቅላ ቴታነስ", en: "Neonatal tetanus" },
  yellow_fever: { am: "ቢጫ ወባ", en: "Yellow fever" },
  dengue: { am: "ዴንጊ", en: "Dengue" },
  ebola_marburg: { am: "ኢቦላ / ማርበርግ", en: "Ebola / Marburg" },
  covid19: { am: "ኮቪድ-19", en: "COVID-19" },
  mpox: { am: "ኤምፖክስ", en: "Mpox" },
  plague: { am: "ወረርሽኝ (ፕሌግ)", en: "Plague" },
  severe_acute_malnutrition: { am: "ከፍተኛ የምግብ እጥረት", en: "Severe acute malnutrition" },
};

const REGIONS: Record<string, { am: string; en: string }> = {
  addis_ababa: { am: "አዲስ አበባ", en: "Addis Ababa" },
  afar: { am: "አፋር", en: "Afar" },
  amhara: { am: "አማራ", en: "Amhara" },
  benishangul_gumuz: { am: "ቤኒሻንጉል ጉሙዝ", en: "Benishangul-Gumuz" },
  central_ethiopia: { am: "ማዕከላዊ ኢትዮጵያ", en: "Central Ethiopia" },
  dire_dawa: { am: "ድሬ ዳዋ", en: "Dire Dawa" },
  gambela: { am: "ጋምቤላ", en: "Gambela" },
  harari: { am: "ሐረሪ", en: "Harari" },
  oromia: { am: "ኦሮሚያ", en: "Oromia" },
  sidama: { am: "ሲዳማ", en: "Sidama" },
  somali: { am: "ሶማሌ", en: "Somali" },
  south_ethiopia: { am: "ደቡብ ኢትዮጵያ", en: "South Ethiopia" },
  south_west_ethiopia: { am: "ደቡብ ምዕራብ ኢትዮጵያ", en: "South West Ethiopia" },
  tigray: { am: "ትግራይ", en: "Tigray" },
  unknown: { am: "ያልታወቀ", en: "Unknown" },
};

const humanise = (code: string) => code.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
export const diseaseName = (code: string, l: Locale) => DISEASES[code]?.[l] ?? humanise(code);
export const regionName = (code: string | null, l: Locale) =>
  code ? (REGIONS[code]?.[l] ?? humanise(code)) : "–";
export const fmtNumber = (n: number | null | undefined, l: Locale, digits = 0) =>
  n === null || n === undefined
    ? "–"
    : n.toLocaleString(l === "am" ? "am-ET" : "en-GB", { maximumFractionDigits: digits });
