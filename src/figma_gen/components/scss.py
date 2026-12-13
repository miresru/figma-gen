"""Сборка SCSS-файлов для компонентов Figma.

Каждый компонент из ``.fig`` (узел типа SYMBOL) превращается в отдельный
партиал ``_<block>.scss`` внутри каталога ``components_dir``. Рядом кладётся
агрегатор ``_index.scss``, подключающий все компоненты сразу, — чтобы в
``main.scss`` человеку достаточно было написать одну строку
``@use 'components';``.

Варианты компонента (``State=Hover``, ``Size=Large`` и так далее) печатаются
как модификаторы: базовый вариант даёт основной класс и все свойства, а
остальные варианты — только те свойства, которые от базового отличаются.
Так у каждого варианта в CSS лежит ровно то, что его действительно меняет,
и человеку не приходится сравнивать варианты глазами.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from .. import config
from ..assets import Manifest, export as export_images, scan as scan_images
from ..config import display
from ..paint import (alias_key, background_properties, first_visible, gradient_image,
                     guid_text, is_number, paint_layers, shadow_css,
                     solid_color)
from ..source.figfile import FigFile
from ..source.model import Model, guid_key
from ..text import bound, consumed_fields, text_declarations
from ..tokens.index import TokenIndex
from ..tokens.naming import normalize
from ..tokens.render import file_header, write_scss
from ..tokens.values import number_to_css
from .model import Component, Node, Variant, from_changes, slug
from .svg import VECTOR_PAINTS, has_paths

# ---------------------------------------------------------------------------
# Таблицы перевода значений Figma в CSS
# ---------------------------------------------------------------------------

# stackMode: направление гибкой раскладки. GRID отдельно — в CSS это не
# гибкая раскладка, и переносить её один-в-один нельзя.
STACK_MODE = {"HORIZONTAL": "row", "VERTICAL": "column"}

# stackPrimaryAlignItems: распределение по главной оси.
STACK_JUSTIFY = {
    "MIN": "flex-start",
    "CENTER": "center",
    "MAX": "flex-end",
    "BASELINE": "baseline",
    "SPACE_BETWEEN": "space-between",
    "SPACE_AROUND": "space-around",
    "SPACE_EVENLY": "space-between",  # Сохранённое значение Figma для распределения по краям.
    "SPACE_EVENLY_CSS": "space-evenly",
}

# stackCounterAlignItems: выравнивание по поперечной оси. Растягивающих
# значений в Figma нет, поэтому таблица короче.
STACK_ALIGN = {
    "MIN": "flex-start",
    "CENTER": "center",
    "MAX": "flex-end",
    "BASELINE": "baseline",
    "STRETCH": "stretch",
}

# Отступы. У Figma две системы полей: по сторонам (stackPadding… ) и по осям
# (stackHorizontalPadding / stackVerticalPadding). Побеждает более точная —
# сторона, затем ось.
SIDES = ("TOP", "RIGHT", "BOTTOM", "LEFT")
SIDE_FIELD = {side: "stackPadding" + side.title() for side in SIDES}
AXIS_FIELD = {
    "TOP": "stackVerticalPadding",
    "RIGHT": "stackHorizontalPadding",
    "BOTTOM": "stackVerticalPadding",
    "LEFT": "stackHorizontalPadding",
}

# Раскладка повёрнута: у горизонтальной главная ось — ширина, у вертикальной —
# высота. Пары «(CSS-свойство, ключ в size)».
AXIS = {
    "VERTICAL": {"primary": ("height", "y"), "counter": ("width", "x")},
    "HORIZONTAL": {"primary": ("width", "x"), "counter": ("height", "y")},
}

CORNERS = ("TopLeft", "TopRight", "BottomRight", "BottomLeft")


# ---------------------------------------------------------------------------
# Мелкие помощники
# ---------------------------------------------------------------------------

def token_prefix(directory: Path | None = None) -> str:
    """Путь от каталога компонентов к каталогу токенов — для строк ``@use``."""
    return config.scss_path(directory or config.COMPONENTS_DIR, config.GENERATED_TOKENS_DIR)


def guid_of(binding: object) -> str | None:
    """Ключ переменной Figma из привязки любого вида.

    Поле-спутник ``…Var`` хранит либо GUID как есть, либо обёртку с ключом
    ``guid`` — умеем и то и другое.
    """
    key = alias_key(binding)
    if key is not None:
        return key
    if isinstance(binding, dict):
        value = binding.get("value", binding)
        if isinstance(value, dict):
            alias = value.get("alias", value)
            if isinstance(alias, dict) and alias.get("assetRef"):
                return guid_key(alias["assetRef"])
    return guid_text(binding)


def property_of(declaration: str) -> str:
    """Имя свойства из строки декларации ``"имя: значение;"``."""
    return declaration.split(":", 1)[0].strip()


def collapse(values: list[str]) -> str:
    """Свёртка четырёх сторон в короткую запись ``padding``.

    Сравниваем готовые строки, а не числа: ``16px`` и ``#{$var}px`` — разные
    записи одного смысла, и сворачивать их нельзя, не зная значений.
    """
    top, right, bottom, left = values
    if top == right == bottom == left:
        return top
    if top == bottom and right == left:
        return f"{top} {right}"
    if right == left:
        return f"{top} {right} {bottom}"
    return f"{top} {right} {bottom} {left}"


def node_path(root: Node, node: Node) -> str:
    """Путь узла внутри компонента.

    У вариантов одного набора структура одинаковая, поэтому путь — надёжный
    ключ, по которому элемент базового варианта находится в остальных.
    Одинаковые имена различаем порядковым номером.
    """
    parts: list[str] = []
    current: Node | None = node
    while current is not None and current is not root:
        parent = current.parent
        base = slug(current.name) or current.type.lower()
        position = 0
        if parent is not None:
            seen = 0
            for child in parent.children:
                if (slug(child.name) or child.type.lower()) == base:
                    seen += 1
                    if child is current:
                        position = seen
        parts.append(base if position <= 1 else f"{base}-{position}")
        current = parent
    parts.reverse()
    return "/".join(parts)


# ---------------------------------------------------------------------------
# Отрисовка одного компонента
# ---------------------------------------------------------------------------

class Renderer:
    """Свойства одного компонента Figma, разложенные по CSS-селекторам."""

    def __init__(self, component: Component, model: Model, *,
                 images: Manifest | None = None, directory: Path | None = None,
                 includes: dict[str, str] | None = None) -> None:
        self.component = component
        self.model = model
        self.uses_sass_math = False
        self.uses_local_fonts = False
        self.fonts_dir = config.GENERATED_TOKENS_DIR.parent
        font_file = self.fonts_dir / "_fonts.scss"
        font_source = font_file.read_text(encoding="utf-8-sig") if font_file.is_file() else ""
        self.local_fonts = {
            normalize(name): f"atlen-fonts.${name}"
            if re.search(rf"(?m)^\s*\${re.escape(name)}\s*:", font_source)
            else f'"{name}"'
            for name in re.findall(r"""font-family\s*:\s*['"]([\w-]+)['"]\s*;""", font_source)
        }
        self.font_classes = set(re.findall(r"(?m)^\s*\.([\w-]+)\s*\{", font_source))
        # Свой индекс токенов на каждый компонент: в него попадают только те
        # файлы токенов, на которые компонент действительно ссылается, — из
        # этого списка получаются строки ``@use``.
        self.tokens = TokenIndex(model)
        self.images = images if images is not None else scan_images()
        self.directory = directory
        self.includes = includes or {}
        self.warnings: list[str] = []
        self.taken: set[str] = set()
        self.classes: dict[str, str] = {}

    # ------------------------------------------------------- сообщения

    def warn(self, node: Node, message: str) -> None:
        self.warnings.append(f"{self.component.name} / {node.name}: {message}")

    def warner(self, node: Node):
        """Предупреждения одного узла простой функцией — формат общих модулей."""
        return lambda message: self.warn(node, message)

    # ------------------------------------------------- величины с токенами

    def consumed(self, node: Node, field: str, label: str) -> str | None:
        """Величина поля, привязанная к переменной картой потребления.

        В карте имена полей записаны через подчёркивания и в верхнем регистре
        (``STACK_PADDING_LEFT``), а в узле поля зовутся верблюдом без
        подчёркиваний (``stackPaddingLeft``). Поэтому имена сравниваем
        «сплющенными»: без подчёркиваний, в одном регистре.
        """
        flat = field.replace("_", "").upper()
        for key, data in consumed_fields(node.change).items():
            if key.replace("_", "").upper() == flat:
                variable = guid_of(data)
                if variable and variable.startswith("asset:"):
                    reference = self.tokens.library_length(variable)
                    if reference is None:
                        self.warn(node, f'{label}: не найдена библиотечная длина {variable}')
                    return reference
                return bound(self.tokens, self.warner(node), data, label, "px")
        return None

    def paired(self, node: Node, field: str, label: str) -> str | None:
        """Величина поля, привязанная к переменной полем-спутником ``…Var``."""
        binding = node.get(field + "Var")
        key = guid_of(binding) if binding is not None else None
        if key is None:
            return None
        reference = self.tokens.reference(key, "px") or self.tokens.library_length(key)
        if reference is None:
            self.warn(node, f'"{label}": переменная {key} не входит в токены')
        return reference

    def measure(self, node: Node, field: str, label: str, zero: bool = True) -> str | None:
        """Значение величины: сначала токен, затем сырое число Figma.

        ``zero=False`` — ноль не печатаем: у ``gap`` и обводки он означает
        «свойства нет», и мёртвая декларация только мешает.
        """
        reference = self.consumed(node, field, label)
        if reference is None:
            reference = self.paired(node, field, label)
        if reference is not None:
            return reference
        value = node.get(field)
        if not is_number(value):
            return None
        if value == 0:
            return "0" if zero else None
        return f"{number_to_css(value)}px"

    # --------------------------------------------------------- отступы

    def padding_side(self, node: Node, side: str) -> str | None:
        text = self.measure(node, SIDE_FIELD[side], SIDE_FIELD[side])
        if text is not None:
            return text
        axis = AXIS_FIELD[side]
        return self.measure(node, axis, axis)

    def padding(self, node: Node) -> list[str]:
        values = [self.padding_side(node, side) for side in SIDES]
        if all(value is None for value in values):
            return []
        # Сторона без значения внутри раскладки — это честный ноль.
        filled = [value if value is not None else "0" for value in values]
        return [f"padding: {collapse(filled)};"]

    # -------------------------------------------------------- раскладка

    def stack(self, node: Node) -> list[str]:
        lines: list[str] = []
        mode = node.get("stackMode")
        if mode == "GRID":
            self.warn(node, "раскладка GRID в CSS не переносится")
        elif mode in STACK_MODE:
            lines.append("display: flex;")
            lines.append(f"flex-direction: {STACK_MODE[mode]};")
            wrap = node.get("stackWrap") == "WRAP"
            lines.append("flex-wrap: wrap;" if wrap else "flex-wrap: nowrap;")
            if wrap:
                align_content = node.get("stackCounterAlignContent")
                lines.append(f"align-content: {STACK_JUSTIFY.get(align_content, 'flex-start')};")
        else:
            return lines
        if any(child.get("stackPositioning") == "ABSOLUTE" for child in node.children):
            lines.append("position: relative;")
        justify = STACK_JUSTIFY.get(node.get("stackPrimaryAlignItems"), "flex-start")
        if justify is not None:
            lines.append(f"justify-content: {justify};")
        align = STACK_ALIGN.get(node.get("stackCounterAlignItems"), "flex-start")
        if align is not None:
            lines.append(f"align-items: {align};")
        for field in ("stackSpacing", "stackSpacingBetween"):
            gap = self.measure(node, field, "промежуток раскладки")
            if gap is not None:
                lines.append(f"gap: {gap};")
                break
        if wrap:
            gap = self.measure(node, "stackCounterSpacing", "промежуток между рядами")
            if gap is not None:
                property_name = "row-gap" if mode == "HORIZONTAL" else "column-gap"
                lines.append(f"{property_name}: {gap};")
        return lines

    def sizes(self, node: Node) -> list[str]:
        """Перевод размера по каждой оси с учётом правил родителя."""
        mode = node.get("stackMode")
        parent_mode = node.parent.get("stackMode") if node.parent else None
        is_master = node.type == "SYMBOL"
        parent_axes = AXIS.get(parent_mode) if not is_master else None
        absolute = bool(parent_axes and node.get("stackPositioning") == "ABSOLUTE")
        axes = AXIS.get(mode)
        dimensions = {prop: self.measure(node, prop, prop) for prop in ("width", "height")}
        if (
            axes is None and parent_axes is None
            and node.type not in ("TEXT", "INSTANCE")
            and not any(dimensions.values())
        ):
            return self.size_limits(node)

        size = node.get("size") or {}
        lines: list[str] = []
        filled = set()
        clear_min = None
        if parent_axes and absolute:
            transform = node.get("transform") or {}
            lines.append("position: absolute;")
            for property_name, key in (("left", "m02"), ("top", "m12")):
                value = transform.get(key)
                if is_number(value):
                    lines.append(f"{property_name}: {number_to_css(value)}px;")
        elif parent_axes:
            grow = node.get("stackChildPrimaryGrow")
            stretch = node.get("stackChildAlignSelf") == "STRETCH"
            if is_number(grow) and grow > 0:
                primary, key = parent_axes["primary"]
                filled.add(primary)
                clear_min = (primary, key)
                lines.append(f"flex: {number_to_css(grow)} 1 0px;")
            else:
                lines.append("flex: 0 0 auto;")
            if stretch:
                filled.add(parent_axes["counter"][0])
            lines.append(f"align-self: {'stretch' if stretch else 'auto'};")

        sizing = {}
        if axes:
            sizing = {axes["primary"][0]: node.get("stackPrimarySizing"),
                      axes["counter"][0]: node.get("stackCounterSizing")}
        text_mode = node.get("textAutoResize")
        lines.append("box-sizing: border-box;")
        for property_name, key in (("width", "x"), ("height", "y")):
            if property_name in filled:
                lines.append(f"{property_name}: auto;")
                continue
            reference = dimensions[property_name]
            if reference is not None:
                lines.append(f"{property_name}: {reference};")
                continue
            hug = (axes is not None and sizing[property_name] != "FIXED")
            if axes and sizing[property_name] is None and property_name == axes["counter"][0]:
                if any(child.get("stackChildAlignSelf") == "STRETCH" for child in node.children):
                    hug = False
            if node.type == "TEXT":
                hug = text_mode == "WIDTH_AND_HEIGHT" or (
                    property_name == "height" and text_mode == "HEIGHT"
                )
            value = size.get(key)
            if hug:
                lines.append(f"{property_name}: fit-content;")
            elif is_number(value):
                lines.append(f"{property_name}: {number_to_css(value)}px;")
        lines.extend(self.size_limits(node, clear_min))
        return lines

    @staticmethod
    def size_limits(node: Node, clear_min: tuple[str, str] | None = None) -> list[str]:
        lines = []
        for prefix, field in (("min", "minSize"), ("max", "maxSize")):
            size = node.get(field) or {}
            for property_name, key in (("width", "x"), ("height", "y")):
                value = size.get(key)
                if is_number(value) and value >= 0:
                    lines.append(f"{prefix}-{property_name}: {number_to_css(value)}px;")
                elif prefix == "min" and clear_min == (property_name, key):
                    lines.append(f"min-{property_name}: 0;")
        return lines
    # --------------------------------------------------------- оформление

    def radius(self, node: Node) -> list[str]:
        """Скругление углов: по углам, если они разные, иначе одним числом."""
        values = [
            self.measure(node, f"rectangle{corner}CornerRadius", corner)
            for corner in CORNERS
        ]
        if all(value is not None for value in values) and any(value != "0" for value in values):
            return [f"border-radius: {collapse(values)};"]
        if uniform := self.measure(node, "cornerRadius", "скругление", zero=False):
            return [f"border-radius: {uniform};"]
        return []

    def background(self, node: Node) -> list[str]:
        paints = node.get("fillPaints")
        style = self.model.style(node.get("styleIdForFill"))
        if style is not None and style.node.get("fillPaints") is not None:
            paints = style.node["fillPaints"]
        symbol = node.get("symbolData") or {}
        master = node.symbol_key()
        if master:
            for override in symbol.get("symbolOverrides") or []:
                path = (override.get("guidPath") or {}).get("guids") or []
                if "fillPaints" in override and tuple(map(guid_key, path)) == (master,):
                    paints = override["fillPaints"]
        if not paints:
            return []
        layers = [layer for layer in paint_layers(paints, self.resolve_paint, self.warner(node)) if layer]
        if not layers:
            return []
        # paint_layers идёт снизу вверх, а в CSS первый слой — самый верхний.
        lines = [f"background: {', '.join(reversed(layers))};"]
        lines.extend(background_properties(paints, self.warner(node)))
        return lines

    def resolve_paint(self, key: str) -> str | None:
        """Что означает ключ краски в CSS: токен для переменной, URL для картинки.

        Figma связывает краску с переменной через ``colorVar``, а картинку — через
        хэш самого изображения. Сюда и то и другое приходит одной строкой, поэтому
        сначала спрашиваем индекс токенов, затем ведомость выгруженных картинок.
        """
        reference = self.tokens.reference(key)
        if reference is not None:
            return reference
        return self.images.url(key, config.IMAGES_URL)

    def text_color(self, node: Node) -> list[str]:
        paint = first_visible(node.get("fillPaints"))
        if paint is None:
            return []
        color = solid_color(paint, self.tokens.reference, self.warner(node))
        if color is None:
            return []
        return [f"color: {color};"]

    def border(self, node: Node) -> list[str]:
        style = self.model.style(node.get("styleIdForStrokeFill"))
        paints = style.node.get("fillPaints") if style is not None else None
        if paints is None:
            paints = node.get("strokePaints")
        paint = first_visible(paints)
        if paint is None:
            return []

        width = self.measure(node, "strokeWeight", "толщина обводки", zero=False)
        if node.get("borderStrokeWeightsIndependent"):
            widths = [
                self.measure(node, f"border{side.title()}Weight", side, zero=False) or "0"
                for side in SIDES
            ]
        else:
            widths = [width or "0"] * len(SIDES)
        if all(value == "0" for value in widths):
            return []
        if paint.get("type") in {"GRADIENT_LINEAR", "GRADIENT_RADIAL", "GRADIENT_ANGULAR", "GRADIENT_DIAMOND"}:
            gradient = gradient_image(paint, self.tokens.reference, self.warner(node))
            if gradient is None:
                return []
            lines = [
                f"--figma-border-image: #{{{gradient}}};",
                f"--figma-border-widths: {collapse(widths)};",
            ]
            if node.get("stackPositioning") != "ABSOLUTE":
                lines.append("position: relative;")
            alignment = node.get("strokeAlign")
            if alignment in {"OUTSIDE", "CENTER"}:
                ratio = "1" if alignment == "OUTSIDE" else "0.5"
                outsets = [f"calc(-{ratio} * {value})" if value != "0" else "0" for value in widths]
                clip_widths = [
                    f"calc({ratio} * {value})" if value != "0" else "0px" for value in widths
                ]
                clip_margin = (
                    clip_widths[0] if len(set(clip_widths)) == 1
                    else f"max({', '.join(clip_widths)})"
                )
                lines.extend([
                    f"--figma-border-outset: {collapse(outsets)};",
                    f"--figma-border-clip-margin: {clip_margin};",
                ])
            else:
                lines.append("--figma-border-outset: 0;")
            if alignment != "OUTSIDE" and node.get("bordersTakeSpace"):
                for side, side_width in zip(SIDES, widths):
                    if side_width != "0":
                        padding = self.padding_side(node, side) or "0px"
                        if padding == "0":
                            padding = "0px"
                        if alignment == "CENTER":
                            side_width = f"calc(0.5 * {side_width})"
                        lines.append(f"padding-{side.lower()}: calc({padding} + {side_width});")
            return lines
        if paint.get("type") != "SOLID":
            self.warn(node, f"обводка {paint.get('type')} в CSS не переносится")
            return []
        color = solid_color(paint, self.tokens.reference, self.warner(node))
        if color is None:
            return []
        if node.get("borderStrokeWeightsIndependent"):
            return [
                f"border-{side.lower()}: {side_width} solid {color};"
                for side, side_width in zip(SIDES, widths)
                if side_width != "0"
            ]
        return [f"border: {width} solid {color};"]

    def blur(self, node: Node, effect: dict) -> str | None:
        binding = effect.get("radiusVar")
        key = guid_of(binding) if binding is not None else None
        if key is not None:
            reference = self.tokens.reference(key, "px")
            if reference is not None:
                return reference
            self.warn(node, f'радиус размытия: переменная {key} не входит в токены')
        radius = effect.get("radius")
        if is_number(radius) and radius:
            return f"{number_to_css(radius)}px"
        return None

    def effects(self, node: Node) -> list[str]:
        effects = node.get("effects")
        if effects is None:
            style = self.model.style(node.get("styleIdForEffect"))
            effects = style.node.get("effects") if style is not None else None
        if not effects:
            return []
        lines: list[str] = []
        for effect in effects:
            if not isinstance(effect, dict):
                continue
            if effect.get("visible") is False:
                continue
            kind = effect.get("type")
            if kind in ("DROP_SHADOW", "INNER_SHADOW"):
                layers = shadow_css([effect], self.tokens.reference, self.warner(node))
                layers = [layer for layer in layers if layer]
                if layers:
                    # Тень в Figma и в CSS одинаковая: смещение, размытие,
                    # растяжение, цвет — тот же порядок.
                    lines.append(f"box-shadow: {', '.join(layers)};")
            elif kind == "LAYER_BLUR":
                radius = self.blur(node, effect)
                if radius is not None:
                    lines.append(f"filter: blur({radius});")
            elif kind == "BACKGROUND_BLUR":
                radius = self.blur(node, effect)
                if radius is not None:
                    lines.append(f"backdrop-filter: blur({radius});")
            else:
                self.warn(node, f"эффект {kind} в CSS не переносится")
        return lines

    # ------------------------------------------------------ все свойства

    def typography_style_name(self, node: Node) -> str:
        if node.type != "TEXT":
            return ""
        style = self.model.style(node.get("styleIdForText"))
        return normalize(style.name.replace("/", "-")) if style is not None else ""

    def typography_class(self, node: Node) -> str:
        name = self.typography_style_name(node)
        return name if name in self.font_classes else ""

    def local_font(self, node: Node) -> str | None:
        binding = consumed_fields(node.change).get("FONT_FAMILY")
        key = guid_of(binding)
        name = (
            self.tokens.value_of(key) if binding is not None
            else (node.get("fontName") or {}).get("family")
        )
        matched = self.local_fonts.get(normalize(name)) if isinstance(name, str) else None
        if matched is None:
            if name:
                self.warn(node, f'шрифт «{name}» не описан в _fonts.scss')
            elif binding is not None:
                self.warn(node, f'не удалось определить локальное семейство по переменной {key or "без ID"}')
            return None
        self.uses_local_fonts = True
        return self.tokens.reference(key) if binding is not None else matched

    def declarations(self, node: Node) -> list[str]:
        """Полный список деклараций узла в порядке, удобном для чтения."""
        if node.get("visible") is False:
            # Скрытый узел занимает место только в Figma-раскладке; в CSS его
            # место должен отдать тот, кто им управляет, — прячем целиком.
            return ["display: none;"]
        lineage = []
        current = node
        while current is not None:
            lineage.append(current)
            current = current.parent
        modes = {}
        for ancestor in reversed(lineage):
            entries = (ancestor.get("variableModeBySetMap") or {}).get("entries", [])
            for entry in entries:
                modes[guid_key(entry.get("variableSetID"))] = guid_key(entry.get("variableModeID"))
        self.tokens.active_modes = modes
        lines: list[str] = []
        lines += self.stack(node)
        lines += self.padding(node)
        lines += self.sizes(node)
        lines += self.radius(node)
        if node.type == "TEXT":
            lines += self.text_color(node)
            if self.typography_class(node):
                self.uses_local_fonts = True
            else:
                if style_name := self.typography_style_name(node):
                    self.warn(node, f'для текстового стиля нет правила .{style_name} в _fonts.scss')
                family = self.local_font(node)
                lines += text_declarations(
                    node.change, self.tokens, self.warner(node),
                    family=family, include_family=family is not None,
                )
        else:
            if has_paths(node):
                for geometry, paint_field, property_name in VECTOR_PAINTS:
                    paint = first_visible(node.get(paint_field))
                    if node.get(geometry) and paint and paint.get("type") == "SOLID":
                        key = alias_key(paint.get("colorVar"))
                        reference = self.tokens.reference(key)
                        if reference is not None:
                            lines.append(f"{property_name}: #{{{reference}}};")
            elif node.is_glyph():
                # Иконка внутри кнопки берёт цвет хозяина: переопределение
                # цвета на уровне инстанса — это уже этап вёрстки, а не
                # свойство самого компонента-иконки.
                lines.append("fill: currentColor;")
            else:
                lines += self.background(node)
            if not has_paths(node):
                lines += self.border(node)
            lines += self.effects(node)
            if any(line.startswith("--figma-border-clip-margin:") for line in lines):
                for index, line in enumerate(lines):
                    if line.startswith("backdrop-filter:"):
                        # Обходной приём для визуального совпадения с Figma:
                        # размытие должно захватывать всю пилюлю до внешнего края обводки.
                        lines[index] = line.replace("backdrop-filter:", "--figma-border-blur:", 1)
                        lines.append("isolation: isolate;")
                        break
            if node.get("frameMaskDisabled") is False:
                if any(line.startswith("--figma-border-clip-margin:") for line in lines):
                    lines.extend(["overflow: clip;", "overflow-clip-margin: var(--figma-border-clip-margin);"])
                else:
                    lines.append("overflow: hidden;")
        return lines

    # ------------------------------------------------- элементы варианта

    def elements(self, variant: Variant) -> dict[str, Node]:
        """Узлы варианта, кроме корня, разложенные по путям внутри компонента."""
        found: dict[str, Node] = {}
        for node in variant.root.walk():
            if node is variant.root or node.key in self.includes:
                continue
            found[node_path(variant.root, node)] = node
        return found

    def map_classes(self) -> None:
        """Выдать имена классов всем элементам по базовому варианту.

        Имена считаются один раз и по базовому варианту: у остальных вариантов
        те же элементы обязаны называться так же, иначе CSS не совпадёт.
        """
        for path, node in self.elements(self.component.base).items():
            self.classes[path] = self.component.element(node, self.taken)

    def difference(self, node: Node, reference: dict[str, str]) -> list[str]:
        """Только то, чем узел отличается от базового.

        Сравниваем целые строки деклараций, а не имена свойств: важно поймать
        и смену значения тоже.
        """
        lines = self.declarations(node)
        properties = {property_of(line) for line in lines}
        result = [line for line in lines if reference.get(property_of(line)) != line]
        if reference.get("display") == "display: none;" and "display" not in properties:
            # Базовый вариант узел прятал, а этот показывает — надо явно
            # вернуть ему раскладку.
            if node.type == "TEXT":
                visible = "inline"
            else:
                visible = "flex" if node.get("stackMode") in STACK_MODE else "block"
            result.append(f"display: {visible};")
        return result

    def svg_dimensions(self, change: dict) -> list[str]:
        """Перевести привязки размера SVG в пиксели макета."""
        fields = consumed_fields(change)
        sizes = []
        for field in ("WIDTH", "HEIGHT"):
            key = guid_of(fields.get(field))
            if not (value := self.tokens.reference(key, "px")):
                continue
            if self.tokens.own_units.get(key) == "rem":
                self.uses_sass_math = True
                value = f"math.div({value[2:-1]}, 1rem) * 16px"
            sizes.append(f"{field.lower()}: {value};")
        return sizes

    def svg_overrides(self, node: Node, selector: str) -> list[tuple[str, list[str]]]:
        """Применить размеры и цвет векторов к конкретному инстансу."""
        overrides = {}
        for item in (node.get("symbolData") or {}).get("symbolOverrides") or []:
            path = tuple(map(guid_key, (item.get("guidPath") or {}).get("guids") or []))
            if path:
                overrides.setdefault(path, {}).update(item)

        blocks = []
        for path, item in overrides.items():
            replacement = guid_key(item.get("overriddenSymbolID"))
            if not replacement:
                for change in self.model.changes:
                    if guid_key(change.get("guid")) == path[-1]:
                        replacement = guid_key((change.get("symbolData") or {}).get("symbolID"))
                        break
            if replacement and (sizes := self.svg_dimensions(item)):
                blocks.append((f'{selector} svg[data-figma-node="{replacement}"]', sizes))
            paint = first_visible(item.get("fillPaints"))
            if paint and paint.get("type") == "SOLID":
                color = solid_color(paint, self.tokens.reference, self.warner(node))
                if color:
                    blocks.append((f'{selector} path[data-figma-node="{path[-1]}"]', [f"fill: {color};"]))
        return blocks

    def blocks(self) -> list[tuple[str, list[str]]]:
        """Все селекторы компонента с их декларациями."""
        component = self.component
        base = component.base
        self.map_classes()
        base_elements = self.elements(base)

        blocks: list[tuple[str, list[str]]] = []
        base_root = {property_of(line): line for line in self.declarations(base.root)}
        declarations = self.declarations(base.root)
        if declarations:
            blocks.append((f".{component.block}", declarations))

        base_parts: dict[str, dict[str, str]] = {}
        for path, node in base_elements.items():
            base_parts[path] = {property_of(line): line for line in self.declarations(node)}
        for path, class_name in self.classes.items():
            declarations = list(base_parts[path].values())
            if declarations:
                selector = f".{class_name}"
                if base_elements[path].type == "INSTANCE":
                    selector = f".{component.block} {selector}"
                blocks.append((selector, declarations))
                if base_elements[path].type == "INSTANCE":
                    self.declarations(base_elements[path])
                    if sizes := self.svg_dimensions(base_elements[path].change):
                        blocks.append((f".{component.block} svg.{class_name}", sizes))
                    blocks.extend(self.svg_overrides(base_elements[path], selector))

        for variant in component.variants:
            if variant.root is base.root:
                continue
            selector = component.selector_of(variant)
            declarations = self.difference(variant.root, base_root)
            if declarations:
                blocks.append((selector, declarations))
            elements = self.elements(variant)
            for path, class_name in self.classes.items():
                node = elements.get(path)
                if node is None:
                    self.warn(variant.root, f"в варианте нет элемента «{path}»")
                    continue
                declarations = self.difference(node, base_parts[path])
                if declarations:
                    blocks.append((f"{selector} .{class_name}", declarations))
        return blocks

    def render(self) -> str:
        # Сначала раскладка, потом @use: список токенов наполняется как раз
        # во время разбора свойств.
        blocks = self.blocks()
        lines = file_header(f'Компонент Figma — "{self.component.name}".')
        modules = sorted(self.tokens.used_modules)
        if self.uses_sass_math:
            lines.append('@use "sass:math";')
        if self.uses_local_fonts:
            prefix = config.scss_path(self.directory or config.COMPONENTS_DIR, self.fonts_dir)
            lines.append(f'@use "{prefix}fonts" as atlen-fonts;')
        if modules:
            prefix = token_prefix(self.directory)
            lines += [f'@use "{prefix}{module}" as *;' for module in modules]
            lines.append("")
        if self.tokens.library_lengths:
            if lines[-1]:
                lines.append("")
            lines.extend(
                f"${name}: {value};" for name, value in sorted(self.tokens.library_lengths.items())
            )
            lines.append("")
        for selector, declarations in blocks:
            lines.append(f"{selector} {{")
            lines += [f"  {line}" for line in declarations]
            lines.append("}")
            lines.append("")
            if any(line.startswith("--figma-border-blur:") for line in declarations):
                lines.extend([
                    f"{selector}::before {{",
                    '  content: "";',
                    "  position: absolute;",
                    "  z-index: -1;",
                    "  inset: var(--figma-border-outset, 0);",
                    "  border-radius: inherit;",
                    "  backdrop-filter: var(--figma-border-blur);",
                    "  pointer-events: none;",
                    "}",
                    "",
                ])
            if any(line.startswith("--figma-border-image:") for line in declarations):
                lines.extend([
                    f"{selector}::after {{",
                    '  content: "";',
                    "  position: absolute;",
                    "  inset: var(--figma-border-outset, 0);",
                    "  border-radius: inherit;",
                    "  padding: var(--figma-border-widths);",
                    "  background: var(--figma-border-image);",
                    "  mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);",
                    "  mask-composite: exclude;",
                    "  pointer-events: none;",
                    "}",
                    "",
                ])
        return "\r\n".join(lines)


