# MebelMicBot — карта кода для разработки сайта

Проверено по исходникам: 23 октября 2026 года. Пути указаны относительно корня репозитория.

## 1. Назначение и работа с ChatGPT

Документ помогает ориентироваться в существующем Python-коде мебельного Telegram-бота, чтобы разработать сайт с тем же каталогом, поиском и правилами карточек.

Перед изменениями прочитать [AGENTS.md](AGENTS.md): конкретное решение согласовывается с пользователем до изменения кода. Карта не заменяет исходники. При расхождении описания с кодом опираться на код и обновить карту.

Если у ChatGPT нет доступа к репозиторию, передавать эту карту вместе с исходниками соответствующего раздела. Одного списка файлов недостаточно для реализации. Не передавать `.env`, ключи сервисного аккаунта, токены, рабочие базы и журналы. Содержимое `.env.example` также проверять перед передачей.

Порядок чтения для начала разработки сайта:

1. [README.md](README.md), [requirements.txt](requirements.txt), [main.py](main.py) — возможности, зависимости, сборка приложения.
2. [services/catalog.py](services/catalog.py), [services/catalog_snapshot.py](services/catalog_snapshot.py) — получение и восстановление данных.
3. [services/unified_search.py](services/unified_search.py), [services/query_parser.py](services/query_parser.py), [services/search.py](services/search.py) — запросы и фильтрация.
4. [services/card_settings.py](services/card_settings.py), [services/formatter.py](services/formatter.py) — состав карточек и закрытые поля.
5. [handlers/unified_search.py](handlers/unified_search.py), [handlers/dialog.py](handlers/dialog.py), [tests/test_unified_search.py](tests/test_unified_search.py) — существующие сценарии взаимодействия.

## 2. Текущее состояние проекта

- Python-приложение на aiogram 3, точка запуска `main.py`, получение сообщений через Telegram polling.
- Google Sheets содержит каталог, вопросы подбора и настройки. Dropbox хранит медиа товаров.
- Есть единый поиск по описанию, модели, ID, характеристикам и фотографии; поддерживаются пошаговый подбор и уточнения.
- Есть карточки, подробный просмотр, галерея в Telegram и переход в WhatsApp менеджера.
- Администратор может добавлять и редактировать товары, дополнять медиа и публиковать товары в каналы.
- Используются pandas, SQLite, OpenRouter через OpenAI SDK, DINOv2 через Transformers/PyTorch. Версии зависимостей — в `requirements.txt`.

В `api/` — HTTP API: каталог с курсором, товар по ID, категории, фильтры с размерами, текстовый и фотопоиск, health. В `web/` — Next.js App Router/React/TypeScript: главная, каталог, товар, избранное, общий поиск и фото с текстом. Веб-сессии и веб-администрирование не реализованы. Контракты — [docs/api.md](docs/api.md), запуск frontend — [docs/web.md](docs/web.md).

## 3. Структура без служебных каталогов

```text
MebelMicBot/
├── AGENTS.md                правила работы с проектом
├── README.md                возможности и настройка
├── requirements.txt         зависимости Python
├── config.py                конфигурация, переменные окружения, права
├── main.py                  сборка сервисов, Telegram-роутеры, фоновые задачи
├── api/                     отдельный HTTP-адаптер существующих сервисов
├── web/                     Next.js frontend, тесты и конфигурация сборки
├── requirements-api.txt     дополнительные зависимости HTTP-приложения
├── requirements-api-tests.txt зависимости проверок API
├── handlers/                обработчики Telegram
├── keyboards/               кнопки и навигация Telegram
├── services/                каталог, поиск, медиа, запись товаров, публикации
├── tests/                   модульные проверки и сценарии с подменой API
├── docs/                    документация вопросов, товаров и публикаций
├── data/                    копии данных, фотоиндекс, журналы операций
├── logs/                    журналы работы
├── test_catalog.py          отдельный вспомогательный файл проверки каталога
├── TODO.md                  заметки о будущих изменениях
└── project_map.md           эта карта
```

