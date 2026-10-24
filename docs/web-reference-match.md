# Главная по утверждённому макету

Ветка: `chatgpt/web-redesign-v2`. Уточнение после коммита первоначального редизайна `8d6085e`.

Источники для сравнения:

- [Утверждённый mockup, 1024×1536](design/home-reference.png).
- [Страница с рабочим API, 1024×1538](design/home-implemented-1024.png).

Оригинал mockup сохранён без изменений. Снимок реализации получен в Chromium с реальными товарными фотографиями и данными API. Изображения в `docs/design/` предназначены для сравнения; frontend их не использует.

## Композиция

Порядок: двухстрочный header → Hero → общий поиск → шесть визуальных категорий → четыре отдельные карточки преимуществ → хиты → компактный подбор → салон → тёмный footer.

Hero, категории и баннеры используют прежние девять WEBP из предоставленного ZIP. Карточки и галерея по-прежнему используют только `Product.photos`.

Снимок рабочего каталога при ширине 1024 px:

| Блок | Верхняя граница, px | Высота, px |
| --- | ---: | ---: |
| Header | 0 | 93 |
| Hero | 93 | 277 |
| Поиск | 382 | 90 |
| Категории, включая заголовок и отступы | 472 | 230 |
| Преимущества | 706 | 74 |
| Хиты, включая заголовок | 802 | 245 |
| Подбор | 1065 | 142 |
| Салон | 1219 | 144 |
| Footer | 1377 | 161 |

В mockup хиты начинаются на 802 px, подбор — 1065 px, footer — 1377 px. Визуально сравнены header, кадрирование Hero, категории, карточки, расстояния и footer. Desktop масштабируется пропорционально до 1440 px; mobile использует отдельные правила.

В карточках — широкое фото примерно 1,9:1, badge снизу слева, компактное сердце с областью нажатия 44 px, название, цена и наличие. Размеры/цвет/механизм остаются в полной карточке товара. Наличие сохраняет исходный текст; цвет точки — только оформление.

## Данные и границы изменений

Шесть основных карточек — группы представления. Если API отдельно возвращает столы и стулья, внутри визуальной группы доступны ссылки на исходные значения `category`; новый объединённый фильтр не создаётся. Количество группы — сумма взаимно отдельных категорий API. Все исходные категории доступны в раскрытии «Все категории» и footer. Пустая подготовленная группа показывает «Пока нет товаров».

Footer получает категории через существующий `getCategories()`. `web/lib/navigation-categories.ts` использует React cache только в пределах серверного рендера; главная и layout повторно используют этот запрос. Межзапросный кэш, фоновый обновитель или новая фильтрация не добавляются. Footer с актуальными категориями рендерится сервером; фавориты сохраняют noindex.

SearchForm получил только варианты представления `default`, `inline`, `nav`; полный текст и файл передаются прежним обработчикам. Поисковые hooks, PhotoSearch, favorites storage, dimension/query mapper, cursor hooks, API client и API types не менялись. Python backend и Telegram-код не менялись.

Контакты берутся из существующей конфигурации. Адрес, телефон, график и социальные ссылки из mockup не копируются. Корзина, заказ звонка, юридические страницы и фиктивные ссылки не добавлялись. Нейтральная справка о доставке перенесена в раскрываемый пункт footer.

## Проверки

- ESLint: без ошибок.
- TypeScript: без ошибок.
- Unit: 45 тестов в 11 файлах, включая обе новые формы поиска.
- Playwright: 25 сценариев, включая отдельную проверку геометрии 1024 px и поиск из header.
- Проверены 360, 390, 768, 1024, 1280, 1440 px; horizontal overflow отсутствует.
- Production build: успешно.
- Рабочий API: четыре реальных фото хитов загрузились; компактная форма главной отправила фото + «диван», HTTP 200, один результат.

Автоматические функциональные E2E используют прежний тестовый API и fake PhotoSearch. Их товарные SVG являются фикстурами. Для визуального сравнения использован отдельно сохранённый снимок рабочего API выше.

## Известные различия

Фотографии предоставленного ZIP отличаются от фотографий внутри mockup; используются именно согласованные ZIP-ассеты. Товары, названия, цены, количество и наличие зависят от рабочего каталога. Незаданные контакты и отсутствующая корзина не имитируются. Высота текста при других данных может изменяться.

## Файлы текущего изменения


```text
docs/design/home-implemented-1024.png
docs/design/home-reference.png
docs/web.md
docs/web-redesign-v2.md
docs/web-reference-match.md
project_map.md
web/app/layout.tsx
web/app/page.tsx
web/components/home/Benefits.tsx
web/components/home/Categories.tsx
web/components/home/ContactCTA.tsx
web/components/home/HelpSection.tsx
web/components/home/Hero.tsx
web/components/layout/SiteFooter.tsx
web/components/layout/SiteHeader.tsx
web/components/products/ProductCard.tsx
web/components/products/products.css
web/components/ui/Icon.tsx
web/e2e/redesign.spec.ts
web/e2e/search.spec.ts
web/features/search/SearchForm.tsx
web/lib/category-assets.ts
web/lib/navigation-categories.ts
web/styles/base.css
web/styles/catalog.css
web/styles/home.css
web/styles/layout.css
web/styles/search.css
web/styles/tokens.css
web/tests/redesign-presentation.test.tsx
web/tests/reference-search.test.tsx
```
