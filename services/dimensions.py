"""Разбор именованных размеров и диапазонов без обращения к каталогу."""
import math
import re
from decimal import Decimal

from services.dictionaries import DIMENSION_ALIASES, DIMENSION_LABELS, DIMENSION_UNITS, DIMENSION_ORDER


def _alternatives(values):
    return "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))


_AXIS = _alternatives(DIMENSION_ALIASES)
_UNIT = _alternatives(DIMENSION_UNITS)
_NUMBER = r"-?\d+(?:[.,]\d+)?"
_COMPONENT = rf"{_NUMBER}(?:\s*(?:{_UNIT})(?!\w))?"
_COMPOUND = re.compile(
    rf"(?<![\w.,]){_COMPONENT}(?:\s*(?:[xх×*]|\bна\b)\s*{_COMPONENT}){{1,3}}(?![\w.,])",
    re.IGNORECASE,
)
_PART = re.compile(rf"(?P<number>{_NUMBER})(?:\s*(?P<unit>{_UNIT})(?!\w))?", re.I)


def _range_side_pattern(side):
    return (
        rf"(?:(?P<axis_{side}>{_AXIS})(?!\w)\s*[:=]?\s*)?"
        rf"(?P<min_{side}>{_NUMBER})(?![\d.,])"
        rf"(?:\s*(?P<min_unit_{side}>{_UNIT})(?!\w))?\s*[-–—]\s*"
        rf"(?P<max_{side}>{_NUMBER})(?![\d.,])"
        rf"(?:\s*(?P<max_unit_{side}>{_UNIT})(?!\w))?"
    )


_RANGE_PAIR = re.compile(
    rf"(?<![\w.,-])(?:(?:размер(?:ы|ом)?|габариты)\s*[:=]?\s*)?"
    + _range_side_pattern("a") + r"\s*(?:[xх×*]|\bна\b)\s*" + _range_side_pattern("b")
    + r"(?![\w.,])", re.I,
)


def _range_pair_sides(match):
    """Bounds in cm; an unnamed pair is ordered by upper, then lower bound."""
    units = [match[f"{bound}_unit_{side}"] for side in ("a", "b") for bound in ("min", "max")]
    common_unit = next((unit for unit in reversed(units) if unit), None)
    ranges, fields = [], []
    for side in ("a", "b"):
        bounds = []
        for bound, other in (("min", "max"), ("max", "min")):
            number = Decimal(match[f"{bound}_{side}"].replace(",", "."))
            unit = match[f"{bound}_unit_{side}"] or match[f"{other}_unit_{side}"] or common_unit
            multiplier = DIMENSION_UNITS[unit.lower()] if unit else (100 if abs(number) < 10 else 1)
            bounds.append(float(number * Decimal(str(multiplier))))
        ranges.append(tuple(bounds))
        axis = match[f"axis_{side}"]
        fields.append(DIMENSION_ALIASES[axis.lower()] if axis else None)
    named = any(fields)
    if not named:
        ranges.sort(key=lambda bounds: (bounds[1], bounds[0]), reverse=True)
        fields = list(DIMENSION_ORDER[:2])
    else:
        for index, field in enumerate(fields):
            if field is None:
                fields[index] = next(field for field in DIMENSION_ORDER[:2] if field not in fields)
    return list(zip(fields, ranges)), named


def compound_dimensions(text):
    """Составные размеры всегда идут Д × Ш × В × Г, независимо от вопроса."""
    for match in _COMPOUND.finditer(text):
        parts = list(_PART.finditer(match.group()))
        common_unit = next((part["unit"].lower() for part in reversed(parts) if part["unit"]), None)
        values = []
        for part in parts:
            number = Decimal(part["number"].replace(",", "."))
            unit = part["unit"].lower() if part["unit"] else common_unit
            # Совместимость с прежними записями 3*2 и 300*200.
            multiplier = DIMENSION_UNITS[unit] if unit else (100 if abs(number) < 10 else 1)
            values.append(float(number * Decimal(str(multiplier))))
        yield match, dict(zip(DIMENSION_ORDER, values))


def extract_dimension_values(text):
    """Числа каталога в порядке Д × Ш × В × Г; отсутствующее измерение — 0."""
    compound = next(compound_dimensions(text), None)
    if compound:
        values = compound[1]
        return tuple(values.get(field, 0) for field in DIMENSION_ORDER)
    constraints, _, _ = parse_dimension_constraints(text)
    return tuple(constraints.get(field, 0) for field in DIMENSION_ORDER)