В карту не включены `.venv/`, `venv/`, `.idea/`, `.git/`, `__pycache__/`, архивы и сторонние библиотеки. `utils/` на момент проверки пуст.

## 4. Источники данных и модель товара

### Каталог и настройки

| Файл | Что делает | Для сайта |
| --- | --- | --- |
| `config.py` | URL таблиц, настройки API, пути к данным и права | Конфигурация серверной части; секреты не включать в браузерную сборку |
| `services/catalog.py` | `get_catalog()`, `get_questions()`, `reload_catalog_async()`, `catalog_refresh_loop()` | Источник DataFrame каталога и вопросов |
| `services/catalog.py` | `_normalize()` очищает строки, нормализует цвета, цену и приоритет, отбирает разрешённые товары | Сохранить общие правила подготовки данных |
| `services/catalog_snapshot.py` | `save_snapshot()` / `load_snapshot()`: атомарная копия пары листов, проверка источника и версии | Работа по последним успешным данным при сбое Sheets |
| `services/card_settings.py` | `get_card_settings()`, `get_search_limit()`, чтение листа «Данные» | Состав карточек и лимит подбора |
| `services/publication_sheets.py` | `PublicationSheets`: авторизованный доступ к Sheets | Базовый адаптер настроек, публикаций и записи товаров |
| `services/product_sheets.py` | `ProductSheets`: операции над товаром по ID | Основа для будущего веб-администрирования |

Каталог и вопросы в `catalog.py` читаются по CSV URL. Запись товаров и чтение настроек используют авторизованный Sheets API через сервисный аккаунт. Успешное чтение CSV не гарантирует доступность настроек карточек.

Загрузка листа повторяется до трёх раз в пределах общего тайм-аута. Кэш заменяется после успешной подготовки обоих листов. При ошибке сохраняются прежние данные; при холодном запуске доступна копия `data/catalog_snapshot.json`. Без копии и успешной загрузки каталог может быть пуст.

В `main.py` периодическое обновление запускается раз в 150 секунд. После восстановления локальной копии первое сетевое обновление выполняется в фоне. `get_catalog()` без кэша может начать синхронную загрузку: для HTTP-сервера нужно отдельно организовать инициализацию и вынести блокирующие операции из event loop.

### Поля товара

Сервисы используют словари с именами колонок Sheets. Веб-адаптер должен явно сопоставить их с публичной моделью ответа.

| Поле | Смысл / правило |
| --- | --- |
| `ID` | Строковый артикул: сохранять ведущие нули, не превращать в число |
| `Название` | Название модели или варианта |
| `Категория`, `Подкатегория` | Вид мебели и разновидность |
| `Цена` | Розничная цена в рублях; после нормализации числовая, возможны пропуски |
| `Цвет`, `Материал`, `Механизм` | Характеристики для карточек и фильтров |
| `Размер` | Строка составных размеров; разбор в `services/dimensions.py` |
| `Наличие`, `Сроки доставки` | Наличие и условия получения |
| `Производитель`, `Фабрика`, `Комната`, `Стиль`, `Описание` | Дополнительные сведения |
| `Фото` | Фото и видео: отдельная ссылка на каждой строке, порядок важен |
| `Показывать` | При наличии колонки существующий отбор разрешает значение `Да` |
| `Приоритет`, `Хит продаж` | Служебные признаки; приоритет участвует в сортировке |
| `Опт цена`, `Публиковать в канал` | Внутренние поля, не выдавать публичному клиенту |

Отдельные сервисы поддерживают дополнительные колонки `search_*`; не считать их обязательной публичной моделью. Проверять фактические заголовки и код, не привязываться к номеру столбца.

### Вопросы подбора

Лист `questions`: обязательные колонки `category`, `field`, `question`, `order`; дополнительные — `sub_category`, `column`, `buttons`. Правила находятся в [docs/questions.md](docs/questions.md) и `services/search.py::get_next_question()`.

