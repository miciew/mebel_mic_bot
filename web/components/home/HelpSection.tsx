import Image from "next/image";
import { SearchForm } from "@/features/search/SearchForm";
export function HelpSection() {
  return (
    <section className="container selection-section" id="selection-help">
      <div className="selection-copy">
        <span className="eyebrow">Подбор мебели</span>
        <h2>
          Не знаете,
          <br />
          что выбрать?
        </h2>
        <p>
          Опишите мебель или загрузите фотографию — мы найдём подходящие
          варианты под ваши размеры и бюджет.
        </p>
        <SearchForm label="Поиск в подборе мебели" />
      </div>
      <div className="selection-image">
        <Image
          src="/images/selection-block.webp"
          alt="Мебель для гостиной в тёплом современном интерьере"
          fill
          sizes="(max-width: 767px) 100vw, 45vw"
        />
      </div>
    </section>
  );
}