_MEASUREMENT = re.compile(
    rf"(?<!\w)(?:(?P<axis>{_AXIS})(?!\w)\s*[:=]?\s*)?"
    rf"(?:(?P<marker>(?P<lower>от)|до)(?!\w)\s*)?"
    rf"(?P<number>{_NUMBER})(?![\d.,])"
    rf"(?:\s*(?P<unit>{_UNIT})(?!\w))?"
    rf"(?:(?(lower)\s+до\s*|\s*[-–—]\s*)(?P<upper>{_NUMBER})(?![\d.,])"
    rf"(?:\s*(?P<upper_unit>{_UNIT})(?!\w))?)?",
    re.IGNORECASE,
)


def extract_dimension_pair(text):
    """Две неназванные стороны и режим сравнения; именованные оси не меняем."""
    compounds = list(compound_dimensions(text))
    if len(compounds) != 1:
        return None
    match, values = compounds[0]
    if len(values) != 2 or any(value <= 0 for value in values.values()):
        return None
    prefix = text[:match.start()]
    if re.search(rf"(?<!\w)(?:{_AXIS})(?!\w)\s*[:=]?\s*(?:(?:до|от)\s*)?$", prefix, re.I):
        return None
    remaining = text[:match.start()] + " " * (match.end() - match.start()) + text[match.end():]
    if any(measurement["axis"] and DIMENSION_ALIASES[measurement["axis"].lower()] in DIMENSION_ORDER[:2]
           for measurement in _MEASUREMENT.finditer(remaining)):
        return None
    mode = "max" if re.search(r"(?<!\w)до\s*$", prefix, re.I) else "exact"
    return (values["length_cm"], values["width_cm"], mode)


def _measurement_limits(match):
    unit = match["unit"] or match["upper_unit"] or "см"
    first = float(Decimal(match["number"].replace(",", ".")) * Decimal(str(DIMENSION_UNITS[unit.lower()])))
    second = None
    if match["upper"]:
        unit = match["upper_unit"] or match["unit"] or "см"
        second = float(Decimal(match["upper"].replace(",", ".")) * Decimal(str(DIMENSION_UNITS[unit.lower()])))
    minimum = first if match["lower"] or second is not None else None
    maximum = second if second is not None else (None if match["lower"] else first)
    return first, second, minimum, maximum


