import Link from "next/link";
export function HelpSection() {
  return (
    <>
      <section className="help-section container" id="selection-help">
        <div>
          <span className="eyebrow">От идеи — к вашему дому</span>
          <h2>
            Знаете, чего хотите?
            <br />
            <em>Просто опишите.</em>
          </h2>
        </div>
        <div>
          <p>
            «Белая кухня до 150000» или «диван дельфин серый». Укажите размеры,
            добавьте фотографию — найдём подходящие варианты в каталоге.
          </p>
          <div className="button-row">
            <Link href="/catalog#search" className="button">
              Подобрать мебель →
            </Link>
            <Link
              href="/catalog?mode=photo"
              className="button button-secondary"
            >
              Поиск по фото
            </Link>
          </div>
        </div>
      </section>
      <section className="benefits container" aria-label="Возможности подбора">
        <div>
          <span>01</span>
          <h3>Все условия вместе</h3>
          <p>Модель, цена, цвет и механизм учитываются в одном запросе.</p>
        </div>
        <div>
          <span>02</span>
          <h3>Под ваши размеры</h3>
          <p>
            Задайте границы в сантиметрах и найдите мебель для своего
            пространства.
          </p>
        </div>
        <div>
          <span>03</span>
          <h3>Вдохновение в фото</h3>
          <p>
            Покажите понравившуюся мебель — подберём визуально похожие товары.
          </p>
        </div>
      </section>
    </>
  );
}
