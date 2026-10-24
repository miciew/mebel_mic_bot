import Link from "next/link";
import { Icon } from "./Icon";
export function EmptyState({
  title,
  description,
  href,
  action,
}: {
  title: string;
  description?: string;
  href?: string;
  action?: string;
}) {
  return (
    <div className="empty-state">
      <span className="empty-mark" aria-hidden="true">
        <Icon name="search" />
      </span>
      <h2>{title}</h2>
      {description && <p>{description}</p>}
      {href && (
        <Link className="button button-secondary" href={href}>
          {action ?? "Открыть каталог"}
        </Link>
      )}
    </div>
  );
}
