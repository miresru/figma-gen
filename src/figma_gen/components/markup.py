"""Разметка компонента: из дерева Figma — в дерево HTML-частей.

CSS у Pelican и Django **один и тот же** — его собирает
:mod:`figma_gen.components.scss`. А вот шаблоны разные, поэтому конкретные файлы
печатает «движок» из :mod:`figma_gen.components.backends`.

Этот модуль делает общую для обоих движков работу:

* строит из базового варианта компонента дерево частей (:class:`Part`);
* решает, каким тегом станет узел (``button``, ``a``, ``div``, ``span``);
* решает, что в разметке **жёсткое**, а что **аргумент** шаблона;
* печатает тело шаблона в синтаксисе, который понимают и Jinja2 (Pelican),
  и Django.

Что жёсткое, а что аргумент
--------------------------

Классы и структура узлов жёсткие: они обязаны совпадать с CSS, который собрала
стадия ``components``. А всё, что у каждого инстанса своё, становится аргументом:

* текст (``TEXT``) — аргумент ``label``: текст кнопки переопределяют в вёрстке;
* векторные контуры из Figma — встроенный SVG;
* иконка (фигура или узел с «icon» в имени) — аргумент ``icon``: иконку
  подставляют снаружи, а цвет ей задаёт компонент-хозяин через ``currentColor``;
* инстанс другого компонента — вызов его макроса: разметка такого узла живёт
  в его собственном шаблоне, а не копируется внутрь хозяина;
* лишние классы корня — аргумент ``class``: так страница включает модификатор
  вида ``button--large``, не заводя отдельный шаблон.

Аргументов может быть несколько: второй текст — ``label2``, вторая иконка —
``icon2``. Нумерация начинается с единицы, а у первого номера нет — так имена
короткие, а в обычном компоненте он один.

Значение по умолчанию у текста берётся из Figma (``textData.characters``), чтобы
на странице сразу рисовался макет. У иконки значения по умолчанию нет: в Figma
на её месте фигура, и текстом её не повторить.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape

from ..source.model import guid_key
from .model import Component, Node
from .scss import Renderer, node_path
from .svg import has_paths, is_vector_tree, number, svg_children

# Кнопка должна быть настоящей `<button>`: у дива нет ни фокуса, ни клавиатуры.
BUTTON_WORDS = ("button", "btn", "кнопк")

# Ссылка — настоящий `<a>`, иначе она не работает как ссылка.
LINK_WORDS = ("link", "ссылк")

# Роли, которые выносятся в аргументы шаблона.
TEXT_ROLE = "label"
GLYPH_ROLE = "icon"

_NOT_IDENTIFIER = re.compile(r"[^0-9a-zA-Z_]")


def identifier(name: str) -> str:
    """Имя, годное для макроса Jinja2 и функции тега Django.

    В блоках CSS допустим дефис (``long-button``), а в именах Python и Jinja2 —
    нет. Поэтому дефис и всё прочее заменяем подчёркиванием.
    """
    result = _NOT_IDENTIFIER.sub("_", name)
    if not result or result[0].isdigit():
        result = f"c_{result}"
    return result


def literal(value: str) -> str:
    """Строка в двойных кавычках, годная и для Python, и для Jinja2."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


@dataclass(eq=False, repr=False)
class Part:
    """Одна часть разметки: тег, классы и, если нужно, аргумент.

    Сравнивать и печатать части нельзя: внутри лежит узел `.fig`, а у узлов
    родители и дети ссылаются друг на друга. Работаем с частями только по
    ссылке, а печатаем их своим :func:`render_body`.
    """

    node: Node
    tag: str
    classes: str
    is_root: bool = False
    is_glyph: bool = False
    argument: str = ""
    svg: list[str] | None = None
    #: Блок шаблона другого компонента, если это инстанс: ``main-menu-item``.
    #: Имя макроса из него делает :func:`identifier`.
    macro: str = ""
    include: str = ""
    reference: bool = False
    call_values: dict[str, str] = field(default_factory=dict)
    swap_argument: str = ""
    swap_macros: list[str] = field(default_factory=list)
    children: list["Part"] = field(default_factory=list)

    def get(self, name: str, default: object = None) -> object:
        return self.node.get(name, default)


def tag_of(node: Node, is_root: bool) -> str:
    """HTML-тег узла.

    Корень определяется по имени компонента: кнопка обязана быть ``<button>``,
    ссылка — ``<a>``, остальное — ``<div>``. Внутри всё просто: текст — ``span``,
    иконка — ``span`` (иконка красится через ``currentColor``), контейнер —
    ``div``.
    """
    if is_root:
        name = node.name.lower()
        if any(word in name for word in BUTTON_WORDS):
            return "button"
        if any(word in name for word in LINK_WORDS):
            return "a"
        return "div"
    if node.type == "TEXT":
        return "span"
    if node.is_glyph():
        return "span"
    return "div"


