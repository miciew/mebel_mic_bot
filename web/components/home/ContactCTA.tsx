import Link from "next/link";
export function ContactCTA({ managerUrl }: { managerUrl?: string }) {
  return (
    <section className="contact-cta container">
      <span className="eyebrow">Место, куда хочется возвращаться</span>
      <h2>
        Соберите дом,
        <br />
        <em>который похож на вас.</em>
      </h2>
      {managerUrl ? (
        <a
          className="button"
          href={managerUrl}
          target="_blank"
          rel="noopener noreferrer"
        >
          Обсудить выбор с менеджером ↗
        </a>
      ) : (
        <Link className="button" href="/catalog">
          Найти свою мебель →
        </Link>
      )}
    </section>
  );
}