Пустая категория или `*` означает общий вопрос. Заполненные условия пропускаются; текст, порядок и варианты берутся из таблицы и оставшихся товаров. Эти данные можно использовать для веб-мастера подбора.

## 5. Навигация по функционалу

### Общий поиск и диалог

| Файл | Основные элементы и роль |
| --- | --- |
| [handlers/menu.py](handlers/menu.py), [handlers/start.py](handlers/start.py) | Вход, меню, информационные разделы |
| [handlers/unified_search.py](handlers/unified_search.py) | `begin_search()`, `handle_text()`, `present_results()`: координация поиска, уточнений и вывода |
| [handlers/dialog.py](handlers/dialog.py) | Пошаговый диалог, вопросы, карточки, подробности, перелистывание и callback-кнопки |
| [services/unified_search.py](services/unified_search.py) | `SearchRequest`, `SearchResult`, `parse_search_request()`, `candidate_catalog()`, `execute_search()`, `visible_catalog()` |
| [services/query_parser.py](services/query_parser.py) | `parse_query()`: извлечение характеристик, локальные правила и LLM |
| [services/search.py](services/search.py) | `filter_products()`, `sort_products()`, `get_next_question()`; отдельный путь `search()` с кэшем и возможным LLM-ранжированием |
| [services/id_search.py](services/id_search.py) | Точное сопоставление ID, ненайденные и неоднозначные артикулы |
| [services/name_search.py](services/name_search.py) | Нормализация и поиск названий, сопоставление фабрики |
| [services/dimensions.py](services/dimensions.py) | Размеры, единицы, диапазоны, стороны угловой мебели и уточнения |
| [services/colors.py](services/colors.py), [services/mechanisms.py](services/mechanisms.py), [services/dictionaries.py](services/dictionaries.py) | Цвета, механизмы, синонимы характеристик |
| [services/conversation.py](services/conversation.py) | `SESSIONS`, `create_session()`, `update_query()`, история вопросов, результаты, ревизия поиска |
| [services/llm.py](services/llm.py) | `ask_llm()`: синхронный OpenRouter-клиент с переходом между настроенными моделями |
| [services/cache.py](services/cache.py), [services/logger.py](services/logger.py) | Кэш поисковой выдачи и журналирование |

`handlers/unified_search.py` зависит от Telegram `Message`, user ID и других обработчиков. Для сайта использовать его как описание сценариев; разбор и отбор товаров брать из сервисов.

Не путать `unified_search.py::execute_search()` и `search.py::search()`: это разные пути выполнения. Второй дополнительно содержит кэш и возможность LLM-ранжирования. При реализации веб-поиска явно выбрать поведение, не переключаться между ними незаметно.

Вспомогательные входы: `services/question_engine.py` делегирует выбор вопросов в `get_next_question()`, `services/questions.py` экспортирует источник вопросов, `services/dialog_manager.py` содержит отдельный синхронный сценарий. `services/indexer.py` — словарный текстовый индекс, не фотоиндекс DINOv2. Наличие файла не означает его использование в текущем маршруте: проверять импорты и тесты.

### Фотоиск и медиа

| Файл | Роль |
| --- | --- |
| [handlers/photo_search.py](handlers/photo_search.py) | Приём Telegram-фото/документа, ограничения, подпись и поисковая сессия |
| [services/photo_search.py](services/photo_search.py) | `PhotoSearch.from_config()`, `start()`, `search(data, params=...)`, `status()`, `request_sync()`, `close()` |
| [services/photo_index.py](services/photo_index.py) | SQLite-индекс векторов, связь медиа с ID, сравнение и объединение результатов по товару |
| [services/photo_worker.py](services/photo_worker.py) | Модель DINOv2, проверка изображений, вычисление векторов в отдельном процессе |
| [services/product_media.py](services/product_media.py) | Проверки медиа и работа с видео |
| [services/publication_media.py](services/publication_media.py) | Подготовка ссылок, скачивание файлов, разбиение текста для Telegram |
| [services/product_detail_media.py](services/product_detail_media.py) | Отправка галереи в Telegram |
| [services/dropbox_storage.py](services/dropbox_storage.py) | `DropboxStorage`: загрузка файлов и получение ссылок при изменении товаров |

