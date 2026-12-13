"""Краски Figma: цвета, прозрачность, градиенты, привязки к переменным.

Модуль общий для стадий `styles` и `components`: и классы стилей, и классы
компонентов рисуются одними и теми же правилами, поэтому правила живут здесь, а
не внутри одной из стадий.

Про токены модуль ничего не знает: ссылку на переменную ему выдаёт вызывающий —
функцией ``resolve(key)``. Так один и тот же код обслуживает оба случая, а о
проблемах сообщается через ``warn(message)`` — туда, где о них знают.
"""

from __future__ import annotations

import math

from .tokens.values import color_to_css, number_to_css, to_float32


# ------------------------------------------------------------- мелкие проверки


def is_number(value: object) -> bool:
    """Настоящее ли это число.

    `bool` в Python — тоже `int`, но в файле Figma `true` никогда не бывает
    размером или координатой, поэтому булевы значения отсеиваем.
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def alias_key(binding: object) -> str | None:
    """Ключ переменной из привязки Figma: ``{"alias": {"guid": {45, 24}}}`` -> ``"45:24"``.

    Форма записи зависит от места: в красках это ``{"alias": {"guid": ...}}``, в
    карте потребления — ``{"value": {"alias": {"guid": ...}}}``, у ассетов — свой
    ключ. Рекурсивно спускаемся по словарям и спискам, пока не найдём `guid`.
    """
    if isinstance(binding, dict):
        if "guid" in binding:
            return guid_text(binding["guid"])
        for value in binding.values():
            found = alias_key(value)
            if found is not None:
                return found
    elif isinstance(binding, list):
        for item in binding:
            found = alias_key(item)
            if found is not None:
                return found
    return None


def guid_text(guid: object) -> str | None:
    """Читаемое имя узла/переменной по её guid: ``{"sessionID": 45, "localID": 24}`` -> ``"45:24"``."""
    if not isinstance(guid, dict):
        return None
    session = guid.get("sessionID")
    local = guid.get("localID")
    if session is None or local is None:
        return None
    return f"{session}:{local}"


# ------------------------------------------------------------------ прозрачность


def background_properties(paints: object, warn=None) -> list[str]:
    """Декларации, идущие в паре с ``background``: размер картинок и наложение красок.

    Сам ``background`` несёт только сами изображения. То, как картинка сидит
    внутри блока и как слои смешиваются, живёт в отдельных свойствах, а CSS
    сопоставляет их слоям фона с конца — поэтому оба списка пишутся сверху
    вниз, в том же порядке, что и ``background``.
    """
    declarations: list[str] = []
    for name, value in paint_scales(paints, warn).items():
        declarations.append(f"{name}: {value};")

    blending = blend_modes(paints, warn)
    if blending is not None:
        declarations.append(f"background-blend-mode: {blending};")
    return declarations


def first_visible(paints: object) -> dict | None:
    """Первая не скрытая краска списка."""
    for paint in paints if isinstance(paints, list) else []:
        if isinstance(paint, dict) and paint.get("visible") is not False:
            return paint
    return None


def with_opacity(color: dict, opacity: float) -> dict:
    """Цвет краски с учётом её собственной прозрачности: та уезжает в альфу.

    В Figma прозрачность краски лежит отдельным полем, а в CSS она часть цвета,
    поэтому перед выводом их надо перемножить.
    """
    if opacity == 1.0:
        return color
    result = dict(color)
    alpha = result.get("a")
    alpha = float(alpha) if is_number(alpha) else 1.0
    result["a"] = to_float32(alpha * opacity)
    return result


# -------------------------------------------------------------------- градиенты


def matrix(transform: object) -> tuple[float, float, float, float, float, float] | None:
    """Шесть используемых чисел матрицы градиента (или ``None``, если матрицы нет)."""
    if not isinstance(transform, dict):
        return None
    values = tuple(transform.get(key) for key in ("m00", "m01", "m02", "m10", "m11", "m12"))
    if not all(is_number(value) for value in values):
        return None
    return values  # type: ignore[return-value]


def gradient_angle(transform: object) -> float | None:
    """Угол линейного градиента в градусах CSS.

    Figma задаёт градиент матрицей преобразования, а CSS — углом, поэтому
    направление достаём из матрицы: это вектор первой оси градиента.
    """
    values = matrix(transform)
    if values is None:
        return None
    m00, m01, _, m10, m11, _ = values
    determinant = m00 * m11 - m01 * m10
    if determinant == 0:
        return None
    angle = math.degrees(math.atan2(m11 / determinant, m10 / determinant)) % 360
    return round(angle, 4)


def gradient_center(transform: object) -> tuple[float, float] | None:
    """Центр радиального градиента в процентах от размера фигуры."""
    values = matrix(transform)
    if values is None:
        return None
    m00, m01, m02, m10, m11, m12 = values
    determinant = m00 * m11 - m01 * m10
    if determinant == 0:
        return None
    x = (m11 * (0.5 - m02) - m01 * (0.5 - m12)) / determinant
    y = (m00 * (0.5 - m12) - m10 * (0.5 - m02)) / determinant
    return round(x * 100, 2), round(y * 100, 2)


def gradient_corner_angle(transform: object) -> float | None:
    """Начальный угол углового градиента в градусах CSS.

    У ``conic-gradient`` отсчёт идёт от направления «12 часов» по часовой
    стрелке, а у Figma матрица задаёт ту же начальную ось, что и у линейного
    градиента, — поэтому переиспользуем разбор линейного угла.
    """
    return gradient_angle(transform)


def gradient_stops(entries: object, resolve, warn=None, opacity: float = 1.0) -> list[str]:
    """Стопы градиента как текст CSS, отсортированные по позиции.

    У каждого стопа Figma хранит либо привязку к переменной (`colorVar`), либо
    сам цвет. Приоритет у переменной — тогда в CSS попадёт имя токена; если
    переменной нет в наших токенах, честно предупреждаем и берём сырой цвет.

    ``opacity`` — прозрачность всей краски-градиента: в Figma она лежит
    отдельным полем и относится к градиенту целиком, а в CSS прозрачность есть
    только у отдельных стопов, поэтому домножается на каждый из них. К стопам,
    взятым из токена, это не применяется: у токена своего значения прозрачности
    нет, подмешать к нему альфу в Sass нечем.

    ``resolve(key)`` возвращает ссылку на токен или ``None``.
    ``warn(key)`` вызывается, когда переменная не нашлась в токенах.
    """
    ordered: list[tuple[float, str]] = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        position = entry.get("position")
        position = float(position) if is_number(position) else 0.0

        color: str | None = None
        from_token = False
        key = alias_key(entry.get("colorVar"))
        if key is not None:
            color = resolve(key)
            from_token = color is not None
            if color is None and warn is not None:
                warn(key)
        if color is None and isinstance(entry.get("color"), dict):
            color = color_to_css(with_opacity(entry["color"], opacity))
        if color is None:
            continue
        if from_token and opacity < 1 and warn is not None:
            warn(
                f"прозрачность {number_to_css(to_float32(opacity))} на стоп из переменной "
                "не переносится"
            )
        ordered.append((position, f"{color} {number_to_css(round(position * 100, 2))}%"))

    ordered.sort(key=lambda item: item[0])
    return [text for _, text in ordered]


# ------------------------------------------------------------- краска -> CSS


def paint_opacity(paint: dict) -> float:
    """Прозрачность краски единым числом: отсутствие поля — это единица."""
    opacity = paint.get("opacity")
    return float(opacity) if is_number(opacity) else 1.0


def paint_visible(paint: dict) -> bool:
    """Включена ли краска: ``visible`` есть не у каждой записи, отсутствие — «да»."""
    visible = paint.get("visible")
    return True if visible is None else bool(visible)


def solid_color(paint: dict, resolve, warn=None) -> str | None:
    """Сплошная краска: ссылка на токен, либо «сырой» цвет.

    Если цвет привязан к переменной, а прозрачность краски меньше единицы —
    предупреждаем: у токена своего значения прозрачности нет, в CSS он попадёт
    таким, какой он есть, и полупрозрачность потеряется.
    """
    opacity = paint_opacity(paint)

    key = alias_key(paint.get("colorVar"))
    if key is not None:
        reference = resolve(key)
        if reference is None:
            if warn is not None:
                warn(f"переменная {key} не входит в токены")
            return None
        if opacity < 1:
            alpha = with_opacity(paint.get("color") or {}, opacity).get("a", opacity)
            return f"rgba({reference}, {number_to_css(alpha)})"
        return reference

    color = paint.get("color")
    if not isinstance(color, dict):
        if warn is not None:
            warn("у заливки нет цвета")
        return None
    return color_to_css(with_opacity(color, opacity))


def gradient_image(paint: dict, resolve, warn=None) -> str | None:
    """Градиент как ``linear-gradient``, ``radial-gradient`` или ``conic-gradient``.

    Угловой градиент Figma (`GRADIENT_ANGULAR`) ложится на ``conic-gradient``
    напрямую. Ромбовидный (`GRADIENT_DIAMOND`) в CSS аналога не имеет: форма
    распространения другая (по манхэттенскому расстоянию от центра, а не по
    углу), но угловая раскладка — ближайшее, что CSS умеет, поэтому он тоже
    рисуется через ``conic-gradient``, о чём честно сообщается.
    """
    paint_type = paint.get("type")
    entries = paint.get("stopsVar") or paint.get("stops") or []
    stops = gradient_stops(
        entries,
        resolve,
        (lambda key: warn(f"стоп градиента: переменная {key} не входит в токены")) if warn else None,
        paint_opacity(paint),
    )
    if not stops:
        if warn is not None:
            warn("у градиента нет стопов")
        return None

    transform = paint.get("transform")
    if paint_type == "GRADIENT_LINEAR":
        angle = gradient_angle(transform)
        if angle is None:
            if warn is not None:
                warn("не удалось определить угол градиента")
            return None
        head = f"linear-gradient(calc({number_to_css(angle)}deg + var(--figma-gradient-rotation, 0deg))"
    elif paint_type in ("GRADIENT_ANGULAR", "GRADIENT_DIAMOND"):
        if paint_type == "GRADIENT_DIAMOND" and warn is not None:
            warn("ромбовидный градиент в CSS заменён угловым (conic-gradient)")
        angle = gradient_corner_angle(transform)
        if angle is None:
            if warn is not None:
                warn("не удалось определить угол градиента")
            return None
        head = f"conic-gradient(from {number_to_css(angle)}deg"
    else:
        center = gradient_center(transform)
        if center is None:
            if warn is not None:
                warn("не удалось определить центр градиента")
            return None
        head = (
            f"radial-gradient(circle at {number_to_css(center[0])}% "
            f"{number_to_css(center[1])}%"
        )
    return f"{head}, {', '.join(stops)})"


def paint_image(paint: dict, resolve, warn=None) -> str | None:
    """Одна краска как CSS-слой: цвет, градиент или картинка."""
    paint_type = paint.get("type")
    if paint_type == "IMAGE":
        # У картинки нет своего цвета — URL выдаёт тот, кто её выгрузил.
        return image_url(paint, resolve, warn)
    if paint_type == "SOLID":
        return solid_color(paint, resolve, warn)
    if paint_type in ("GRADIENT_LINEAR", "GRADIENT_RADIAL", "GRADIENT_ANGULAR", "GRADIENT_DIAMOND"):
        return gradient_image(paint, resolve, warn)
    if warn is not None:
        warn(f"заливка {paint_type} в CSS не переносится")
    return None


def image_url(paint: dict, resolve, warn=None) -> str | None:
    """Краска IMAGE как ``url("...")``.

    Хэш картинки передаётся тем же ``resolve``: у стадий он означает «как из
    ключа получить ссылку». Для переменных это имя токена, для картинок — URL
    файла в статике; ключ здесь — хэш из краски.
    """
    image = paint.get("image")
    image = image if isinstance(image, dict) else {}
    raw = image.get("hash")
    if isinstance(raw, bytes):
        raw = raw.hex()
    if not isinstance(raw, str) or not raw:
        if warn is not None:
            warn("у заливки-картинки нет ссылки на файл")
        return None

    url = resolve(raw)
    if url is None:
        if warn is not None:
            warn(f"картинка {raw} не выгружена")
        return None
    return f'url("{url}")'


def paint_layers(paints: object, resolve, warn=None) -> list[str]:
    """CSS-слой на каждую видимую краску, снизу вверх (как их хранит Figma).

    Слоёв может быть больше, чем CSS-значений в `background-size` и подобных
    свойствах: у цвета и градиента размеров нет. CSS разбирает такие свойства с
    конца, привязываясь к слоям-картинкам, поэтому «лишние» слои с красками
    пропускать не нужно — они и так ничего не занимают.
    """
    layers: list[str] = []
    if not isinstance(paints, list):
        return layers
    for paint in paints:
        if not isinstance(paint, dict) or paint.get("visible") is False:
            continue
        layer = paint_image(paint, resolve, warn)
        if layer is not None:
            layers.append(layer)
    return layers


#: Как `imageScaleMode` из Figma ложится на свойства CSS для одной картинки.
#: ``None`` в третьей позиции — обычное центрирование, которое CSS делает сам;
#: пустая строка — положение считается отдельно, по матрице картинки.
IMAGE_MODES: dict[str, tuple[str, str, str | None]] = {
    "FILL": ("cover", "no-repeat", None),
    "FIT": ("contain", "no-repeat", None),
    "CROP": ("cover", "no-repeat", ""),
    "TILE": ("auto", "repeat", None),
    "STRETCH": ("100% 100%", "no-repeat", None),
}


def paint_scales(paints: object, warn=None) -> dict[str, str]:
    """Свойства размещения картинок для того же набора красок, что и `paint_layers`.

    Возвращает только те свойства, которые действительно пригодятся: если все
    картинки растягиваются на весь блок (`cover`) и повторяются по умолчанию,
    ничего не возвращается и CSS остаётся коротким. Порядок значений в
    `background-size` совпадает с порядком слоёв в `background`, а сами свойства
    применимы, только когда слоёв не меньше, чем значений.

    ``warn`` получает текст про режим, который в CSS переносится частично.
    """
    sizes: list[str] = []
    positions: list[str] = []
    repeats: list[str] = []
    for paint in paints if isinstance(paints, list) else []:
        if not isinstance(paint, dict) or paint.get("visible") is False:
            continue
        if paint.get("type") != "IMAGE":
            continue

        mode = paint.get("imageScaleMode")
        mode = mode if isinstance(mode, str) else "FILL"
        size, repeat, position = IMAGE_MODES.get(mode, IMAGE_MODES["FILL"])
        if mode not in IMAGE_MODES and warn is not None:
            warn(f"режим картинки {mode} неизвестен, берём FILL")
        sizes.append(size)
        repeats.append(repeat)
        if position is None:
            positions.append("50% 50%")
        elif position == "":
            positions.append(crop_position(paint, warn))
        else:
            positions.append(position)

    if not sizes:
        return {}

    return {
        "background-size": ", ".join(sizes),
        "background-repeat": ", ".join(repeats),
        "background-position": ", ".join(positions),
    }


#: Растяжение картинки внутри блока для режима CROP: сетка 3×3 из имён
#: положений CSS. Ключ — округлённые до десятых доли края блока: 0 — край
#: прижат к началу, 0.5 — по центру, 1 — к концу.
CROP_POSITIONS: dict[tuple[float, float], str] = {
    (0.0, 0.0): "left top",
    (0.5, 0.0): "center top",
    (1.0, 0.0): "right top",
    (0.0, 0.5): "left center",
    (0.5, 0.5): "center center",
    (1.0, 0.5): "right center",
    (0.0, 1.0): "left bottom",
    (0.5, 1.0): "center bottom",
    (1.0, 1.0): "right bottom",
}


def crop_position(paint: dict, warn=None) -> str:
    """Положение картинки для режима CROP по её `transform`.

    В Figma CROP сдвигает картинку матрицей, а в CSS это ближайшее из девяти
    положений: произвольный сдвиг на проценты CSS выражает только через
    `background-position` с нецелыми значениями, и тогда картинка перестаёт
    совпадать с макетом при другом размере блока. Если сдвиг не опознан,
    возвращается центр — это то же, что и по умолчанию.
    """
    matrix = paint.get("transform")
    if not isinstance(matrix, list) or len(matrix) < 2:
        return "center center"

    x = matrix[0][2] if isinstance(matrix[0], list) and len(matrix[0]) > 2 else 0.0
    y = matrix[1][2] if isinstance(matrix[1], list) and len(matrix[1]) > 2 else 0.0
    key = (round(to_float32(x), 1), round(to_float32(y), 1))
    if key not in CROP_POSITIONS and warn is not None:
        warn(f"сдвиг картинки ({x}, {y}) не опознан, берём центр")
    return CROP_POSITIONS.get(key, "center center")


def blend_modes(paints: object, warn=None) -> str | None:
    """`background-blend-mode`, если хотя бы одна краска накладывается не обычно.

    `mix-blend-mode` меняет смешивание всего блока и потому к заливкам не
    подходит: в Figma режим задан отдельной краске, а `background-blend-mode`
    смешивает именно слои фона между собой.
    """
    modes: list[str] = []
    seen = False
    for paint in paints if isinstance(paints, list) else []:
        if not isinstance(paint, dict) or paint.get("visible") is False:
            continue
        if paint_image_mode(paint) is None:
            continue
        seen = True
        mode = paint.get("blendMode")
        modes.append(normalize_blend_mode(mode) if isinstance(mode, str) else "normal")

    if not seen or all(mode == "normal" for mode in modes):
        return None
    return ", ".join(modes)


def paint_image_mode(paint: dict) -> str | None:
    """Вид краски (`SOLID`, `GRADIENT_*`, `IMAGE`) — только для известных CSS."""
    paint_type = paint.get("type")
    if paint_type in ("SOLID", "GRADIENT_LINEAR", "GRADIENT_RADIAL", "IMAGE"):
        return paint_type
    return None


def normalize_blend_mode(mode: str) -> str:
    """Режим наложения Figma как значение CSS (`DARKEN` -> `darken`)."""
    lowered = mode.lower()
    return lowered if lowered != "pass_through" else "normal"


def shadow_css(effects: object, resolve, warn=None) -> list[str]:
    """Тени Figma как слои ``box-shadow``, в том же порядке, что и в файле.

    Внутренняя тень в CSS записывается словом ``inset`` и переносится без
    потерь, поэтому предупреждаем только про эффекты другого рода.
    """
    shadows: list[str] = []
    for effect in effects if isinstance(effects, list) else []:
        if not isinstance(effect, dict) or effect.get("visible") is False:
            continue
        effect_type = effect.get("type")
        if effect_type not in ("DROP_SHADOW", "INNER_SHADOW"):
            if warn is not None:
                warn(f"эффект {effect_type} в box-shadow не переносится")
            continue

        color: str | None = None
        key = alias_key(effect.get("colorVar"))
        if key is not None:
            color = resolve(key)
            if color is None and warn is not None:
                warn(f"цвет тени: переменная {key} не входит в токены")
        if color is None and isinstance(effect.get("color"), dict):
            color = color_to_css(effect["color"])
        if color is None:
            if warn is not None:
                warn("цвет тени: значение не задано")
            continue

        offset = effect.get("offset")
        offset = offset if isinstance(offset, dict) else {}
        x = offset.get("x")
        y = offset.get("y")
        radius = effect.get("radius")
        spread = effect.get("spread")

        parts = ["inset"] if effect_type == "INNER_SHADOW" else []
        parts.append(f"{number_to_css(x)}px" if is_number(x) else "0px")
        parts.append(f"{number_to_css(y)}px" if is_number(y) else "0px")
        parts.append(f"{number_to_css(radius)}px" if is_number(radius) else "0px")
        if is_number(spread) and spread:
            parts.append(f"{number_to_css(spread)}px")
        parts.append(color)
        shadows.append(" ".join(parts))

    return shadows
