import Link from "next/link";
export function Brand() {
  return (
    <Link href="/" className="brand" aria-label="Миц Мебель — главная">
      <span className="brand-monogram" aria-hidden="true">
        М
      </span>
      <span className="brand-text">
        <strong>Миц Мебель</strong>
        <small>Мебельный салон</small>
      </span>
    </Link>
  );
}
