import Link from "next/link";
export function SiteFooter({
  managerUrl,
  address,
  hours,
}: {
  managerUrl?: string;
  address: string;
  hours: string;
}) {
  return (
    <footer className="site-footer">
      <div className="container footer-grid">
        <div>
          <Link href="/" className="footer-brand">
            миц.
          </Link>
          <p>Мебель, с которой начинается дом.</p>
        </div>
        <nav aria-label="Навигация в подвале">
          <Link href="/catalog">Каталог мебели</Link>
          <Link href="/favorites">Избранное</Link>
          <Link href="/catalog?mode=photo">Поиск по фото</Link>
        </nav>
        <div>
          {managerUrl && (
            <a href={managerUrl} target="_blank" rel="noopener noreferrer">
              Написать в WhatsApp ↗
            </a>
          )}
          {address && <p>{address}</p>}
          {hours && <p>{hours}</p>}
        </div>
      </div>
      <div className="container footer-bottom">
        <span>© {new Date().getFullYear()} Миц Мебель</span>
        <span>Выбирайте то, что близко вам.</span>
      </div>
    </footer>
  );
}
