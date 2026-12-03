import Link from "next/link";
import type { Locale } from "@/lib/ethiopian";
import { t } from "@/lib/i18n";

const PAGES = ["home", "surveillance", "indicators", "completeness"] as const;
export type Page = (typeof PAGES)[number];

export function Shell({ locale, page, children }: { locale: Locale; page: Page; children: React.ReactNode }) {
  const d = t(locale);
  const href = (p: Page, l: Locale = locale) => `/${l}${p === "home" ? "" : `/${p}`}`;
  return (
    <>
      <header className="site">
        <div className="inner">
          <Link href={href("home")} className="brand">{d.siteName}</Link>
          <nav aria-label="main">
            {PAGES.map((p) => (
              <Link key={p} href={href(p)} aria-current={p === page ? "page" : undefined}>{d.nav[p]}</Link>
            ))}
          </nav>
          <Link href={href(page, locale === "am" ? "en" : "am")} className="lang" hrefLang={locale === "am" ? "en" : "am"}>
            {d.language}
          </Link>
        </div>
      </header>
      <main>{children}</main>
      <footer><div className="inner">{d.privacy}</div></footer>
    </>
  );
}

export function ApiError({ locale, show }: { locale: Locale; show: boolean }) {
  return show ? <p className="error" role="alert">{t(locale).apiDown}</p> : null;
}