def render_index(blocks: list[str]) -> str:
    """Агрегатор каталога: подключает все компоненты одной строкой."""
    lines = file_header("Агрегатор компонентов Figma — все компоненты каталога.")
    if blocks:
        lines += [f'@use "{block}";' for block in blocks]
    else:
        lines.append("// Компонентов пока нет.")
    lines.append("")
    return "\r\n".join(lines)


def render_all(model: Model, components: list[Component],
               directory: Path, images: Manifest | None = None, *,
               includes: dict[str, str] | None = None) -> list[str]:
    """Напечатать SCSS всех компонентов. Возвращает имена напечатанных блоков.

    Модель и список компонентов приходят готовыми: ту же модель использует
    стадия разметки, и читать .fig второй раз незачем.
    """
    written: list[str] = []
    broken = 0
    for component in components:
        renderer = Renderer(component, model, images=images, directory=directory, includes=includes)
        try:
            content = renderer.render()
        except Exception as error:  # noqa: BLE001 — один сломанный компонент
            # не должен отменять генерацию остальных.
            print(f'[components] ошибка в компоненте "{component.name}": {error}',
                  file=sys.stderr)
            broken += 1
            continue
        for message in renderer.warnings:
            print(f"[components] внимание: {message}", file=sys.stderr)
        path = directory / f"_{component.block}.scss"
        write_scss(path, content)
        written.append(component.block)
        print(f"[components] {path.name} ({component.name}): "
              f"{len(content.splitlines())} строк")

    if written:
        write_scss(directory / config.INDEX_FILE, render_index(sorted(written)))
        print(f"[components] {config.INDEX_FILE}: {len(written)} компонентов")

    if broken:
        raise SystemExit(f"[components] не удалось собрать компонентов: {broken}")
    print(f"[components] готово: {len(written)} компонентов в {display(directory)}/")
    return written


