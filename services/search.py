

import re

import pandas as pd

from services.cache import get_cache, set_cache
from services.logger import log_search
from services.llm import ask_llm
from collections import Counter
from services.catalog import get_catalog, get_questions
from services.query_parser import  extract_dimensions
from services.mechanisms import ANY_MECHANISM, normalize_mechanism, mechanism_matches
from services.colors import ANY_COLOR, normalize_colors, normalize_color_filter
from services.card_settings import get_search_limit
from services.name_search import factory_matches, normalize_name
from services.search_sorting import rank_search_products, sort_search_products, SORT_OPTIONS


def _has_excluded_model(value, excluded_models):
    actual = f" {normalize_name(value)} "
    return any(f" {normalize_name(model)} " in actual for model in excluded_models)


def apply_named_filters(frame, params):
    if params.get("exclude_models"):
        if "Название" not in frame.columns:
            return frame.iloc[:0]
        frame = frame.loc[~frame["Название"].apply(
            lambda value: _has_excluded_model(value, params["exclude_models"])
        )]
    if params.get("factory"):
        frame = frame.loc[[factory_matches(product, params["factory"]) for product in frame.to_dict("records")]]
    for key, column in (("style", "Стиль"), ("room", "Комната")):
        if params.get(key):
            if column not in frame.columns:
                return frame.iloc[:0]
            frame = frame.loc[frame[column].astype(str).map(normalize_name) == normalize_name(params[key])]
    return frame

# def get_buttons_from_catalog(df, column, limit=8):
#     """
#     Строит кнопки из текущей выборки каталога.
#     Разделяет значения через запятую.
#     'Серый, Светло-серый'  — это 2 значения цвета товара, а не одно отдельных цвета [Серый, Светло-серый].
#     """
#
#     if column not in df.columns:
#         return []
#
#     values = []
#
#     for value in df[column]:
#
#         if value is None:
#             continue
#
#         for item in str(value).split(","):
#
#             item = item.strip()
#
#             if item:
#                 values.append(item)
#
#     counter = Counter(values)
#
#     return [
#         value
#         for value, _ in counter.most_common(limit)
#     ]


from services.catalog import (
    get_catalog,
    get_questions,
)


def get_buttons_from_catalog(df, column, limit=6):

    """
    Строит кнопки из текущей выборки каталога.
    Не разделяет значения через запятую.
    'Серый, Светло-серый' — — это одно значение цвета товара, а не два отдельных цвета.
    """


    if column not in df.columns:
        return []

    values = []

    for value in df[column]:
        value = normalize_colors(value) if column in ("Цвет", "search_color") else str(value).strip()

        if value:
            values.append(value)

    counter = Counter(values)

    return [
        value
        for value, _ in counter.most_common(limit)
    ]


def auto_select_subcategory(query, filtered_catalog):
    """Выбираем единственный известный тип из уже подходящих товаров."""
    if not query.get("category") or query.get("sub_category") or query.get("subcategory"):
        return False
    if filtered_catalog is None or filtered_catalog.empty:
        return False
    column = next((name for name in ("Подкатегория", "search_subcategory") if name in filtered_catalog.columns), None)
    if column is None:
        return False
    selected = None
    for value in filtered_catalog[column]:
        label = str(value).strip()
        if not label or label.casefold() in ("nan", "none", "null", "<na>"):
            return False
        if selected is None:
            selected = label
        elif not _subcategory_match(label, selected):
            return False
    query["sub_category"] = selected.lower().replace("ё", "е")
    query.pop("inferred_subcategory", None)
    return True