Фотоиск принимает байты изображения и параметры, поэтому его вычислительную часть можно подключить к HTTP-загрузке. Обязательные фильтры применяются до сравнения и вычисления итогового порога. У одного товара может быть несколько фото; выдача объединяется по ID.

Нужен запуск фоновых задач и корректный `close()`: не создавать сервис на каждый HTTP-запрос. Предусмотреть состояния `PhotoIndexNotReady`, `PhotoSearchBusy`, `PhotoSearchUnavailable`, очередь и ограничения файлов. Настройки `PHOTO_SEARCH_*` находятся в `config.py`, объяснения — в README.

### Карточки и связь с менеджером

| Файл / функция | Роль |
| --- | --- |
| `services/formatter.py::format_product()` | Краткая карточка: текст с HTML-разметкой для Telegram |
| `services/formatter.py::format_product_details()` | Подробная карточка с независимым набором полей |
| `services/formatter.py::format_search_summary()` | Текстовое описание применённых условий |
| `services/card_settings.py::CardSettings` | Списки полей `summary`, `details`, `admin`, лимит |
| `handlers/dialog.py::product_whatsapp_url()` | Ссылка `wa.me` с артикулом и сведениями о товаре |
| `keyboards/main_menu.py`, `keyboards/dynamic.py` | Доступные действия и навигация Telegram |
| `services/text_delivery.py` | Доставка длинных сообщений Telegram |

Сайту нужны собственные компоненты и публичная модель товара. Telegram-текст не является готовой веб-страницей; MarkdownV2 не переносится в веб-интерфейс. Правила выбора и закрытия полей из `formatter.py` сохранить в серверном сериализаторе.

Администратор сейчас определяется через Telegram ID и `config.is_admin()`. Для веб-админки нужна отдельная серверная авторизация; переданный браузером `viewer_id` не даёт прав.

Текущее «Оформить заказ» открывает WhatsApp: пользователь сам отправляет сообщение менеджеру. Корзина, платёжный процесс, заказ в базе и личный кабинет покупателя в проверенном коде не реализованы.

### Администрирование и публикации

| Область | Файлы |
| --- | --- |
| Добавление товара | `handlers/add_product.py`, `services/product_creation.py`, `services/product_parser.py`, `services/product_duplicates.py`, `services/product_drafts.py` |
| Редактирование | `handlers/edit_product.py`, `services/product_editing.py`, `services/product_edit.py`, `services/product_edit_drafts.py` |
| Дополнение медиа / главное фото | `handlers/add_media.py`, `services/media_addition.py`, `services/media_drafts.py` |
| Запись в Sheets | `services/product_sheets.py`, базовый `services/publication_sheets.py` |
| Публикация в каналы | `handlers/publications.py`, `services/channel_publisher.py`, `services/publication_store.py`, `services/publication_media.py` |
| Ошибки операций | `services/product_errors.py` |

Для веб-админки использовать сервисы операций и их журналы, а не копировать низкоуровневую запись ячеек. Новый товар занимает свободную строку с готовым уникальным ID; ID не генерируется произвольно. Разрешённые поля ограничены, формулы и служебные статусы защищены. Повторные попытки учитывают незавершённые операции и неопределённый результат внешнего запроса.

Первичная наценка находится в `product_parser.py::apply_markup()`. При редактировании `Цена` — уже конечная розничная цена, `Опт цена` меняется отдельно; повторно применять наценку нельзя.

Подробнее: [docs/add_product.md](docs/add_product.md), [docs/publications.md](docs/publications.md), README. При расхождении описаний сверяться с сервисами и тестами.

## 6. Потоки выполнения и контракт поиска

