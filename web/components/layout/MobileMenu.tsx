"use client";
import Link from "next/link";
import { useState } from "react";
import { Drawer } from "@/components/ui/Drawer";
import { Icon } from "@/components/ui/Icon";

const navigationLinks = [
  ["/catalog", "Каталог"],
  ["/#selection-help", "Подбор мебели"],
  ["/#about", "О салоне"],
  ["/#delivery", "Доставка и оплата"],
  ["/#contacts", "Контакты"],
] as const;

export function MobileMenu({ managerUrl }: { managerUrl?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mobile-menu">
      <button
        className="icon-button"
        type="button"
        aria-label="Открыть меню"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        <Icon name="menu" />
      </button>
      <Drawer
        open={open}
        close={() => setOpen(false)}
        title="Меню"
        label="Навигация сайта"
      >
        <nav aria-label="Мобильная навигация">
          {navigationLinks.map(([href, label]) => (
            <Link key={href} href={href} onClick={() => setOpen(false)}>
              {label}
              <Icon name="arrow" />
            </Link>
          ))}
          <Link href="/favorites" onClick={() => setOpen(false)}>
            Избранное
            <Icon name="heart" />
          </Link>
        </nav>
        {managerUrl && (
          <a
            className="button"
            href={managerUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            Связаться с менеджером
            <Icon name="chat" />
          </a>
        )}
      </Drawer>
    </div>
  );
}