def parse_dimension_constraints(text, default_field=None, *, infer_sides=False):
    """Возвращает (ограничения, текст без размеров, необходимые уточнения).

    Без названия измерения диапазон считается размером только при наличии
    единицы длины либо контекста вопроса; иначе «от 20 до 30» остаётся ценой.
    При infer_sides две неназванные стороны сортируются: большая — длина.
    Один размер сохраняет контекст вопроса. Повторные несовпадающие границы
    требуют уточнения. Данные каталога сохраняют исходный порядок осей.
    """
    constraints, issues, spans = {}, [], []
    sources = {}

    def merge(values, issue):
        field = issue["field"]
        keys = (field, "min_" + field, "max_" + field)
        old = {key: constraints[key] for key in keys if key in constraints}
        combined = {**old, **values}
        old_max = old.get("max_" + field, old.get(field))
        new_max = values.get("max_" + field, values.get(field))
        minimum = combined.get("min_" + field)
        maximum = combined.get("max_" + field, combined.get(field))
        conflict = any(key in old and old[key] != value for key, value in values.items())
        conflict |= old_max is not None and new_max is not None and old_max != new_max
        conflict |= minimum is not None and maximum is not None and minimum > maximum
        if conflict:
            issues.append(dict(issue, kind="conflict", previous=sources.get(field, []).copy()))
            return
        constraints.update(values)
        sources.setdefault(field, []).append(issue)

    scalar_text = list(text)
    # Consume bounded pairs before legacy compounds can extract the middle «2 на 4».
    for match in _RANGE_PAIR.finditer(text):
        if re.match(r"\s*(?:тыс|руб|₽|[кk](?!\w)|млн)", text[match.end():], re.I):
            continue
        sides, named = _range_pair_sides(match)
        for field, (minimum, maximum) in sides:
            issue = {"start": match.start(), "end": match.end(), "field": field,
                     "text": match.group(), "named": named, "exact": False,
                     "value_text": f"от {minimum:g} до {maximum:g} см",
                     "other_ranges": {other: bounds for other, bounds in sides if other != field}}
            if (not all(math.isfinite(value) for value in (minimum, maximum))
                    or minimum <= 0 or maximum <= 0 or minimum > maximum):
                issues.append(dict(issue, kind="range"))
            else:
                merge({"min_" + field: minimum, "max_" + field: maximum}, issue)
        spans.append(match.span())
        scalar_text[match.start():match.end()] = " " * (match.end() - match.start())
    compound_text = "".join(scalar_text)
    compound_modes = []
    for match, values in compound_dimensions(compound_text):
        named = bool(re.search(rf"(?<!\w)(?:{_AXIS})(?!\w)\s*[:=]?\s*$", text[:match.start()], re.I))
        compound_modes.append((len(values), named))
        if infer_sides and len(values) == 2 and not named:
            values = dict(zip(DIMENSION_ORDER, sorted(values.values(), reverse=True)))
        if any(value <= 0 for value in values.values()):
            issues.append({"start": match.start(), "end": match.end(),
                           "field": default_field or "length_cm", "text": match.group(), "kind": "range"})
        else:
            for field, value in values.items():
                merge({field: value}, {"start": match.start(), "end": match.end(),
                      "field": field, "text": match.group(), "value_text": f"{value:g} см",
                      "named": named,
                      "exact": not named and not re.search(r"(?<!\w)до\s*$", text[:match.start()], re.I),
                      "other_values": {key: number for key, number in values.items() if key != field}})
        # «До» перед составным размером относится к сторонам, а не к модели.
        limit = re.search(r"(?<!\w)до\s*$", text[:match.start()], re.I)
        start = limit.start() if limit else match.start()
        spans.append((start, match.end()))
        scalar_text[start:match.end()] = " " * (match.end() - start)
    measurements = [match for match in _MEASUREMENT.finditer("".join(scalar_text))
                    if (match["axis"] or default_field or match["unit"] or match["upper_unit"])
                    and not re.match(r"\s*(?:тыс|руб|₽|[кk](?!\w)|млн|[xх×*]\s*\d)",
                                     text[match.end():], re.I)]
    unnamed = [match for match in measurements if not match["axis"] and (infer_sides or match["upper"])]
    named_fields = {DIMENSION_ALIASES[match["axis"].lower()] for match in measurements if match["axis"]}
    paired = (len(unnamed) == 2 and sum(not match["axis"] for match in measurements) == 2
              and not named_fields.intersection(DIMENSION_ORDER[:2])
              and not any(key in constraints for key in DIMENSION_ORDER[:2]))
    if paired and infer_sides:
        limits = [_measurement_limits(match) for match in unnamed]
        if (limits[0][3] is None) != (limits[1][3] is None):
            paired = False  # «от 200» и «до 300» без названий сторон неоднозначны.
        else:
            unnamed.sort(key=lambda match: (
                _measurement_limits(match)[3] if _measurement_limits(match)[3] is not None else float("inf"),
                _measurement_limits(match)[2] or 0,
            ), reverse=True)
    if len(unnamed) > 1 and not paired:
        first = unnamed[0]
        issues.append({"kind": "axes", "start": first.start(), "end": first.end(),
                       "field": None, "text": first.group(),
                       "previous": [{"start": match.start(), "end": match.end()} for match in unnamed[1:]]})
    pair_fields = {match.start(): field for match, field in zip(unnamed, DIMENSION_ORDER)} if paired else {}
    for match in measurements:
        axis, marker, number, unit, upper, upper_unit = (
            match.group(name).lower() if match.group(name) else None
            for name in ("axis", "marker", "number", "unit", "upper", "upper_unit")
        )
        field = DIMENSION_ALIASES.get(axis, default_field)
        if match.start() in pair_fields:
            field = pair_fields[match.start()]
        is_range = marker is not None or upper is not None
        if not field and not (unit or upper_unit):
            continue
        field = field or "length_cm"
        # Не превращаем цену или составной размер в именованный размер.
        tail = text[match.end():]
        if re.match(r"\s*(?:тыс|руб|₽|[кk](?!\w)|млн|[xх×*]\s*\d)", tail, re.I):
            continue
        spans.append(match.span())
        issue = {"start": match.start(), "end": match.end(), "field": field,
                 "text": match.group(),
                 "named": bool(axis),
                 "exact": not axis and marker is None and upper is None,
                 "value_text": match.group()[len(axis):].lstrip(" :=") if axis else match.group()}
        if paired:
            issue["inferred_axes"] = [
                {"start": other.start(), "end": other.end(), "field": pair_fields[other.start()]}
                for other in unnamed if other.start() != match.start()
            ]
        first, second, minimum, maximum = _measurement_limits(match)
        if first <= 0 or (second is not None and second <= 0) or (
            minimum is not None and maximum is not None and minimum > maximum
        ):
            issues.append(dict(issue, kind="range"))
            continue
        if is_range:
            values = {}
            if minimum is not None:
                values["min_" + field] = minimum
            if maximum is not None:
                values["max_" + field] = maximum
            merge(values, issue)
        else:
            merge({field: first}, issue)

    for field in DIMENSION_LABELS:
        minimum = constraints.get("min_" + field)
        maximum = constraints.get("max_" + field, constraints.get(field))
        if minimum is not None and maximum is not None and minimum > maximum:
            # Несогласованные ограничения, записанные раздельно.
            issues.append({"kind": "range", "field": field, "start": 0,
                           "end": len(text), "text": text})
    remaining = list(text)
    for start, end in spans:
        remaining[start:end] = " " * (end - start)
    if infer_sides and not issues:
        fields = tuple(field for field in DIMENSION_ORDER[:2] if field in sources)
        if compound_modes and any(count != 2 or named for count, named in compound_modes):
            fields = ()
        if fields or compound_modes:
            unordered = (bool(fields) and (len(fields) == 2 or default_field is None)
                         and not any(issue.get("named") for field in fields for issue in sources[field]))
            exact_fields = tuple(field for field in fields if len(fields) == 2 and unordered
                                 and all(issue.get("exact") for issue in sources[field]))
            constraints["dimension_sides"] = {
                "fields": fields, "unordered": unordered, "exact_fields": exact_fields,
                "standalone": default_field is None,
            }
        pair = extract_dimension_pair(compound_text)
        if pair and fields == DIMENSION_ORDER[:2] and unordered:
            constraints["dimension_pair"] = (*sorted(pair[:2], reverse=True), pair[2])
        elif paired and unordered and all(match["upper"] is None and not match["lower"] for match in unnamed):
            mode = "max" if any(match["marker"] for match in unnamed) else "exact"
            constraints["dimension_pair"] = (constraints["length_cm"], constraints["width_cm"], mode)
    return constraints, "".join(remaining), issues