def root_attributes(tag: str) -> list[str]:
    """Атрибуты корневого тега, без которых элемент не работает."""
    if tag == "button":
        return ['type="button"']
    if tag == "a":
        return ['href="#"']
    return []


def is_glyph(node: Node) -> bool:
    """Иконка ли узел.

    Инстанс другого компонента иконкой не считается: он станет вызовом
    макроса этого компонента, а не ``<span>`` с подстановкой картинки.
    """
    return node.is_glyph()


def walk(part: Part) -> list[Part]:
    """Сама часть и все её потомки."""
    result = [part]
    for child in part.children:
        result.extend(walk(child))
    return result


def symbol_macros(components: list[Component]) -> dict[str, str]:
    """Таблица ``ключ компонента -> блок его шаблона``.

    По ней инстанс можно заменить вызовом макроса того компонента, на который
    он ссылается, а не копировать его разметку внутрь хозяина. Храним блок
    (имя файла шаблона), а не имя макроса: имя макроса из блока получается
    через :func:`identifier`.
    """
    return {variant.root.key: component.block
            for component in components for variant in component.variants}


def macro_calls(root: Part) -> list[tuple[str, str]]:
    """Импорты макросов, которые нужны телу: ``[(блок, имя макроса), ...]``.

    Вызов макроса без импорта Jinja2 не понимает, поэтому шаблон компонента
    обязан привезти с собой импорты всего, что вызывает. Порядок — как в
    разметке, без повторов: так файл читается сверху вниз.
    """
    seen: dict[str, str] = {}
    for part in walk(root):
        block = part.macro
        if block:
            seen.setdefault(identifier(block), block)
    return [(block, name) for name, block in seen.items()]


def build(component: Component, renderer: Renderer,
          macros: dict[str, str] | None = None) -> Part:
    """Дерево частей по базовому варианту компонента.

    Имена классов берутся у того же :class:`~figma_gen.components.scss.Renderer`,
    что печатал CSS: разметка и стили обязаны называть элементы одинаково.

    ``macros`` — таблица из :func:`symbol_macros`. Если инстанс ссылается на
    известный компонент, часть становится вызовом его макроса и не разворачивает
    чужие дети у себя.
    """
    macros = macros or {}
    renderer.map_classes()
    base = component.base
    classes = renderer.classes

    def make(node: Node, is_root: bool) -> Part:
        path = node_path(base.root, node)
        classes_for_node = component.block if is_root else classes.get(path, "")
        if font_class := renderer.typography_class(node):
            classes_for_node = f"{classes_for_node} {font_class}".strip()
        part = Part(
            node=node,
            tag=tag_of(node, is_root),
            classes=classes_for_node,
            is_root=is_root,
            is_glyph=is_glyph(node),
            reference=component.source == "frame",
        )
        if not is_root:
            part.include = renderer.includes.get(node.key, "")
            master = node.key if node.type == "SYMBOL" else node.symbol_key()
            part.macro = macros.get(master, "")
        if part.macro or part.include:
            return part
        if has_paths(node) or (is_root and is_vector_tree(node)):
            part.svg = svg_children(node, renderer.model.fig, component.block)
            part.is_glyph = False
            return part
        part.children = [make(child, False) for child in node.children]
        return part

    return make(base.root, True)


def assign_arguments(root: Part) -> list[str]:
    """Раздать частям имена аргументов и вернуть их по порядку появления.

    Порядок важен: по нему строится подпись макроса и порядок параметров
    функции-тега, а вызывающий передаёт значения позиционно.
    """
    counters: dict[str, int] = {}
    names: list[str] = []
    for part in walk(root):
        if part.is_root or part.macro or part.reference:
            continue
        if part.node.type == "TEXT":
            role = TEXT_ROLE
        elif part.is_glyph:
            role = GLYPH_ROLE
        else:
            continue
        counters[role] = counters.get(role, 0) + 1
        part.argument = role if counters[role] == 1 else f"{role}{counters[role]}"
        names.append(part.argument)
    return names


def characters(node: Node) -> str:
    """Текст узла.

    Figma держит текст в ``textData``, а не в поле верхнего уровня; поле
    верхнего уровня оставлено запасным вариантом на случай других выгрузок.
    """
    data = node.get("textData")
    if isinstance(data, dict):
        return str(data.get("characters") or "").strip()
    return str(node.get("characters") or "").strip()


def defaults(root: Part) -> dict[str, str]:
    """Значения аргументов по умолчанию — то, что нарисовано в Figma.

    У иконок значения нет: в Figma на месте иконки нарисована фигура, и
    повторить её текстом нельзя — подставит вызывающий.
    """
    result: dict[str, str] = {}
    for part in walk(root):
        if part.argument and part.node.type == "TEXT":
            result[part.argument] = characters(part.node)
    return result


def text_arguments(names: list[str]) -> list[str]:
    """Только текстовые аргументы: у них есть значение по умолчанию."""
    return [name for name in names if name.startswith(TEXT_ROLE)]


def glyph_arguments(names: list[str]) -> list[str]:
    """Только иконки: у них нет значения по умолчанию."""
    return [name for name in names if name.startswith(GLYPH_ROLE)]


