"""Чтение типографики узла Figma — общее для стадий `styles` и `components`.

В Figma текст устроен одинаково и у стиля текста, и у обычного текстового слоя,
поэтому разбирать его дважды незачем: стадия `styles` берёт отсюда поля стиля,
стадия `components` — поля текстового узла внутри компонента.

Привязки к переменным лежат отдельно от самих значений: Figma пишет в
`variableConsumptionMap` (в некоторых версиях файла — в
`parameterConsumptionMap`) пары «поле узла -> переменная». Кто читает узел, тот
и решает, печатать значение или ссылку на токен, — здесь только достаются пары.
"""

from __future__ import annotations

import json
import re

from .paint import alias_key, is_number
from .tokens.values import number_to_css, to_float32

# Слово из имени начертания -> числовой вес CSS. Нужно, когда в файле нет
# метрик шрифта: Figma называет начертание словом (`Regular`), а CSS ждёт число.
FONT_WEIGHTS = {
    "thin": 100,
    "hairline": 100,
    "extralight": 200,
    "ultralight": 200,
    "light": 300,
    "regular": 400,
    "normal": 400,
    "book": 400,
    "medium": 500,
    "semibold": 600,
    "demibold": 600,
    "bold": 700,
    "extrabold": 800,
    "ultrabold": 800,
    "black": 900,
    "heavy": 900,
}

# Значения `textCase` -> CSS. `ORIGINAL` намеренно отсутствует: это «как набрано»,
# и в CSS для этого ничего писать не нужно.
TEXT_CASE = {
    "UPPER": "uppercase",
    "LOWER": "lowercase",
    "TITLE": "capitalize",
    "SMALL_CAPS": "small-caps",
    "SMALL_CAPS_FORCED": "small-caps",
}

# Значения `textDecoration` -> CSS. `NONE` отсутствует по той же причине.
TEXT_DECORATION = {
    "UNDERLINE": "underline",
    "STRIKETHROUGH": "line-through",
}


def consumed_fields(node: dict) -> dict:
    """Привязки полей узла к переменным: ``{variableField: variableData}``.

    У стилей текста привязки лежат в `variableConsumptionMap`, у узлов
    компонентов — в `parameterConsumptionMap`; какие-то версии файла пишут обе
    карты сразу. Поэтому пробуем по очереди и берём первую непустую.
    """
    for key in ("variableConsumptionMap", "parameterConsumptionMap"):
        container = node.get(key)
        if not isinstance(container, dict):
            continue
        entries = container.get("entries")
        if not isinstance(entries, list):
            continue
        found: dict[str, object] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            field = entry.get("variableField")
            if field and field not in found:
                found[field] = entry.get("variableData")
        if found:
            return found
    return {}


def font_metadata(node: dict) -> dict | None:
    """Метрики шрифта, которые Figma посчитала рядом с текстом."""
    derived = node.get("derivedTextData")
    if not isinstance(derived, dict):
        return None
    entries = derived.get("fontMetaData")
    if isinstance(entries, list) and entries and isinstance(entries[0], dict):
        return entries[0]
    return None


def font_weight(node: dict) -> str | None:
    """Вес шрифта: число из метрик, иначе — слово из имени начертания."""
    metadata = font_metadata(node)
    if metadata is not None and isinstance(metadata.get("fontWeight"), (int, float)):
        return number_to_css(metadata["fontWeight"])
    font_name = node.get("fontName")
    if isinstance(font_name, dict):
        for word in re.split(r"[^a-z0-9]+", str(font_name.get("style") or "").lower()):
            if word in FONT_WEIGHTS:
                return str(FONT_WEIGHTS[word])
    return None


def font_style(node: dict) -> str | None:
    """``italic`` / ``oblique``, когда начертание наклонное."""
    font_name = node.get("fontName")
    if isinstance(font_name, dict):
        face = str(font_name.get("style") or "").lower()
        for word in ("italic", "oblique"):
            if word in face:
                return word
    metadata = font_metadata(node)
    if metadata is not None:
        value = str(metadata.get("fontStyle") or "").upper()
        if value in ("ITALIC", "OBLIQUE"):
            return value.lower()
    return None


def font_family(node: dict) -> str | None:
    """Имя семейства шрифта, уже в виде CSS-строки (с кавычками)."""
    font_name = node.get("fontName")
    if isinstance(font_name, dict) and font_name.get("family"):
        return quoted(font_name["family"])
    return None


def quoted(value: object) -> str:
    """Строка для CSS: с кавычками и экранированием."""
    return json.dumps(str(value), ensure_ascii=False)