def get_next_question(query):

    print("🔎 get_next_question:", query)

    category = query.get("category")

    # ======================================================
    # 2. Загружаем вопросы из Google Sheets
    # ======================================================

    questions = get_questions()
    catalog = get_catalog()

    if questions is None or questions.empty:

        print("⚠️ Таблица вопросов пустая")

        return None

    # ======================================================
    # 3. Проверяем необходимые колонки
    # ======================================================

    required_columns = [
        "category",
        "field",
        "question",
        "order"
    ]

    questions = questions.copy()
    # sub_category необязательна для обратной совместимости.
    if "sub_category" not in questions.columns:
        questions["sub_category"] = ""

    for column in required_columns:

        if column not in questions.columns:

            print(
                f"❌ В таблице вопросов нет колонки: {column}"
            )

            return None

    # ======================================================
    # 4. Нормализуем категорию
    # ======================================================
    # ======================================================
    # 4. Нормализуем категорию и подкатегорию
    # ======================================================

    category = (
        str(category or "")
        .strip()
        .lower()
        .replace("ё", "е")
    )

    subcategory = (
        str(query.get("sub_category", ""))
        .strip()
        .lower()
        .replace("ё", "е")
    )

    questions = questions.copy()

    questions["category_norm"] = (
        questions["category"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
        .str.replace("ё", "е", regex=False)
    )

    questions["sub_norm"] = (
        questions["sub_category"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
        .str.replace("ё", "е", regex=False)
    )

    # ======================================================
    # 5. Находим вопросы
    # ======================================================

    if subcategory:

        rows = questions[
            (questions["category_norm"].isin([category, "", "*"]))
            &
            (
                    (questions["sub_norm"] == "")
                    |
                    (questions["sub_norm"] == subcategory)
            )
            ]

    else:

        rows = questions[
            (questions["category_norm"].isin([category, "", "*"]))
            &
            (questions["sub_norm"] == "")
            ]

    print(
        f"📋 Категория: {category}, "
        f"подкатегория: {subcategory or '-'}, "
        f"найдено вопросов: {len(rows)}"
    )

    if rows.empty:

        print(
            f"⚠️ Вопросы для категории '{category}' не найдены"
        )

        return None

    # ======================================================
    # 6. Сортируем по порядку
    # ======================================================

    rows = rows.copy()

    rows["order"] = pd.to_numeric(
        rows["order"],
        errors="coerce"
    ).fillna(999)

    rows = rows.sort_values(
        "order", kind="stable"
    )

    # ======================================================
    # 7. Ищем первый вопрос без ответа
    # ======================================================

    for _, row in rows.iterrows():

        field = str(
            row["field"]
        ).strip()

        if not field or not str(row["question"]).strip():
            continue

        # --------------------------------------------------
        # Нормализуем название поля
        # --------------------------------------------------

        if field == "sub_category":
            query_field = "sub_category"
        else:
            query_field = field

        if query.get("dimension_sides") and not query.get("corner_size_mode") and query_field in ("length_cm", "width_cm"):
            side_count = sum(bool(query.get(axis)) or any(query.get(prefix + axis) is not None
                             for prefix in ("min_", "max_")) for axis in ("length_cm", "width_cm"))
            if side_count == 1:
                continue

        # --------------------------------------------------
        # Если на этот вопрос уже отвечали —
        # переходим дальше
        # --------------------------------------------------

        if query_field in ("length_cm", "width_cm", "height_cm", "depth_cm") and any(
            query.get(prefix + query_field) is not None for prefix in ("min_", "max_")
        ):
            continue

        if query_field == "color" and query.get("exclude_colors"):
            continue

        if query.get(query_field) not in (
            None,
            ""
        ):
            continue

        # --------------------------------------------------
        # Кнопки из каталога
        # --------------------------------------------------

        buttons = []

        column = str(
            row.get("column", "")
        ).strip()

        if column:
            # Берём не весь каталог, а уже отфильтрованный
            filtered_catalog = filter_for_question(
                catalog,
                query
            )

            print(
                f"📊 Для вопроса '{column}' осталось товаров:",
                len(filtered_catalog)
            )

            print("📊 Колонки:", filtered_catalog.columns.tolist())

            if "Цвет" in filtered_catalog.columns:
                print(
                    "🎨 Цвета:",
                    filtered_catalog["Цвет"].tolist()
                )

            buttons = get_buttons_from_catalog(
                filtered_catalog,
                column,
                limit=8
            )

            print("🎯 Кнопки:", buttons)

        # --------------------------------------------------
        # Если в таблице указаны свои кнопки
        # --------------------------------------------------

        if not buttons:

            sheet_buttons = str(
                row.get("buttons", "")
            ).strip()

            if sheet_buttons:

                buttons = [
                    item.strip()
                    for item in sheet_buttons.split(",")
                    if item.strip()
                ]

        if query_field == "color":
            buttons = list(dict.fromkeys(value for item in buttons if (value := normalize_colors(item))))

        if query_field == "mechanism":
            buttons = list(dict.fromkeys(
                value for item in buttons
                if (value := normalize_mechanism(item, category)) and value != ANY_MECHANISM
            ))
            buttons.append(ANY_MECHANISM)

        # --------------------------------------------------
        # Возвращаем вопрос
        # --------------------------------------------------

        result = {
            "field": query_field,
            "text": str(row["question"]).strip(),
            "buttons": buttons
        }

        print(
            "➡️ Следующий вопрос:",
            result
        )

        return result

    # Все вопросы пройдены
    print("✅ Все вопросы пройдены")

    return None


# ---------- ФИЛЬТР ----------
def _text_match(value, query):
    """
    Нормализованное сравнение текста.

    Совпадает:
    - угловой ↔ Угловой
    - диван ↔ диваны

    Не считает "прямой"
    совпадением для совершенно другого значения.
    """

    if value is None or query is None:
        return False

    value = (
        str(value)
        .strip()
        .lower()
        .replace("ё", "е")
    )

    query = (
        str(query)
        .strip()
        .lower()
        .replace("ё", "е")
    )

    if not value or not query:
        return False

    if value == query:
        return True

    # Совпадение по словам
    # value_words = set(value.split())
    # query_words = set(query.split())
    #
    # return value_words == query_words

    return all(word in value for word in query.split())


def _has_excluded_color(value, excluded_colors):
    colors = [normalize_colors(item) for item in str(value or "").split(",")]
    return any(_text_match(color, excluded) for color in colors for excluded in excluded_colors)


def _subcategory_match(value, query):
    """
    Сравнение подкатегорий.

    Поддерживает:
    угловой ↔ угловая
    прямой ↔ прямая
    модульный прямой ↔ модульный прямой

    Но НЕ считает:
    угловой = оттоманка
    прямой = модульный прямой
    """

    if value is None or query is None:
        return False

    value = (
        str(value)
        .strip()
        .lower()
        .replace("ё", "е")
    )

    query = (
        str(query)
        .strip()
        .lower()
        .replace("ё", "е")
    )

    endings = {
        "ая": "ой",
        "яя": "ой",
        "ий": "ой",
        "ые": "ой",
    }

    def normalize(text):
        for old, new in endings.items():
            if text.endswith(old):
                return text[:-len(old)] + new
        return text

    return normalize(value) == normalize(query)


def apply_size_pair_filter(result, params):
    """Общий фильтр пары размеров для всех категорий; углы дополнительно фильтруются по форме."""
    mode = params.get("corner_size_mode")
    if mode not in ("exact", "max", "ranges") or result.empty:
        return result
    subcolumn = "Подкатегория" if "Подкатегория" in result.columns else "search_subcategory"
    subcategory = str(params.get("sub_category") or "")
    is_corner = bool(re.search(r"\bуглов\w*\b|\bг[- ]образн\w*\b", subcategory, re.I))
    if is_corner:
        if "Размер" not in result.columns or subcolumn not in result.columns:
            return result.iloc[:0]
        result = result.loc[result[subcolumn].apply(
            lambda value: _subcategory_match(value, subcategory)
        )]
        if result.empty:
            return result
    if "Размер" not in result.columns:
        return result.iloc[:0]

    def fits(size):
        length, width, _, _ = extract_dimensions(str(size) + " см")
        if length <= 0 or width <= 0:
            return False
        layout = params.get("dimension_sides") or {"unordered": True}
        if layout.get("unordered"):
            length, width = max(length, width), min(length, width)
        for field, value in (("length_cm", length), ("width_cm", width)):
            minimum, maximum = params.get("min_" + field), params.get("max_" + field)
            if maximum is None:
                maximum = params.get(field) or None
            if mode == "exact" or field in layout.get("exact_fields", ()):
                minimum = maximum
            if minimum is not None and value < float(minimum):
                return False
            if maximum is not None and value > float(maximum):
                return False
        return True
    return result.loc[result["Размер"].apply(fits)]


def apply_dimension_filters(result, params):
    """
    Единая фильтрация размеров.
    Используется и при поиске, и при построении кнопок.
    """

    if result.empty:
        return result

    if params.get("exclude_corner"):
        subcolumn = next((column for column in ("Подкатегория", "search_subcategory") if column in result.columns), None)
        if subcolumn:
            result = result.loc[~result[subcolumn].astype(str).str.contains(
                r"\bуглов\w*\b|\bг[- ]образн\w*\b", case=False, regex=True, na=False,
            )]
    corner_mode = params.get("corner_size_mode")
    if corner_mode in ("exact", "max", "ranges"):
        result = apply_size_pair_filter(result, params)

    layout = params.get("dimension_sides") or {}
    side_count = len(layout.get("fields", ()))
    pending_pair = not params.get("category") and (bool(params.get("dimension_pair")) or side_count == 2)
    for index, field in enumerate(("length_cm", "width_cm", "height_cm", "depth_cm")):
        if index < 2 and (corner_mode in ("exact", "max", "ranges") or pending_pair):
            continue
        minimum = params.get("min_" + field)
        maximum = params.get("max_" + field)
        if maximum is None:
            maximum = params.get(field) or None
        if minimum is None and maximum is None:
            continue
        if "Размер" not in result.columns:
            return result.iloc[:0]
        def axis_value(size):
            axes = extract_dimensions(str(size) + " см")
            if index < 2 and layout.get("unordered"):
                return max(axes[:2]) if index == 0 else min(axes[:2])
            return axes[index]

        values = result["Размер"].apply(axis_value)
        mask = values > 0
        if minimum is not None:
            mask &= values >= float(minimum)
        if maximum is not None:
            mask &= values <= float(maximum)
        result = result.loc[mask]
        if result.empty:
            return result

    return result


def apply_mechanism_filter(df, params):
    requested = normalize_mechanism(params.get("mechanism"), params.get("category"))
    if requested in (None, ANY_MECHANISM):
        return df
    if "Механизм" not in df.columns:
        return df.iloc[:0]
    return df.loc[df["Механизм"].apply(
        lambda value: mechanism_matches(value, requested, params.get("category"))
    ).astype(bool)]


def apply_availability_filter(df, params):
    requested = params.get("availability")
    if requested not in ("Да", "Нет"):
        return df
    if "Наличие" not in df.columns:
        return df.iloc[:0]
    values = {"да", "true", "1", "yes", "в наличии"} if requested == "Да" else {"нет", "false", "0", "no", "нет в наличии"}
    return df.loc[df["Наличие"].fillna("").astype(str).str.strip().str.casefold().isin(values)]


def filter_products(df, params):

    print('params (filter_products):', params)

    result = apply_availability_filter(apply_named_filters(df.copy(), params), params)
    if params.get("mechanism"):
        result = apply_mechanism_filter(result, params)

    if result.empty:
        return result


    # ---------- КАТЕГОРИЯ ----------

    if params.get("category") and "Категория" in result.columns:

        category = params["category"]

        result = result[
            result["Категория"].apply(
                lambda value: _text_match(
                    value,
                    category
                )
            )
        ]

    if result.empty:
        return result

    # ---------- ПОДКАТЕГОРИЯ ----------

    subcategory = (
        params.get("sub_category")
        or params.get("subcategory")
    )

    if subcategory:

        if "Подкатегория" in result.columns:

            result = result[
                result["Подкатегория"].apply(
                    lambda value: _subcategory_match(
                        value,
                        subcategory
                    )
                )
            ]

        elif "search_subcategory" in result.columns:

            result = result[
                result["search_subcategory"].apply(
                    lambda value: _subcategory_match(value, subcategory)
                )
            ]

    if result.empty:
        return result

    # ---------- ЦВЕТ ----------

    if params.get("color") and normalize_color_filter(params["color"]) != ANY_COLOR:

        color_column = None

        if "Цвет" in result.columns:
            color_column = "Цвет"

        elif "search_color" in result.columns:
            color_column = "search_color"

        if color_column:

            result = result[
                result[color_column].apply(
                    lambda value: _text_match(
                        normalize_colors(value),
                        normalize_colors(params["color"])
                    )
                )
            ]

    if params.get("exclude_colors"):
        color_column = next((column for column in ("Цвет", "search_color") if column in result.columns), None)
        if color_column:
            result = result.loc[~result[color_column].apply(
                lambda value: _has_excluded_color(value, params["exclude_colors"])
            )]

    if result.empty:
        return result

    # ---------- МАТЕРИАЛ ----------

    if params.get("material"):

        material_column = None

        if "Материал" in result.columns:
            material_column = "Материал"

        elif "search_material" in result.columns:
            material_column = "search_material"

        if material_column:

            result = result[
                result[material_column].apply(
                    lambda value: _text_match(
                        value,
                        params["material"]
                    )
                )
            ]

    if result.empty:
        return result

    # ---------- ЦЕНА ----------

    if params.get("min_price") not in (None, ""):

        try:

            min_price = float(

                str(params["min_price"])
                .replace(" ", "")
                .replace("₽", "")
                .replace("руб.", "")
                .replace("руб", "")
                .replace(",", ".")
            )

            result = result[
                result["Цена"] >= min_price
            ]

        except (ValueError, TypeError):

            print(
                "⚠️ Некорректный min_price:",
                params["min_price"]
            )



    if params.get("max_price") not in (None, ""):

        try:

            max_price = float(
                str(params["max_price"])
                .replace(" ", "")
                .replace("₽", "")
                .replace("руб.", "")
                .replace("руб", "")
                .replace(",", ".")
            )

            result = result[
                result["Цена"] <= max_price
            ]

        except (ValueError, TypeError):

            print(
                "⚠️ Некорректный max_price:",
                params["max_price"]
            )


    if result.empty:
        return result



    # ######### Размеры в запросе ##########

    result = apply_dimension_filters(result, params)

    if result.empty:
        return result

    # ---------- НАЛИЧИЕ ----------

    # if "Наличие" in result.columns:
    #
    #     result = result[
    #         result["Наличие"]
    #         .astype(str)
    #         .str.strip()
    #         .str.lower()
    #         == "в наличии"
    #     ]

    return result



def filter_for_question(df, params):
    """
    Промежуточная фильтрация каталога для построения кнопок
    следующего вопроса.
    """

    result = apply_availability_filter(apply_named_filters(df.copy(), params), params)
    if params.get("mechanism"):
        result = apply_mechanism_filter(result, params)

    # Категория
    if params.get("category") and "Категория" in result.columns:
        result = result[
            result["Категория"].apply(
                lambda x: _text_match(x, params["category"])
            )
        ]

    # Подкатегория
    sub = params.get("sub_category") or params.get("subcategory")

    if sub:
        if "Подкатегория" in result.columns:
            result = result[
                result["Подкатегория"].apply(
                    lambda x: _subcategory_match(x, sub)
                )
            ]
        elif "search_subcategory" in result.columns:
            result = result[
                result["search_subcategory"].apply(
                    lambda x: _subcategory_match(x, sub)
                )
            ]

    # Цвет
    if params.get("color") and normalize_color_filter(params["color"]) != ANY_COLOR:
        if "Цвет" in result.columns:
            result = result[
                result["Цвет"].apply(
                    lambda x: _text_match(normalize_colors(x), normalize_colors(params["color"]))
                )
            ]
        elif "search_color" in result.columns:
            result = result[
                result["search_color"].apply(
                    lambda x: _text_match(normalize_colors(x), normalize_colors(params["color"]))
                )
            ]

    if params.get("exclude_colors"):
        color_column = next((column for column in ("Цвет", "search_color") if column in result.columns), None)
        if color_column:
            result = result.loc[~result[color_column].apply(
                lambda value: _has_excluded_color(value, params["exclude_colors"])
            )]

    # Материал
    if params.get("material"):
        if "Материал" in result.columns:
            result = result[
                result["Материал"].apply(
                    lambda x: _text_match(x, params["material"])
                )
            ]
        elif "search_material" in result.columns:
            result = result[
                result["search_material"].apply(
                    lambda x: _text_match(x, params["material"])
                )
            ]

    # Минимальная цена
    if params.get("min_price") not in (None, "") and "Цена" in result.columns:
        result = result[result["Цена"] >= float(params["min_price"])]

    # Максимальная цена
    if params.get("max_price") not in (None, "") and "Цена" in result.columns:
        result = result[result["Цена"] <= float(params["max_price"])]

    # Размеры
    result = apply_dimension_filters(result, params)

    return result



# ---------- СОРТИРОВКА ----------

def sort_products(df):
    if df is None or df.empty:
        return df

    sort_columns = []
    ascending = []

    if "Приоритет" in df.columns:
        sort_columns.append("Приоритет")
        ascending.append(True)

    if "Цена" in df.columns:
        sort_columns.append("Цена")
        ascending.append(True)

    if not sort_columns:
        return df

    return df.sort_values(
        by=sort_columns,
        ascending=ascending,
        kind="stable"
    )




# ---------- НУЖЕН ЛИ LLM ----------

def need_llm(query, params, count):

    if count <= 3:
        return False

    text = query.lower()

    trigger_words = [
        "как",
        "похож",
        "интерьер",
        "стиль",
        "лофт",
        "сканди",
        "pinterest",
        "уютный"
    ]

    return any(word in text for word in trigger_words)


# ---------- ФИНАЛЬНАЯ СОРТИРОВКА LLM ----------

def llm_rerank(query, products):

    prompt = f"""
Запрос клиента:

{query}

Расположи товары в порядке соответствия запросу, начиная с самых подходящих.

Ответ только списком ID.
"""

    for item in products[:10]:

        prompt += (
            f"\n\nID:{item['ID']}\n"
            f"{item['search_text']}"
        )

    result = ask_llm(
        "Ты опытный продавец мебели.",
        prompt,
        temperature=0
    )

    if not result["success"]:
        return products

    candidates = {str(item["ID"]) for item in products[:10]}
    positions = {}
    for pid in result["content"].split():
        if pid in candidates and pid not in positions:
            positions[pid] = len(positions)
    # AI меняет порядок; остальные подходящие товары сохраняются до общего лимита.
    return sorted(products, key=lambda item: positions.get(str(item["ID"]), len(positions)))


# ---------- ГЛАВНЫЙ ПОИСК ----------

def search(query, params):
    limit = get_search_limit()
    cache_key = str(
        (
            limit,
            params.get("sort"),
            params.get("name"),
            params.get("category"),
            params.get("factory"),
            params.get("style"),
            params.get("room"),
            params.get("sub_category"),
            normalize_color_filter(params.get("color")).replace("ё", "е") or None,
            params.get("material"),
            params.get("mechanism"),
            params.get("dimension_pair"),
            params.get("dimension_sides"),
            params.get("corner_size_mode"),
            params.get("exclude_corner"),
            params.get("min_price"),
            params.get("max_price"),
            params.get("availability"),
            params.get("length_cm"),
            params.get("width_cm"),
            params.get("height_cm"),
            params.get("depth_cm"),
            tuple(params.get(prefix + field)
                  for field in ("length_cm", "width_cm", "height_cm", "depth_cm")
                  for prefix in ("min_", "max_")),
        )
    )

    cache = get_cache(cache_key)

    if cache:
        return cache

    catalog = get_catalog()

    filtered = filter_products(catalog, params)

    sorted_df = filtered if params.get("sort") in SORT_OPTIONS else sort_products(filtered)

    products = sorted_df.to_dict("records")

    if params.get("sort") in SORT_OPTIONS:
        products = sort_search_products(products, params["sort"], params)
    else:
        if need_llm(query, params, len(products)):
            products = llm_rerank(query, products)
        products = rank_search_products(products, params)

    result = products[:limit]

    log_search(query, len(result))

    set_cache(cache_key, result)

    return result