```text
Текст / модель / артикулы
  → handlers/menu.py или handlers/dialog.py
  → handlers/unified_search.py
  → services/unified_search.py::parse_search_request()
  → уточнение неоднозначностей / дополнение условий сессии
  → candidate_catalog() / execute_search()
  → handlers/dialog.py::send_product()
  → services/formatter.py + Telegram-клавиатура

Фото + необязательная подпись
  → handlers/photo_search.py → разбор условий подписи
  → PhotoSearch.search(байты, params=условия)
  → кандидаты → фотоиндекс → обычные карточки

Google Sheets
  → services/catalog.py → кэш каталога и вопросов
  → data/catalog_snapshot.json
  → уведомление фотоиска об изменении каталога
```

- `parse_search_request(catalog, text, allow_llm=True)` возвращает `SearchRequest`: `params`, `issues`, `ambiguous_name`.
- `candidate_catalog(catalog, params)` возвращает DataFrame после обязательных фильтров, до лимита выдачи.
- `execute_search(catalog, params)` возвращает `SearchResult`: `products`, `missing`, `ambiguous`.
- `issues` и `ambiguous_name` должен обработать вызывающий слой: сначала уточнить, затем искать. `execute_search()` сам диалог не ведёт.
- `products` содержит внутренние словари строк каталога, а не безопасные готовые ответы API.

Пример структуры условий, не полный перечень:

```json
{
  "category": "кухня",
  "name": "анна",
  "color": "белый",
  "max_price": 150000,
  "min_length_cm": 200,
  "max_length_cm": 250
}
```

Другие ключи: `ids`, `factory`, `sub_category`, `material`, `mechanism`, `style`, `room`, `min_price`; размеры `length_cm`, `width_cm`, `height_cm`, `depth_cm` и границы `min_*` / `max_*`. У угловой мебели есть метаданные сторон: не отбрасывать их при переносе логики.

Цены — в рублях, нормализованные размеры — в сантиметрах. Одиночный ключ размера без диапазона в текущем подборе может означать верхнюю границу, а не точное равенство. Семантику угловых размеров сверять с `dimensions.py` и тестами.

Компактная пара диапазонов «кухня размер 1.5-2 на 4-4.5 метра» разбирается в `services/dimensions.py` до обычных составных размеров. Неназванные стороны сортируются по верхней, затем нижней границе: больший диапазон — длина (400–450 см), меньший — ширина (150–200 см). Общая единица в конце относится к обоим диапазонам, явные названия осей имеют приоритет. Существующий `normalize_corner_query()` определяет угловую форму, а общий поиск применяет включительные границы. Исправление неверного диапазона сохраняет вторую сторону и остальные условия.

## 7. Сценарии для сайта

| Запрос / действие | Поведение существующего поиска |
| --- | --- |
| `диван` | Подбор категории и дальнейшие вопросы из `questions` |
| `белый диван до 60000` | Совместное применение категории, цвета и бюджета |
| `кухня Анна от 2 до 2,5 метров белая` | Модель, категория, цвет, длина 200–250 см |
| `MIC00069, MIC00070` | Точное сопоставление строковых ID без учёта регистра; порядок сохраняется, ошибки отдельно |
| Фото с подписью `белая кухня до 80000` | Визуальное сходство среди товаров с обязательными характеристиками |
| После выдачи: `до 80000`, затем `лучше серая` | Изменение указанных условий, сохранение остальных |
| Новая модель, категория, список ID или фото | Новый соответствующий поиск, без случайного переноса старых ограничений |
| Невозможное сочетание условий | Пустая выдача; обязательные фильтры не снимаются автоматически |
| Неоднозначная модель / размер | Уточнение перед выдачей |
| «Новый поиск» | Очистка условий и прежних результатов |

Для подбора только по характеристикам применяется `get_search_limit()`. В `execute_search()` выдача по модели и ID этим лимитом не обрезается. Фотоиск имеет собственные пороги. Пагинация полного веб-каталога — отдельная задача: ограниченный подбор не представляет весь каталог.