def measure(measurement: object, warn, label: str) -> str | None:
    """Измерение Figma (высота строки, межбуквенное расстояние) как CSS.

    Figma хранит не готовое число, а пару «значение + единицы», причём единицы
    свои: `PERCENT` считается от размера шрифта, `AUTO` означает «как получится».
    Поэтому одним умножением тут не обойтись — нужен разбор по единицам.
    """
    if not isinstance(measurement, dict):
        return None
    value = measurement.get("value")
    units = str(measurement.get("units") or "").upper()
    if not is_number(value):
        warn(f"{label}: значение не задано")
        return None
    if units == "PIXELS":
        return f"{number_to_css(value)}px"
    if units in ("PERCENT", "FONT_SIZE_%"):
        # `letter-spacing: 0%` в CSS не существует, но ноль остаётся нулём.
        if value == 0:
            return "0"
        return f"{number_to_css(to_float32(value / 100))}em"
    if units in ("AUTO", "INTRINSIC_%"):
        return "normal"
    warn(f"{label}: единицы {units or '?'} в CSS не переносятся")
    return None


def text_declarations(
    node: dict, tokens, warn, *, family: str | None = None, include_family: bool = True,
) -> list[str]:
    """Типографика текстового узла: сначала привязки к токенам, потом сырые значения.

    Порядок полей фиксирован и повторяет то, как их читает человек:
    семейство, размер, высота строки, насыщенность, наклон, межбуквенное
    расстояние, регистр, подчёркивание.
    """
    consumed = consumed_fields(node)
    declarations: list[str] = []

    if include_family:
        if family is None:
            family = bound(tokens, warn, consumed.get("FONT_FAMILY"), "семейство шрифта")
        if family is None:
            family = font_family(node)
        if family is not None:
            declarations.append(f"font-family: {family};")

    size = bound(tokens, warn, consumed.get("FONT_SIZE"), "размер шрифта", unit="px")
    if size is None and is_number(node.get("fontSize")):
        size = f"{number_to_css(node['fontSize'])}px"
    if size is not None:
        declarations.append(f"font-size: {size};")

    line_height = bound(tokens, warn, consumed.get("LINE_HEIGHT"), "высота строки", unit="px")
    if line_height is None:
        height = node.get("lineHeight")
        if isinstance(height, dict) and height.get("units") == "RAW" and is_number(height.get("value")):
            line_height = number_to_css(height["value"])
        else:
            line_height = measure(height, warn, "высота строки")
    if line_height is not None:
        declarations.append(f"line-height: {line_height};")

    weight = bound_weight(tokens, warn, consumed.get("FONT_STYLE"))
    if weight is None:
        weight = font_weight(node)
    if weight is not None:
        declarations.append(f"font-weight: {weight};")

    slant = font_style(node)
    if slant is not None:
        declarations.append(f"font-style: {slant};")

    letter_spacing = bound(tokens, warn, consumed.get("LETTER_SPACING"), "межбуквенное расстояние", unit="px")
    if letter_spacing is None:
        letter_spacing = measure(node.get("letterSpacing"), warn, "межбуквенное расстояние")
    if letter_spacing is not None:
        declarations.append(f"letter-spacing: {letter_spacing};")

    text_case = TEXT_CASE.get(str(node.get("textCase") or "").upper())
    if text_case:
        declarations.append(f"text-transform: {text_case};")

    decoration = TEXT_DECORATION.get(str(node.get("textDecoration") or "").upper())
    if decoration:
        declarations.append(f"text-decoration: {decoration};")

    return declarations


def bound(
    tokens, warn, variable_data: object, label: str, unit: str = "", quoted: bool = True
) -> str | None:
    """Ссылка на токен для поля текста, привязанного через карту потребления."""
    if not isinstance(variable_data, dict):
        return None
    key = alias_key(variable_data)
    if key is None:
        warn(f"{label}: привязка без переменной")
        return None
    reference = tokens.reference(key, unit, quoted)
    if reference is None:
        warn(f"{label}: переменная {key} не входит в токены")
    return reference


def bound_weight(tokens, warn, variable_data: object) -> str | None:
    """Ссылка на токен насыщенности, где имя начертания заменено числом.

    Figma разрешает хранить в переменной насыщенности имя начертания
    (`regular`), а это не ключевое слово CSS — подставить такой токен нельзя.
    Поэтому печатается число, а привязка остаётся комментарием: CSS остаётся
    валидным, а связь с Figma видна.
    """
    if not isinstance(variable_data, dict):
        return None
    key = alias_key(variable_data)
    if key is None:
        warn("насыщенность: привязка без переменной")
        return None
    reference = tokens.reference(key, quoted=False)
    if reference is None:
        warn(f"насыщенность: переменная {key} не входит в токены")
        return None
    word = str(tokens.value_of(key) or "").strip().lower()
    if word in FONT_WEIGHTS:
        name = tokens.names[key]
        return f"{FONT_WEIGHTS[word]} /* ${name} = {word!r} */"
    return reference
