import Link from "next/link";
import { FavoritesLink } from "./FavoritesLink";
export function SiteHeader() {
  return (
    <header className="site-header">
      <div className="container header-inner">
        <Link href="/" className="brand" aria-label="Миц Мебель — главная">
          <span>
            миц<span className="brand-dot">.</span>
          </span>
          <small>мебель</small>
        </Link>
        <nav aria-label="Основная навигация">
          <Link href="/catalog">Каталог</Link>
          <Link href="/catalog#search" className="header-search">
            Подобрать мебель
          </Link>
        </nav>
        <FavoritesLink />
      </div>
    </header>
  );
}