def class_attribute(part: Part) -> str:
    """Атрибут ``class``.

    У корня к классу блока добавляются классы из аргумента ``class``: так
    страница включает модификатор, не заводя второй шаблон. У остальных
    классов ровно один, и он не меняется.
    """
    if part.is_root and not part.reference:
        return f'class="{part.classes}{{% if class %}} {{{{ class }}}}{{% endif %}}"'
    return f'class="{part.classes}"'


def instance_overrides(change: dict, macros: dict[str, str]) -> dict[tuple[str, ...], str]:
    """Тексты и подмены компонентов по пути из ID узлов."""
    data = change.get("symbolData") or {}
    result = {}
    for override in data.get("symbolOverrides") or []:
        path = (override.get("guidPath") or {}).get("guids") or []
        text = (override.get("textData") or {}).get("characters")
        if path and isinstance(text, str):
            result[tuple(map(guid_key, path))] = text
        if path and (block := macros.get(guid_key(override.get("overriddenSymbolID")))):
            result[tuple(map(guid_key, path))] = block
    return result


def render_part(part: Part, lines: list[str], instance_call: Callable[[str, dict[str, str]], str],
                depth: int = 0) -> None:
    """Печать одной части и всего, что внутри неё."""
    indent = "  " * depth
    attributes = " ".join([class_attribute(part), *root_attributes(part)])

    if part.include:
        lines.append(f'{indent}{{% include "{part.include}" %}}')
        return

    if part.macro:
        for index, block in enumerate(part.swap_macros):
            keyword = "if" if index == 0 else "elif"
            lines.append(f'{indent}{{% {keyword} {part.swap_argument} == {literal(block)} %}}')
            values = {key: value for key, value in part.call_values.items() if key == "class"}
            lines.append(f"{indent}  {instance_call(identifier(block), values)}")
        if part.swap_macros:
            lines.append(f"{indent}{{% else %}}")
            lines.append(f"{indent}  {instance_call(identifier(part.macro), part.call_values)}")
            lines.append(f"{indent}{{% endif %}}")
            return
        lines.append(f"{indent}{instance_call(identifier(part.macro), part.call_values)}")
        return

    if part.svg is not None:
        size = part.node.get("size") or {}
        width, height = (number(size.get(axis, 0)) for axis in ("x", "y"))
        overflow = ' overflow="visible"' if has_paths(part.node) else ""
        lines.append(
            f'{indent}<svg {attributes} data-figma-node="{part.node.key}" xmlns="http://www.w3.org/2000/svg" '
            f'width="{width}" height="{height}" viewBox="0 0 {width} {height}"{overflow}>'
        )
        lines.extend(f"{indent}  {line}" for line in part.svg)
        lines.append(f"{indent}</svg>")
        return

    if part.is_glyph and part.argument:
        # Иконка — плейсхолдер: на её месте всегда что-то нарисовано в Figma,
        # поэтому обёртка печатается всегда, а подставит иконку вызывающий.
        lines.append(f"{indent}<{part.tag} {attributes}>{{{{ {part.argument} }}}}</{part.tag}>")
        return

    if part.node.type == "TEXT":
        if part.reference:
            name = part.node.name
            if len(name) > 2 and name.startswith("%") and name.endswith("%"):
                attributes += f' data-figma-field="{escape(name[1:-1], quote=True)}"'
            text = escape(characters(part.node))
            text = text.replace("{", "&#123;").replace("}", "&#125;")
        else:
            text = f"{{{{ {part.argument} }}}}"
        lines.append(f"{indent}<{part.tag} {attributes}>{text}</{part.tag}>")
        return

    if not part.children:
        lines.append(f"{indent}<{part.tag} {attributes}></{part.tag}>")
        return

    lines.append(f"{indent}<{part.tag} {attributes}>")
    for child in part.children:
        render_part(child, lines, instance_call, depth + 1)
    lines.append(f"{indent}</{part.tag}>")


def render_body(root: Part, instance_call: Callable[[str, dict[str, str]], str]) -> list[str]:
    """Тело шаблона — строки с отступами, в синтаксисе Jinja2 и Django."""
    lines: list[str] = []
    render_part(root, lines, instance_call)
    return lines


def signature(names: list[str], values: dict[str, str],
              default_icon: str) -> list[tuple[str, str]]:
    """Параметры шаблона парами ``(имя, значение по умолчанию)``.

    ``default_icon`` — как записывается «иконка не задана» в языке шаблона.
    Слот иконки печатается всегда, поэтому значение по умолчанию — пустая
    строка, а не ``none``/``None``: иначе в HTML попал бы текст «None».
    Лишние классы идут последними: вызывающий чаще передаёт текст и иконку,
    а не строку классов.
    """
    result: list[tuple[str, str]] = []
    for name in names:
        if name in values:
            result.append((name, literal(values[name])))
        else:
            result.append((name, default_icon))
    result.append(("class", literal("")))
    return result
