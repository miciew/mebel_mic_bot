import Link from "next/link";
import { Brand } from "./Brand";
import { Icon } from "@/components/ui/Icon";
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
          <Brand />
          <p>
            Мебель для вашего дома.
            <br />
            Подбор под ваш интерьер, размеры и бюджет.
          </p>
        </div>
        <nav aria-label="Каталог в подвале">
          <h2>Каталог</h2>
          <Link href="/catalog">Вся мебель</Link>
          <Link href="/catalog?hit=true">Хиты продаж</Link>
          <Link href="/favorites">Избранное</Link>
        </nav>
        <nav aria-label="Навигация в подвале">
          <h2>Покупателям</h2>
          <Link href="/#selection-help">Подбор мебели</Link>
          <Link href="/catalog?mode=photo">Поиск по фото</Link>
          <Link href="/#delivery">Доставка и оплата</Link>
          <Link href="/#about">О салоне</Link>
        </nav>
        <div className="footer-contacts">
          <h2>Контакты</h2>
          {address && (
            <p>
              <Icon name="pin" />
              {address}
            </p>
          )}
          {hours && (
            <p>
              <Icon name="clock" />
              {hours}
            </p>
          )}
          {managerUrl ? (
            <a href={managerUrl} target="_blank" rel="noopener noreferrer">
              <Icon name="chat" />
              Написать менеджеру
            </a>
          ) : (
            <Link href="/catalog">
              Найдите мебель в каталоге
              <Icon name="arrow" />
            </Link>
          )}
        </div>
      </div>
      <div className="container footer-bottom">
        <span>© {new Date().getFullYear()} Миц Мебель</span>
        <span>Ваш дом начинается с выбора.</span>
      </div>
    </footer>
  );
}