def planned_components(model: Model) -> list[Component]:
    """Собрать компоненты в порядке плана, с именами файлов на основе ID."""
    from ..plan import build_plan
    from .model import slug

    try:
        plan = build_plan(model.changes)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    components, warnings = from_changes(model.changes)
    for message in [*warnings, *plan.warnings]:
        print(f"[components] внимание: {message}", file=sys.stderr)

    by_id = {}
    for component in components:
        root = component.variants[0].root
        key = root.parent.key if component.is_set else root.key
        by_id[key] = component
    chosen = []
    for node in plan.components:
        component = by_id[node.key]
        component.block = f"{slug(component.name) or 'component'}-{node.key.replace(':', '-')}"
        chosen.append(component)
    return chosen


def export_component_images(model: Model, components: list[Component]) -> Manifest:
    """Выгрузить заливки слоёв, вариантов и применённых к ним стилей."""
    from ..source.model import STYLE_TYPE_KEYS

    changes = {}
    for component in components:
        for variant in component.variants:
            for node in variant.root.walk():
                changes[node.key] = node.change
                for field in STYLE_TYPE_KEYS:
                    style = model.style(node.get(field))
                    if style is not None:
                        changes[style.key] = style.node
                if node.type == "INSTANCE":
                    symbol = node.get("symbolData") or {}
                    for index, override in enumerate(symbol.get("symbolOverrides") or []):
                        changes[(node.key, index)] = override
    return export_images(model.fig, changes.values())


def run(fig: str | None = None, out_dir: str | None = None, *,
        model: Model | None = None,
        components: list[Component] | None = None,
        images: Manifest | None = None) -> list[str]:
    """Собрать компоненты Figma в SCSS-партиалы. Возвращает имена блоков.

    ``model`` и ``components`` можно передать готовыми — тогда документ не
    читается второй раз. Так делает стадия целиком, чтобы разметка работала
    с той же моделью, что и стили.
    """
    fig_path = Path(fig) if fig else config.SOURCE_FILE
    directory = Path(out_dir) if out_dir else config.COMPONENTS_DIR

    if model is None:
        if not fig_path.is_file():
            raise SystemExit(f"нет файла {display(fig_path)}")
        model = Model(FigFile.load(fig_path))

    if components is None:
        components = planned_components(model)
    if images is None:
        images = export_component_images(model, components)

    return render_all(model, components, directory, images)
