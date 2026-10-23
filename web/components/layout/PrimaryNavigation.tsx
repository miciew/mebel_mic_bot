"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Icon } from "@/components/ui/Icon";

export function PrimaryNavigation() {
  const pathname = usePathname();
  return (
    <>
      <Link
        href="/catalog"
        className="button catalog-button"
        aria-current={pathname.startsWith("/catalog") ? "page" : undefined}
      >
        <Icon name="menu" />
        Каталог
        <Icon name="chevron" />
      </Link>
      <nav aria-label="Основная навигация">
        <Link href="/" aria-current={pathname === "/" ? "page" : undefined}>
          Главная
        </Link>
        <Link href="/#selection-help">Подбор мебели</Link>
        <Link href="/#about">О салоне</Link>
        <Link href="/#delivery">Доставка и оплата</Link>
        <Link href="/#contacts">Контакты</Link>
      </nav>
    </>
  );
}
