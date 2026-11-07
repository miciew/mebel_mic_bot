"""Объяснение пустой выдачи и проверенные варианты снятия ограничений."""
from copy import deepcopy
from itertools import combinations

from services.search_refinement import without
from services.unified_search import candidate_catalog

DIMENSIONS = tuple(prefix + field for field in ("length_cm", "width_cm", "height_cm", "depth_cm")
                   for prefix in ("", "min_", "max_")) + ("dimension_sides", "dimension_pair", "corner_size_mode")
GROUPS = {
    "color": (("color",), "цвет", "цвета"),
    "budget": (("min_price", "max_price", "price_max"), "бюджет", "бюджета"),
    "dimensions": (DIMENSIONS, "размеры", "размеров"),
    "sub_category": (("sub_category", "subcategory", "exclude_corner"), "подкатегория", "подкатегории"),
    "material": (("material",), "материал", "материала"),
    "mechanism": (("mechanism",), "механизм", "механизма"),
    "factory": (("factory",), "фабрика / производитель", "ограничения по фабрике / производителю"),
    "style": (("style",), "стиль", "стиля"),
    "room": (("room",), "комната", "комнаты"),
    "availability": (("availability",), "наличие", "наличия"),
}


def relaxed_query(query, groups):
    result = deepcopy(query)
    for group in groups:
        if group not in GROUPS and group != "category":
            raise ValueError("Неизвестное условие поиска")
        if group == "sub_category":
            result = without(result, group)
        else:
            keys = ("category",) if group == "category" else GROUPS[group][0]
            for key in keys:
                result.pop(key, None)
    return result


def explain_empty_search(catalog, query):
    if query.get("photo"):
        return {"text": "По фотографии и указанным условиям подходящие товары не найдены. "
                        "Попробуйте другую фотографию или измените условия поиска.", "options": []}
    if catalog is None or catalog.empty:
        return {"text": "Каталог временно недоступен. Повторите поиск позже.", "options": []}
    if not candidate_catalog(catalog, query).empty:
        return {"text": "Попробуйте уточнить модель или изменить условия поиска.", "options": []}
    groups = [key for key, (keys, _, _) in GROUPS.items()
              if any(query.get(field) not in (None, "", [], {}) for field in keys)]
    if query.get("category") and (query.get("name") or query.get("ids")):
        groups.append("category")
    model_exists = bool(query.get("name") and not candidate_catalog(catalog, {"name": query["name"]}).empty)
    if query.get("name") and not model_exists:
        return {"text": f"Модель «{query['name']}» не найдена в доступном каталоге. Проверьте название.", "options": []}
    prefix = f"Модель «{query['name']}» есть в каталоге, но указанное сочетание условий не найдено." if model_exists else (
        "Товаров с указанным сочетанием условий нет.")
    options = []
    # Сначала проверяем снятие одного условия; пары нужны, когда одновременно
    # мешают, например, и цвет, и бюджет. Поиск автоматически не расширяется.
    for size in (1, 2):
        for removed in combinations(groups, size):
            count = len(candidate_catalog(catalog, relaxed_query(query, removed)))
            if count:
                names = ["категории" if key == "category" else GROUPS[key][2] for key in removed]
                options.append({"groups": list(removed), "count": count,
                                "label": "Без " + " и ".join(names) + f" · {count}"})
            if len(options) == 3:
                break
        if options:
            break
    if not options and groups:
        count = len(candidate_catalog(catalog, relaxed_query(query, groups)))
        if count:
            options = [{"groups": groups, "count": count, "label": f"Снять дополнительные условия · {count}"}]
    if options:
        prefix += "\n\nМожно снять выбранное ограничение. Остальные условия сохранятся. "
        prefix += "Число на кнопке — количество товаров до лимита выдачи."
    else:
        prefix += "\nПроверьте модель, артикул или категорию и попробуйте изменить условия поиска."
    return {"text": prefix, "options": options}
