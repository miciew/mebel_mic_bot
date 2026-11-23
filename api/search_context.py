"""HTTP choices and clarification data over the bot's unmodified search services."""
from api.errors import ApiError
from api.schemas import Clarification, Interpretation, SearchResponse
from services.dimensions import dimension_clarification
from services.query_parser import normalize_dimension_query
from services.unified_search import candidate_catalog, parse_search_request


def prepare_search(frame, q, policy, *, allow_llm=True, interpretation=None, category_choice=None):
    policy.check_identity()
    request = parse_search_request(frame, q, allow_llm=allow_llm)
    params = dict(request.params)
    policy.check_query(params)
    if request.ambiguous_name:
        if interpretation == Interpretation.category:
            params.pop("name", None)
        elif interpretation == Interpretation.model:
            params.pop("category", None)
        else:
            return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
                type="model_or_category", message="Это категория мебели или название модели?",
                options=["category", "model"], data={"name": params.get("name"), "category": params.get("category")},
            ))
    if request.issues:
        issue = request.issues[0]
        data = {key: value for key, value in issue.items() if key in (
            "kind", "field", "start", "end", "text", "named", "value_text", "exact",
        )}
        return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
            type="dimension", field=issue.get("field"), message=dimension_clarification(issue), data=data,
        ))
    if not params:
        raise ApiError(422, "QUERY_NOT_RECOGNIZED", "Укажите модель, артикул или характеристики мебели")
    if category_choice is not None and not params.get("name"):
        raise ApiError(422, "VALIDATION_ERROR", "Выбор категории требует названия модели")
    if params.get("name") and (not params.get("category") or category_choice is not None):
        if not policy.allows("Категория"):
            raise ApiError(422, "FIELD_NOT_PUBLIC", "Поиск требует закрытую характеристику")
        candidates = candidate_catalog(frame, {"name": params["name"]})
        categories = list(dict.fromkeys(str(value).strip().lower()
                                       for value in candidates["Категория"].dropna()
                                       if str(value).strip())) if "Категория" in candidates else []
        if category_choice is not None:
            selected = category_choice.strip().casefold()
            if selected not in categories:
                raise ApiError(422, "VALIDATION_ERROR", "Выберите доступную категорию модели")
            params["category"] = selected
        elif len(categories) > 1:
            return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
                type="model_category", field="category", message="Модель встречается в разных категориях.",
                options=categories,
            ))
        elif len(categories) == 1:
            params["category"] = categories[0]
    normalize_dimension_query(params, frame)
    policy.check_query(params)
    sides = (params.get("dimension_sides") or {}).get("fields", ())
    if "углов" in str(params.get("sub_category", "")) and len(sides) == 1:
        field = "width_cm" if "length_cm" in sides else "length_cm"
        if not params.get(field) and params.get("min_" + field) is None and params.get("max_" + field) is None:
            return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
                type="corner_side", field=field, message="Укажите размер второй стороны угловой мебели в сантиметрах.",
            ))
    return params
