import Image from "next/image";
import { SearchForm } from "@/features/search/SearchForm";
export function HelpSection() {
  return (
    <section className="container selection-section" id="selection-help">
      <div className="selection-copy">
        <h2>Не знаете, что выбрать?</h2>
        <p>
          Опишите мебель или загрузите фотографию —<br />
          мы найдём подходящие варианты.
        </p>
        <SearchForm label="Поиск в подборе мебели" variant="inline" />
      </div>
      <div className="selection-image">
        <Image
          src="/images/selection-block.webp"
          alt="Мебель для гостиной в тёплом современном интерьере"
          fill
          sizes="(max-width: 767px) 100vw, 40vw"
        />
      </div>
    </section>
  );
}