Состояние бота — словарь `services/conversation.py::SESSIONS` в памяти процесса, ключ — Telegram user ID. Сайту нужны собственная идентификация сессии и решение о хранении состояния. Несколько процессов автоматически не разделяют глобальные сессии и кэши.

## 8. HTTP API для сайта и дальнейшие задачи

FastAPI использует существующие сервисы без изменения исходников бота. Frontend работает отдельным процессом Next.js. Установка — [docs/api.md](docs/api.md), [docs/web.md](docs/web.md). API запускается с одним worker из-за фотоиндекса и DINOv2.

```text
Next.js frontend (web/)
  → api/app.py: FastAPI, lifespan, CORS, безопасные ошибки и журнал запросов
  → api/products.py, api/filters.py, api/search.py
  → services/catalog.py, unified_search.py, id_search.py и нормализация
  → Google Sheets / локальная копия

Telegram-бот продолжает использовать handlers/ и keyboards/.
```

| Модуль API | Назначение |
| --- | --- |
| `api/app.py` | `create_app()`, ASGI `app`, health и подключение роутеров |
| `api/settings.py` | Настройки `API_*`; origins и пределы нагрузки |
| `api/catalog.py` | Подготовленный каталог, один фоновый обновитель, защита от синхронной загрузки из запроса |
| `api/schemas.py`, `api/serializers.py` | Явный Product, JSON без NaN и внутренних колонок, запрет полей из `CardSettings.admin` |
| `api/products.py`, `api/cursors.py` | Полный каталог без лимита подбора, подписанный курсор, точный ID |
| `api/filters.py` | Категории и значения фильтров со счётчиками через общий отбор |
| `api/search.py` | Общие parser/execute, структурированные уточнения, ограниченный пул LLM-поисков |
| `api/errors.py` | Ошибки без upstream-сообщений и внутренних путей |
| `api/dimensions.py` | Числовые HTTP-размеры через общий parser и corner normalization |
| `api/search_context.py` | Уточнения текстового и фотопоиска, явный выбор модели/категории |
| `api/photo_search.py`, `api/photo_runtime.py` | Multipart фото + q, singleton PhotoSearch, отдельная копия индекса API |
| `api/upload_limits.py` | Ограничение multipart до записи парсером |

Маршруты: `GET /api/health`, `/api/products`, `/api/products/{product_id}`, `/api/categories`, `/api/filters`, `/api/search?q=...`, `POST /api/photo-search`. В каталоге используются `limit`, `cursor`, `next_cursor`, `has_more`; `page/pages` отсутствуют. После `CURSOR_EXPIRED` frontend один раз начинает загрузку заново. Поиск сохраняет лимит `execute_search()`, полный каталог использует `candidate_catalog()`.

Навигация frontend: `web/app/` — страницы и SEO; `web/components/` — оформление и карточки; `web/features/catalog/` — URL/фильтры/infinite scroll; `web/features/search/` — текст, фото, preview и уточнения; `web/features/favorites/` — localStorage только с ID; `web/lib/api/` — единый HTTP-клиент; `web/types/api.ts` — публичные типы. Поисковых parser на TypeScript нет.

Редизайн v2: `web/styles/` — CSS tokens и стили разделов, `web/public/images/` — девять предоставленных WEBP, `web/lib/category-assets.ts` — только сопоставление изображений и названий для представления категорий. `Product.photos` остаётся единственным источником товарных фото. Навигация и адаптивный dialog находятся в `web/components/layout/` и `web/components/ui/Drawer.tsx`. Подробности и перечень файлов — [docs/web-redesign-v2.md](docs/web-redesign-v2.md). Backend и функциональная логика при редизайне не меняются.

