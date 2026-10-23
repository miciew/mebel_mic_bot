import Link from "next/link";
import type { FilterValue } from "@/types/api";
import { Brand } from "./Brand";
import { Icon } from "@/components/ui/Icon";
export function SiteFooter({
  managerUrl,
  address,
  hours,
  categories = [],
}: {
  managerUrl?: string;
  address: string;
  hours: string;
  categories?: FilterValue[];
}) {
  const phone = managerUrl ? new URL(managerUrl).pathname.slice(1) : "";
  return (
    <footer className="site-footer">
      <div className="container footer-grid">
        <div className="footer-about">
          <Brand />
          <p>Мебель для вашего дома.</p>
        </div>
        <nav aria-label="Каталог в подвале">
          <h2>Каталог</h2>
          {categories.length ? (
            categories.map((item) => (
              <Link
                key={item.value}
                href={`/catalog?${new URLSearchParams({ category: item.value })}`}
              >
                {item.value}
              </Link>
            ))
          ) : (
            <Link href="/catalog">Вся мебель</Link>
          )}
        </nav>
        <nav aria-label="Навигация в подвале">
          <h2>Покупателям</h2>
          <Link href="/#selection-help">Подбор мебели</Link>
          <Link href="/#delivery">Доставка и оплата</Link>
          <Link href="/#about">О салоне</Link>
          <Link href="/#contacts">Контакты</Link>
          <Link href="/favorites">Избранное</Link>
        </nav>
        <div className="footer-contacts">
          <h2>Связь</h2>
          {managerUrl && (
            <a href={managerUrl} target="_blank" rel="noopener noreferrer">
              <Icon name="phone" />+{phone}
            </a>
          )}
          {managerUrl && (
            <a href={managerUrl} target="_blank" rel="noopener noreferrer">
              Написать менеджеру
              <Icon name="chat" />
            </a>
          )}
          {address && <p>{address}</p>}
          {hours && <p>{hours}</p>}
          <details id="delivery" className="footer-delivery">
            <summary>Доставка и оплата</summary>
            <p>
              Доступные сведения о доставке смотрите в карточке выбранного
              товара. Условия оплаты уточняйте у менеджера.
            </p>
          </details>
        </div>
      </div>
      <div className="container footer-bottom">
        <span>© {new Date().getFullYear()} Миц Мебель</span>
      </div>
    </footer>
  );
}
