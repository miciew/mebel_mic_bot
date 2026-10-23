import Image from "next/image";
import Link from "next/link";
import { Icon } from "@/components/ui/Icon";
import { SearchForm } from "@/features/search/SearchForm";

export function Hero() {
  return (
    <>
      <section className="hero">
        <div className="container hero-inner">
          <div className="hero-copy">
            <span className="eyebrow">Мебель для дома</span>
            <h1>
              Стильная мебель
              <br />
              для вашего дома
            </h1>
            <p>
              Подберём мебель под ваш интерьер,
              <br className="desktop-break" /> размеры и бюджет.
            </p>
            <div className="button-row">
              <Link href="/catalog" className="button">
                Смотреть каталог
                <Icon name="arrow" />
              </Link>
              <Link href="#home-search" className="button button-secondary">
                <Icon name="filters" />
                Подобрать мебель
              </Link>
            </div>
            <div className="hero-features">
              <span>
                <Icon name="grid" />
                Для каждой комнаты
              </span>
              <span>
                <Icon name="dimensions" />
                Под ваши размеры
              </span>
              <span>
                <Icon name="camera" />
                Поиск по фото
              </span>
            </div>
          </div>
          <div className="hero-image">
            <Image
              src="/images/hero-main.webp"
              alt="Светлая гостиная с мягким диваном в тёплых оттенках"
              fill
              sizes="(max-width: 767px) 100vw, 55vw"
              preload
            />
          </div>
        </div>
      </section>
      <section className="container hero-search" id="home-search">
        <div>
          <h2>Найдём мебель по модели, артикулу или описанию</h2>
          <p>Расскажите, что ищете — учтём ваши пожелания.</p>
        </div>
        <SearchForm label="Главный поиск мебели" />
      </section>
    </>
  );
}
