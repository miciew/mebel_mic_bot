import Image from "next/image";
import { Icon } from "@/components/ui/Icon";
export function ContactCTA({
  managerUrl,
  address,
  hours,
}: {
  managerUrl?: string;
  address?: string;
  hours?: string;
}) {
  return (
    <section className="container showroom-section" id="about">
      <div className="showroom-copy" id="contacts">
        <h2>Наш салон</h2>
        <p>
          Поможем подобрать мебель
          <br />и ответим на ваши вопросы.
        </p>
        {address && (
          <p className="contact-line">
            <Icon name="pin" />
            {address}
          </p>
        )}
        {hours && (
          <p className="contact-line">
            <Icon name="clock" />
            {hours}
          </p>
        )}
        {managerUrl && (
          <a
            className="button"
            href={managerUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            Связаться с менеджером
            <Icon name="arrow" />
          </a>
        )}
      </div>
      <div className="showroom-image">
        <Image
          src="/images/showroom-block.webp"
          alt="Подборка мебели в светлом интерьере"
          fill
          sizes="(max-width: 767px) 100vw, 58vw"
        />
      </div>
    </section>
  );
}