Уточнение по утверждённому mockup: [docs/web-reference-match.md](docs/web-reference-match.md), исходник и снимок реализации — `docs/design/`. `web/lib/navigation-categories.ts` повторно использует запрос категорий в пределах одного серверного рендера для главной и footer. В `SearchForm` есть только варианты оформления `default`, `inline`, `nav`; обработчики поиска общие. Шесть основных визуальных групп не создают объединённых фильтров API.

| Задача сайта | Что использовать | Что добавить |
| --- | --- | --- |
| Каталог, категории, фильтры | `/api/products`, `/api/categories`, `/api/filters`, `web/features/catalog/` | Дальнейшее развитие UX |
| Свободный текстовый поиск | `/api/search`, `web/features/search/` | Полноценную веб-сессию при необходимости |
| Пошаговый подбор | `get_next_question()`, `conversation.py`, `docs/questions.md` | Веб-сессия, формы и навигация |
| Страница товара | `/api/products/{product_id}`, `web/app/catalog/[id]/` | Дальнейшее развитие представления |
| Галерея | `web/components/products/ProductGallery.tsx`, поле `photos` API | Проверка реальных ссылок при развёртывании |
| Фотоиск | `/api/photo-search`, общий `PhotoSearch`, `web/features/search/` | Мониторинг ресурсов и качества индекса |
| Менеджер | `web/lib/site-config.ts`, `ProductDetails.tsx` | Подтверждённые публичные контакты в environment |
| Администрирование | Сервисы товаров, медиа, черновиков | Веб-авторизация, формы и API |
| Доставка / оплата / контакты | `handlers/menu.py`, настройки, README | Страницы с согласованным содержимым |

Границы переиспользования:

1. **Публичные данные.** Использовать готовый серверный сериализатор `api/serializers.py`. Он выдаёт фиксированную схему без внутренних колонок, закрывает поля из списка администратора и преобразует отсутствующие числовые значения в JSON `null`. Не отдавать целиком `product`, DataFrame или файл snapshot в браузер.
2. **Состояние.** API возвращает структурированные товары, условия, вопросы и ошибки. Не подменять HTTP-запрос объектом Telegram `Message`. Учитывать ревизию запроса: медленный фотоиск не должен перезаписывать новую выдачу.
3. **Зависимости.** `services/` не полностью изолирован: например, поиск цвета обращается к глобальному `get_catalog()`. Перед выделением общей библиотеки проверить импорты.
4. **Жизненный цикл.** `api/app.py` создаёт каталог, один обновитель и singleton PhotoSearch с отдельным SQLite-индексом API. LLM — в ограниченном пуле потоков. Не добавлять вторую задачу обновления, polling или импорт `main.py`.
5. **Совместная работа.** Бот и API работают в разных процессах; кэши не общие, задержка обновления допустима. API только читает товары. Будущую запись согласовывать отдельно. Индексы фото физически разделены; при первом запуске API копирует существующие векторы через SQLite backup.
6. **Медиа и доступ.** Браузер получает подходящие публичные ссылки без токенов Dropbox/Sheets. Проверить реальные ссылки в `<img>` / `<video>`: отправка файла в Telegram не подтверждает работу веб-галереи.

Frontend первого этапа реализован в `web/`. Следующие этапы: развёртывание с подтверждёнными контактами, веб-сессии и административные операции — по отдельному согласованию.

## 9. Настройки и постоянные данные

Имена настроек, без значений секретов:

- `BOT_TOKEN`, `ADMIN_IDS`, `MANAGER_PHONE` — Telegram, права, менеджер.
- `DOC_SHEETS_ID`, `DOC_SHEETS_URL`, `QUESTIONS_SHEETS_URL`, `GOOGLE_SERVICE_ACCOUNT_FILE`, `PUBLICATION_DATA_SHEET` — Sheets. Часть значений формируется в `config.py`, не все задаются напрямую в `.env`.
- `OPENROUTER_API_KEY`, `MODELS` — текстовый AI.
- `DROPBOX_APP_KEY`, `DROPBOX_APP_SECRET`, `DROPBOX_REFRESH_TOKEN`, `DROPBOX_ACCESS_TOKEN` — медиа.
- `PRODUCT_DRAFTS_DB_PATH`, `PUBLICATION_DB_PATH` — журналы операций.
- `PHOTO_SEARCH_DB_PATH`, `PHOTO_SEARCH_MODEL_CACHE`, остальные `PHOTO_SEARCH_*` — индекс, модель, очередь.