def dimension_clarification(issue):
    label = DIMENSION_LABELS.get(issue.get("field"), "Размер")
    if issue["kind"] == "axes":
        return ("Уточните, к каким сторонам относятся диапазоны. Напишите их с названиями: "
                "например, «длина от 390 до 395 см, ширина от 270 до 280 см».")
    if issue["kind"] == "conflict":
        return (f"{label}: указаны разные ограничения. «{issue['text']}» — другая сторона "
                "или замена предыдущего размера? Напишите название стороны, например «ширина», "
                f"«новая {label.lower()}» либо исправленный размер с названием стороны.")
    return f"{label}: размеры должны быть положительными, а граница «от» — не больше «до»."


def resolve_dimension_clarification(original, issue, answer, default_field=None):
    """Replace only the ambiguous measurement, retaining the rest of the request."""
    normalized = answer.lower().strip()
    axis = DIMENSION_ALIASES.get(normalized)
    replace_previous = issue["kind"] == "axes"
    replacement = answer
    if issue["kind"] == "conflict":
        axis = axis or DIMENSION_ALIASES.get(re.sub(r"^нов(?:ая|ый|ую)\s+", "", normalized))
        if axis:
            replacement = DIMENSION_LABELS[axis] + " " + issue["value_text"]
            replace_previous = axis == issue["field"]
        else:
            if not re.search(rf"(?<!\w)(?:{_AXIS})(?!\w)", answer, re.I):
                replacement = DIMENSION_LABELS[issue["field"]] + " " + answer
            values, _, _ = parse_dimension_constraints(replacement)
            replace_previous = any(key in values for key in (
                issue["field"], "min_" + issue["field"], "max_" + issue["field"]))
    elif issue["kind"] == "axis" and axis:
        replacement = answer + " " + issue["text"]
    elif issue.get("field") and not re.search(rf"(?<!\w)(?:{_AXIS})(?!\w)", answer, re.I):
        replacement = DIMENSION_LABELS[issue["field"]] + " " + answer
    values, _, problems = parse_dimension_constraints(replacement, default_field)
    if not values or problems:
        return None
    edits = {(issue["start"], issue["end"]): replacement}
    # After correcting one side, preserve the positional meaning of its neighbour.
    for other in issue.get("inferred_axes", []):
        edits[(other["start"], other["end"])] = (
            DIMENSION_LABELS[other["field"]] + " " + original[other["start"]:other["end"]])
    def other_dimensions(item):
        values = [f"{DIMENSION_LABELS[key]} {value:g} см"
                  for key, value in item.get("other_values", {}).items()]
        values.extend(f"{DIMENSION_LABELS[key]} от {minimum:g} до {maximum:g} см"
                      for key, (minimum, maximum) in item.get("other_ranges", {}).items())
        return ", ".join(values)

    other_text = other_dimensions(issue)
    if other_text:
        edits[(issue["start"], issue["end"])] += " " + other_text
    if replace_previous:
        for previous in issue.get("previous", []):
            edits[(previous["start"], previous["end"])] = other_dimensions(previous)
    for (start, end), value in sorted(edits.items(), reverse=True):
        original = original[:start] + value + original[end:]
    return original
