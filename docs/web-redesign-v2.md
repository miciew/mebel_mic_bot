# Редизайн сайта «Миц Мебель», v2

Этот документ описывает первоначальный редизайн. Последующие исправления пропорций, групп категорий, карточек и footer, актуальные результаты тестов и сравнение с утверждённым mockup: [web-reference-match.md](web-reference-match.md).

Ветка: `chatgpt/web-redesign-v2`. Визуальная основа — предоставленный пользователем скриншот и архив `mic_mebel_web_assets.zip`. Изображения не генерировались, внешние stock-файлы не добавлялись.

## Что изменилось

Двухуровневый header и мобильное меню; Hero с текстом слева и интерьерным изображением справа; визуальные категории; четыре блока преимуществ; товарные карточки с заметной ценой; умный подбор и блок салона; тёмно-коричневый footer. Каталог, поиск, избранное и страница товара используют общий визуальный стиль. CSS разделён на tokens, базовые правила, layout, главную, каталог, поиск и товарные компоненты.

Поиск, фильтрация, размеры, сортировка, favorites storage, HTTP-клиент и курсоры не изменены. Chips удаляют выбранное условие через прежний URL mapper. Меню и фильтры используют dialog с возвратом/удержанием фокуса.

## Ассеты

Все файлы находятся в `web/public/images/`, URL начинается с `/images/`.

| Файл | Назначение | Размер |
| --- | --- | --- |
| hero-main.webp | Hero | 1600×1100 |
| category-bedroom.webp | Спальни | 900×700 |
| category-kitchen.webp | Кухни | 900×700 |
| category-sofa.webp | Диваны | 900×700 |
| category-wardrobe.webp | Шкафы | 900×700 |
| category-tables.webp | Столы и стулья | 900×700 |
| category-living.webp | Гостиные | 900×700 |
| selection-block.webp | Умный подбор | 1400×1000 |
| showroom-block.webp | Салон / контакты | 1400×1000 |

Готовые группы расположены первыми. Исходные API-категории и счётчики сохраняются; отдельно представленные столы и стулья не объединяются в новый фильтр. Если подготовленной группы нет в успешно полученном списке API, её визуальная карточка показывает «Пока нет товаров», без ссылки и фиктивного счётчика. Остальные категории используют нейтральное оформление. При ошибке загрузки списка не создаётся ложное впечатление, что все категории пусты.

Для Hero/категорий/подбора/салона используется оптимизируемый Next Image. Товарные карточки и галерея используют исключительно `Product.photos`, с прямой браузерной загрузкой без оптимизирующего прокси. До загрузки — skeleton; при отсутствии URL или реальной ошибке — нейтральный fallback. Состояние ошибки сбрасывается для нового URL. Поддержка видео в галерее сохранена. Ни таблица, ни товарные URL не переписываются.

## Контакты и доставка

Контакты читаются из существующих `SITE_*`. Телефон, адрес и график из макета не копировались. Отдельный `DeliveryInfo` с коммерческими условиями не создавался: только нейтральная подсказка о сведениях в карточке и обращении к менеджеру. Предоставленное изображение блока салона не сопровождается утверждениями о фактическом местоположении.

## Проверки и окружение

`npm.cmd run lint`, `npm.cmd run typecheck`, `npm.cmd test`, `npm.cmd run build`, `npm.cmd run test:e2e`.

E2E использует прежний настоящий FastAPI с тестовым каталогом и fake PhotoSearch. Товарные SVG в этом каталоге — существующие тестовые данные, а не изображения production. Главная использует настоящие ZIP-ассеты также в E2E.

Для одновременной работы с локальным dev-сервером тесты используют `WEB_OUTPUT_DIR=.next-e2e`. При необходимости отдельно выполнить production build в PowerShell:

```powershell
$env:WEB_OUTPUT_DIR = '.next-build'
npm.cmd run build
# Для просмотра этой сборки с той же переменной:
npm.cmd start -- --port 3200
```

