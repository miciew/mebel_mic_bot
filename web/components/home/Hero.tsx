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
            <h1>
              Стильная мебель
              <br />
              <span>для вашего дома</span>
            </h1>
            <p>
              Подберём мебель под ваш интерьер,
              <br />
              размеры и бюджет.
            </p>
            <div className="button-row">
              <Link href="/catalog" className="button">
                Смотреть каталог
                <Icon name="arrow" />
              </Link>
              <Link href="#home-search" className="button button-secondary">
                Подобрать мебель
              </Link>
            </div>
            <div className="hero-features">
              <span>
                <Icon name="sofa" />
                <span>
                  Для каждой
                  <br />
                  комнаты
                </span>
              </span>
              <span>
                <Icon name="dimensions" />
                <span>
                  Под ваши
                  <br />
                  размеры
                </span>
              </span>
              <span>
                <Icon name="camera" />
                <span>
                  Поиск
                  <br />
                  по фото
                </span>
              </span>
            </div>
          </div>
          <div className="hero-image">
            <Image
              src="/images/hero-main.webp"
              alt="Светлая гостиная с мягким диваном в тёплых оттенках"
              fill
              sizes="(max-width: 767px) 100vw, 58vw"
              preload
            />
          </div>
        </div>
      </section>
      <section className="container hero-search" id="home-search">
        <h2>Найдём мебель по модели, артикулу или описанию</h2>
        <p>Расскажите, что ищете — учтём ваши пожелания.</p>
        <SearchForm label="Главный поиск мебели" variant="inline" />
      </section>
    </>
  );
}
