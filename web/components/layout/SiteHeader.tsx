import Link from "next/link";
import { FavoritesLink } from "./FavoritesLink";
import { Brand } from "./Brand";
import { MobileMenu } from "./MobileMenu";
import { PrimaryNavigation } from "./PrimaryNavigation";
import { Icon } from "@/components/ui/Icon";

export function SiteHeader({
  managerUrl,
  address,
  hours,
}: {
  managerUrl?: string;
  address?: string;
  hours?: string;
}) {
  return (
    <header className="site-header">
      <div className="container header-top">
        <Brand />
        {address && (
          <Link className="header-address" href="/#contacts">
            <Icon name="pin" />
            <span>{address}</span>
          </Link>
        )}
        <div className="header-contact">
          {hours && (
            <span>
              <Icon name="clock" />
              {hours}
            </span>
          )}
          {managerUrl && (
            <a
              href={managerUrl}
              className="button button-secondary"
              target="_blank"
              rel="noopener noreferrer"
            >
              <Icon name="chat" />
              Связаться
            </a>
          )}
        </div>
        <div className="header-mobile-actions">
          <FavoritesLink />
          <MobileMenu managerUrl={managerUrl} />
        </div>
      </div>
      <div className="header-nav-bar">
        <div className="container header-nav">
          <PrimaryNavigation />
          <Link href="/catalog#search" className="header-search-link">
            <Icon name="search" />
            Поиск мебели…
          </Link>
          <FavoritesLink />
        </div>
      </div>
    </header>
  );
}