Постоянные данные: `data/catalog_snapshot.json`, `data/photo_search.db`, `data/models/`, `data/product_drafts.db`, журнал публикаций по настроенному пути. Пути зависят от конфигурации. Данные сохранять на постоянном диске при развёртывании и не включать в публичную сборку сайта.

## 10. Проверки и документация

| Изменение | Проверки в `tests/` |
| --- | --- |
| HTTP API, курсор, публичные поля, lifecycle | `test_api.py`, `test_api_serializers.py`, `test_api_lifespan.py`, `test_api_dimensions.py`, `test_api_photo_search.py` |
| Frontend и браузерные сценарии | `web/tests/`, `web/e2e/`; запуск — `docs/web.md` |
| Общий поиск / уточнения | `test_unified_search.py`, `test_customer_behavior_audit.py`, `test_no_results_dialog.py`, `test_product_callbacks.py` |
| Каталог / восстановление | `test_catalog_refresh.py`, `test_catalog_snapshot.py`, `test_catalog_colors.py` |
| Модель / ID / лимит | `test_name_search.py`, `test_id_search.py`, `test_search_limit.py` |
| Размеры | `test_dimensions.py`, `test_dimension_ranges.py`, `test_corner_dimensions.py`, `test_corner_pairs.py`, `test_side_inference.py` |
| Характеристики / вопросы | `test_color_normalization.py`, `test_any_color.py`, `test_mechanisms.py`, `test_price_parser.py`, `test_sheet_questions.py`, `test_auto_subcategory.py`, `test_kitchen_sofa_shape.py` |
| Карточки / закрытые поля / медиа | `test_card_settings.py`, `test_wholesale_visibility.py`, `test_product_detail_media.py`, `test_text_delivery.py` |
| Фотоиск | `test_photo_search.py` |
| Административные операции | `test_add_product.py`, `test_edit_product.py`, `test_add_media.py`, `test_product_errors.py`, `test_publications.py` |

Используется `unittest`. Примеры из корня, с Python выбранного окружения:

```powershell
python -X utf8 -m unittest discover -s tests -p test_unified_search.py -b -q
python -X utf8 -m unittest discover -s tests -p 'test_catalog*.py' -b -q
python -X utf8 -m unittest discover -s tests -p 'test_*.py' -b -q
```

`tests/run_customer_audit.py` также сохраняет отчёты в `docs/customer_behavior_audit_*`; запуск изменяет эти артефакты. Старые отчёты не подтверждают текущее состояние тестов. Изменение только карты не требует запуска бота или внешних API.

HTTP-тесты проверяют публичную схему, закрытые поля, строковые ID, курсор бесконечного скролла и жизненный цикл. При добавлении веб-сессий понадобятся проверки их изоляции. Telegram-тесты сами по себе не проверяют сайт.

Дополнительное чтение: [docs/questions.md](docs/questions.md), [docs/add_product.md](docs/add_product.md), [docs/publications.md](docs/publications.md), [docs/customer_behavior_audit.md](docs/customer_behavior_audit.md).

## 11. Пример задания ChatGPT на следующий этап

> Прочитай `AGENTS.md`, `project_map.md`, `docs/api.md` и `docs/web.md`, затем существующие `web/`, `api/`, общие сервисы и тесты. Предложи следующую доработку сайта с сохранением единой логики поиска и поведения бота. Сначала согласуй конкретные изменения. Не меняй код до согласования.

При развитии сайта обновлять карту реальными путями API, компонентов, страниц, сборки и развёртывания. Не включать окружения, секреты и сторонние библиотеки.
