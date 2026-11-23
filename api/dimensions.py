"""Translate explicitly named HTTP axes; shared services own dimension semantics."""
from api.errors import ApiError
from services.dimensions import parse_dimension_constraints
from services.query_parser import normalize_dimension_query

AXES = {"length_cm": "длина", "width_cm": "ширина", "height_cm": "высота", "depth_cm": "глубина"}
DIMENSION_KEYS = {prefix + axis for axis in AXES for prefix in ("", "min_", "max_")}


def catalog_dimension_params(params, frame):
    measurements = []
    for axis, label in AXES.items():
        for prefix, marker in (("", ""), ("min_", "от "), ("max_", "до ")):
            if (value := params.get(prefix + axis)) is not None:
                measurements.append(f"{label} {marker}{value:g} см")
    if not measurements:
        return params
    dimensions, _, issues = parse_dimension_constraints(", ".join(measurements), infer_sides=True)
    if issues:
        raise ApiError(422, "VALIDATION_ERROR", "Проверьте границы размеров")
    params.update(dimensions)
    normalize_dimension_query(params, frame)
    sides = (params.get("dimension_sides") or {}).get("fields", ())
    # The shared filter deliberately postpones an unresolved pair without category.
    # HTTP catalog must request context instead of silently dropping both conditions.
    if len(sides) == 2 and not params.get("category") and not params.get("corner_size_mode"):
        raise ApiError(422, "DIMENSION_CONTEXT_REQUIRED", "Выберите категорию для поиска по двум сторонам")
    if params.get("corner_size_mode") and len(sides) == 1:
        raise ApiError(422, "DIMENSION_CONTEXT_REQUIRED", "Укажите вторую сторону угловой мебели")
    return params