Без переменной сохраняется обычный каталог `.next`. Выходные файлы исключены из Git и ESLint; проверка исходников не ослаблена.

Проверки охватывают 360, 390, 768, 1024, 1280 и 1440 px; загрузку всех WEBP, изображения товаров, fallback, меню, focus, фильтры, размеры, URL/chips, курсоры, избранное, поиск и фото с текстом. Скриншоты — в игнорируемом `web/test-results/`.

Ручная проверка рабочего API: 410 видимых товаров; одиночное фото MIC00161, галерея MIC00137, длинное название MIC00195, длинное описание MIC00410 и механизм MIC00102. Реальные Dropbox-фотографии загрузились; переключение галереи работает; ID-поиск показал товар. Результат размерного фильтра совпадает с ответом API, включая пустую выдачу. Фото + текст «диван» вернуло HTTP 200 и один товар. В текущем каталоге нет пустых фото и null-цен — эти случаи проверяются фикстурами.

Внешние Dropbox-файлы зависят от сети и прав доступа. E2E не оценивает качество модели визуального поиска. Новых зависимостей не добавлено.

## Список файлов

Итог проверок: ESLint и TypeScript — без ошибок; 43 unit-теста в 10 файлах и 23 E2E-сценария — проходят; production build успешно завершён. SHA-256 всех девяти изображений совпадает с исходными файлами ZIP. Python-код, API-контракты и функциональные hooks остались без изменений.

```text
.gitignore
docs/web.md
docs/web-redesign-v2.md
project_map.md
web/app/catalog/[id]/loading.tsx
web/app/catalog/page.tsx
web/app/favorites/page.tsx
web/app/globals.css
web/app/layout.tsx
web/app/page.tsx
web/components/home/Benefits.tsx
web/components/home/Categories.tsx
web/components/home/ContactCTA.tsx
web/components/home/HelpSection.tsx
web/components/home/Hero.tsx
web/components/home/Hits.tsx
web/components/layout/Brand.tsx
web/components/layout/FavoritesLink.tsx
web/components/layout/MobileMenu.tsx
web/components/layout/PrimaryNavigation.tsx
web/components/layout/SiteFooter.tsx
web/components/layout/SiteHeader.tsx
web/components/products/ProductCard.tsx
web/components/products/ProductDetails.tsx
web/components/products/ProductGallery.tsx
web/components/products/ProductImage.tsx
web/components/products/products.css
web/components/ui/Drawer.tsx
web/components/ui/EmptyState.tsx
web/components/ui/Icon.tsx
web/e2e/catalog.spec.ts
web/e2e/redesign.spec.ts
web/e2e/responsive.spec.ts
web/e2e/search.spec.ts
web/eslint.config.mjs
web/features/catalog/ActiveFilters.tsx
web/features/catalog/CatalogView.tsx
web/features/catalog/FilterPanel.tsx
web/features/favorites/FavoriteButton.tsx
web/features/search/ClarificationPanel.tsx
web/features/search/PhotoUpload.tsx
web/features/search/SearchForm.tsx
web/lib/category-assets.ts
web/lib/format.ts
web/next.config.ts
web/playwright.config.ts
web/public/images/category-bedroom.webp
web/public/images/category-kitchen.webp
web/public/images/category-living.webp
web/public/images/category-sofa.webp
web/public/images/category-tables.webp
web/public/images/category-wardrobe.webp
web/public/images/hero-main.webp
web/public/images/selection-block.webp
web/public/images/showroom-block.webp
web/public/product-placeholder.svg
web/styles/base.css
web/styles/catalog.css
web/styles/home.css
web/styles/layout.css
web/styles/search.css
web/styles/tokens.css
web/tests/redesign-images.test.tsx
web/tests/redesign-presentation.test.tsx
web/tsconfig.json
```
