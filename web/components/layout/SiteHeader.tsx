import Link from "next/link";
import { FavoritesLink } from "./FavoritesLink";
import { Brand } from "./Brand";
import { MobileMenu } from "./MobileMenu";
import { PrimaryNavigation } from "./PrimaryNavigation";
import { Icon } from "@/components/ui/Icon";
import { SearchForm } from "@/features/search/SearchForm";

export function SiteHeader({
  managerUrl,
  address,
  hours,
}: {
  managerUrl?: string;
  address?: string;
  hours?: string;
}) {
  const phone = managerUrl
    ? new URL(managerUrl).pathname.replace(/\D/g, "")
    : "";
  return (
    <header className="site-header">
      <div className="container header-top">
        <Brand />
        <div className="header-contact">
          {address && (
            <Link className="header-address" href="/#contacts">
              <Icon name="pin" />
              <span>
                {address}
                {hours && <small>{hours}</small>}
              </span>
            </Link>
          )}
          {!address && hours && (
            <span className="header-hours">
              <Icon name="clock" />
              {hours}
            </span>
          )}
          {managerUrl && (
            <a
              className="header-manager"
              href={managerUrl}
              target="_blank"
              rel="noopener noreferrer"
            >
              <Icon name="phone" />
              <span>
                +{phone}
                <small>Написать менеджеру</small>
              </span>
            </a>
          )}
          <div className="header-desktop-favorite">
            <FavoritesLink />
          </div>
        </div>
        <div className="header-mobile-actions">
          <FavoritesLink />
          <MobileMenu managerUrl={managerUrl} />
        </div>
      </div>
      <div className="header-nav-bar">
        <div className="container header-nav">
          <PrimaryNavigation />
          <SearchForm variant="nav" label="Поиск в шапке сайта" />
        </div>
      </div>
    </header>
  );
}
