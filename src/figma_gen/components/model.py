"""Компоненты Figma, собранные из сырых узлов `.fig`.

В файле `.fig` нет готового «компонента»: есть плоский список узлов
(``nodeChanges``), где у каждого узла записан родитель через ``parentIndex``.
Компонент — это узел типа ``SYMBOL``. Если его родитель помечен
``isStateGroup``, то родитель и есть набор вариантов (Component Set), а все
``SYMBOL`` внутри него — варианты одного компонента.

Модуль только читает данные: он ничего не печатает и не знает про CSS. Всё,
что относится к вёрстке, живёт в `scss.py` и `markup.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..source.model import guid_key

# Типы узлов, которые рисуют фигуру и обычно не имеют детей: это глиф иконки.
GLYPH_TYPES = ("VECTOR", "BOOLEAN_OPERATION", "ELLIPSE", "STAR", "LINE", "REGULAR_POLYGON")

# Значения свойства состояния, которым соответствует обычный вид компонента.
# Всё остальное состояние становится псевдоклассом или модификатором.
REST_VALUES = ("", "default", "normal", "base", "rest", "enabled", "idle")

# Значение состояния -> псевдокласс CSS. Ключи в нижнем регистре.
STATE_PSEUDO = {
    "hover": ":hover",
    "over": ":hover",
    "active": ":active",
    "pressed": ":active",
    "selected": ":checked",
    "checked": ":checked",
    "focus": ":focus-visible",
    "focused": ":focus-visible",
    "focus-visible": ":focus-visible",
    "disabled": ":disabled",
    "disable": ":disabled",
    "inactive": ":disabled",
}

# Имена свойства-состояния. Дизайнеры пишут его и по-английски, и по-русски.
STATE_PROPERTIES = ("state", "состояние", "status", "статус")

# Имена свойства с текстом кнопки: их значение уходит в разметку, а не в CSS.
LABEL_PROPERTIES = ("label", "text", "title", "подпись", "текст")

# Имена свойства с иконкой.
ICON_PROPERTIES = ("icon", "иконка", "значок", "glyph")

# Служебные суффиксы имени набора вариантов: Figma дописывает их к имени
# неопубликованного компонента (`Button#1234`).
_SUFFIX = re.compile(r"#[\d;:.]*$")

# Всё, что не буква или цифра, в имени CSS-класса становится дефисом.
_NOT_SLUG = re.compile(r"[^a-z0-9]+")

# Имя класса, которое уже годится: латиница, цифры и дефисы.
GOOD_SLUG = re.compile(r"^[a-z][a-z0-9-]*$")


def slug(text: object) -> str:
    """Имя Figma -> часть имени CSS-класса.

    ``Icons/chevron-down`` -> ``icons-chevron-down``. Кириллица в класс не
    годится и даёт пустую строку — вызывающий код подставляет роль узла.
    """
    result = _NOT_SLUG.sub("-", str(text or "").lower()).strip("-")
    if result and result[0].isdigit():
        result = "c-" + result
    return result


def parse_variant_name(name: object) -> dict[str, str]:
    """Имя варианта ``State=Hover, Size=Large`` -> ``{"State": "Hover", ...}``."""
    values: dict[str, str] = {}
    for part in str(name or "").split(","):
        key, separator, value = part.partition("=")
        if not separator:
            continue
        key = key.strip()
        value = value.strip()
        if key and value:
            values[key] = value
    return values


def strip_suffix(name: object) -> str:
    """Убрать служебный хвост ``#1234`` из имени узла."""
    return _SUFFIX.sub("", str(name or "")).strip()


@dataclass
class Node:
    """Один узел `.fig` с уже собранными детьми."""

    change: dict
    children: list["Node"] = field(default_factory=list)
    parent: "Node | None" = None

    @property
    def key(self) -> str:
        return guid_key(self.change.get("guid"))

    @property
    def name(self) -> str:
        return str(self.change.get("name") or "")

    @property
    def type(self) -> str:
        return str(self.change.get("type") or "UNKNOWN")

    def get(self, name: str, default: object = None) -> object:
        """Поле узла; отсутствующее поле — это ``None``, а не ошибка."""
        return self.change.get(name, default)

    def walk(self) -> "list[Node]":
        """Сам узел и все его потомки в порядке обхода сверху вниз."""
        result = [self]
        for child in self.children:
            result.extend(child.walk())
        return result

    def has_text(self) -> bool:
        """Есть ли под этим узлом хоть один текстовый слой."""
        return any(node.type == "TEXT" for node in self.walk())

    def is_glyph(self) -> bool:
        """Рисует ли узел фигуру, которую в CSS красят через ``currentColor``.

        Два случая. Первый — сам узел и есть фигура без детей (``VECTOR``).
        Второй — узел назван иконкой и не содержит слоёв. Если слои есть,
        они сами задают разметку и оформление иконки.

        Инстанс другого компонента иконкой не считается: у него своя разметка,
        и он должен стать вызовом макроса, а не иконкой-заглушкой. Текст внутри
        тоже решает дело: «Main Menu Item» — пункт меню, а не иконка.
        """
        if self.type in GLYPH_TYPES and not self.children:
            return True
        return "icon" in self.name.lower() and not self.children

    def symbol_key(self) -> str:
        """Ключ компонента, инстансом которого является узел, иначе пусто.

        У ``INSTANCE`` Figma пишет ссылку на компонент в ``symbolData``; по ней
        можно понять, что узел — это вызов другого компонента, и подставить
        вызов его макроса вместо копии разметки.
        """
        symbol = self.get("symbolData")
        if not isinstance(symbol, dict):
            return ""
        return guid_key(symbol.get("symbolID"))

    def descendants(self) -> "list[Node]":
        """Только потомки, без самого узла."""
        return self.walk()[1:]


def sort_position(node: Node) -> str:
    """Ключ сортировки детей.

    Figma хранит порядок как строку (``!``, ``!O``, ``#``) — это «дробный
    индекс», и обычное сравнение строк даёт тот же порядок, что и в Figma.
    """
    index = node.get("parentIndex")
    if isinstance(index, dict) and index.get("position") is not None:
        return str(index["position"])
    return str(node.get("position") or "")


def build_tree(changes: list[dict]) -> tuple[list[Node], dict[str, Node]]:
    """Собрать лес узлов и таблицу ``guid -> Node``.

    Узлы, чей родитель не попал в список (обрезанный файл), становятся корнями:
    терять их не хочется, а ругаться на это будет вызывающий код.
    """
    nodes: dict[str, Node] = {}
    for change in changes:
        if not isinstance(change, dict):
            continue
        key = guid_key(change.get("guid"))
        if key:
            nodes[key] = Node(change)

    roots: list[Node] = []
    for node in nodes.values():
        index = node.get("parentIndex")
        parent_key = guid_key(index.get("guid")) if isinstance(index, dict) else ""
        parent = nodes.get(parent_key) if parent_key else None
        if parent is None or parent is node:
            roots.append(node)
        else:
            node.parent = parent
            parent.children.append(node)

    for node in nodes.values():
        node.children.sort(key=sort_position)
    return roots, nodes


@dataclass
class Variant:
    """Один вариант компонента — узел ``SYMBOL`` и его значения свойств."""

    root: Node
    values: dict[str, str] = field(default_factory=dict)
    property_names: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return self.root.key

    @property
    def name(self) -> str:
        return self.root.name

    @property
    def state(self) -> str:
        """Значение свойства-состояния, если оно вообще есть."""
        for name in STATE_PROPERTIES:
            for prop, value in self.values.items():
                if prop.lower() == name:
                    return value
        return ""

    @property
    def modifiers(self) -> dict[str, str]:
        """Все свойства, кроме состояния: они станут модификаторами ``--имя``."""
        state = self.state
        return {
            self.property_names.get(prop, slug(prop)): value
            for prop, value in self.values.items()
            if not (state and value == state and prop.lower() in STATE_PROPERTIES)
        }

    @property
    def is_rest(self) -> bool:
        """Обычный ли это вид компонента (не ``:hover`` и не ``:disabled``)."""
        return self.state.strip().lower() in REST_VALUES


@dataclass
class Component:
    """Компонент целиком: имя, блок CSS и варианты."""

    name: str
    block: str
    variants: list[Variant] = field(default_factory=list)
    source: str = "component"

    @property
    def base(self) -> Variant:
        """Вариант, по которому строится основной блок CSS.

        Обычный вид — самый полезный: остальные варианты печатаются только
        отличиями от него, и от выбора зависит, сколько в файле повторов.
        """
        for variant in self.variants:
            if variant.is_rest:
                return variant
        return self.variants[0]

    @property
    def is_set(self) -> bool:
        """Набор вариантов (Component Set) или одиночный компонент."""
        return self.source == "set"

    def element(self, node: Node, taken: set[str] | None = None) -> str:
        """Имя класса элемента внутри блока: ``Button > box`` -> ``button__box``.

        У текстовых слоёв имя обычно человеческое («Кнопка»), и в класс оно не
        переводится. Тогда берём роль узла: текст — ``label``, иконка — ``icon``,
        всё остальное — ``box``. Повторы получают номер, чтобы классы не слились.
        """
        taken = taken if taken is not None else set()
        part = slug(node.name)
        if not GOOD_SLUG.match(part):
            part = self.role_of(node)
        candidate = f"{self.block}__{part}"
        if candidate in taken:
            index = 2
            while f"{candidate}-{index}" in taken:
                index += 1
            candidate = f"{candidate}-{index}"
        taken.add(candidate)
        return candidate

    @staticmethod
    def role_of(node: Node) -> str:
        """Имя-заглушка по роли узла, когда имя не переводится в класс.

        Инстанс чужого компонента — не иконка: у него своя разметка и своё имя
        класса, поэтому роль для него не подставляется.
        """
        if node.type == "TEXT":
            return "label"
        if node.is_glyph() and not node.symbol_key():
            return "icon"
        return "box"

    def state_of(self, variant: Variant) -> tuple[str, str]:
        """Псевдокласс и модификатор варианта: ``(':hover', '')``."""
        state = variant.state.strip().lower()
        pseudo = STATE_PSEUDO.get(state, "")
        if not pseudo and state and state not in REST_VALUES:
            pseudo = f".{self.block}--{slug(state)}"
        return pseudo, ""

    def selector_of(self, variant: Variant) -> str:
        """Селектор корневого блока варианта: ``.button--large:hover``."""
        parts = [f".{self.block}"]
        for name, value in sorted(variant.modifiers.items()):
            part = slug(value)
            if part:
                parts.append(f"--{part}")
        pseudo, _ = self.state_of(variant)
        return "".join(parts) + pseudo


def properties_of(node: Node) -> dict[str, str]:
    """Имена свойств компонента из ``componentPropDefs``.

    Возвращает ``{id: имя}``: у варианта значения лежат по id, а в CSS нужно
    человеческое имя. Без этого свойства приходится читать из имени варианта.
    """
    result: dict[str, str] = {}
    defs = node.get("componentPropDefs")
    if not isinstance(defs, list):
        return result
    for definition in defs:
        if not isinstance(definition, dict):
            continue
        if definition.get("isDeleted"):
            continue
        key = guid_key(definition.get("id"))
        name = str(definition.get("name") or "").strip()
        if key and name:
            result[key] = name
    return result


def variant_values(node: Node, definitions: dict[str, str]) -> dict[str, str]:
    """Значения свойств варианта: сначала ``variantPropSpecs``, потом имя.

    Имя варианта — самый надёжный источник: Figma всегда пишет в него
    ``State=Hover``, даже если определения свойств не сохранились.
    """
    values = parse_variant_name(node.name)
    specs = node.get("variantPropSpecs")
    if not isinstance(specs, list):
        return values
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        key = guid_key(spec.get("propDefId"))
        name = definitions.get(key)
        value = str(spec.get("value") or "").strip()
        if name and value:
            values[name] = value
    return values


def is_icon_name(name: object) -> bool:
    """Похоже ли имя на иконку: ``Icons/chevron-down``, ``icon-1``."""
    return "icon" in str(name or "").lower()


def from_changes(changes: list[dict]) -> tuple[list[Component], list[str]]:
    """Собрать компоненты из списка узлов.

    Инстансы намеренно не берутся: они принадлежат вёрстке страниц, а не
    дизайн-системе. Из файла берутся только мастера (``SYMBOL``), а инстансы
    внутри мастеров остаются ссылками на другие компоненты.
    """
    warnings: list[str] = []
    _, nodes = build_tree(changes)

    sets: dict[str, list[Node]] = {}
    lonely: list[Node] = []
    for node in nodes.values():
        if node.type != "SYMBOL":
            continue
        parent = node.parent
        if parent is not None and parent.get("isStateGroup") is True:
            sets.setdefault(parent.key, []).append(node)
        else:
            lonely.append(node)

    components: list[Component] = []
    used: set[str] = set()

    for set_key, symbols in sets.items():
        group = next((node for node in nodes.values() if node.key == set_key), None)
        name = strip_suffix(group.name if group else "") or "Component"
        definitions = properties_of(group) if group else {}
        variants = [
            Variant(root=symbol, values=variant_values(symbol, definitions), property_names=definitions)
            for symbol in symbols
        ]
        components.append(
            Component(name=name, block=unique_block(name, used), variants=variants, source="set")
        )

    for symbol in lonely:
        name = strip_suffix(symbol.name) or "Component"
        components.append(
            Component(
                name=name,
                block=unique_block(name, used),
                variants=[Variant(root=symbol, values=parse_variant_name(symbol.name))],
                source="component",
            )
        )

    components.sort(key=lambda component: component.name.casefold())
    if not components:
        warnings.append("в файле нет ни одного компонента (SYMBOL)")
    return components, warnings


def unique_block(name: str, used: set[str]) -> str:
    """Имя блока CSS, свободное от уже занятых.

    Два компонента с разными путями (``Button`` и ``Forms/Button``) дают одно и
    то же имя блока: последний сегмент у них общий. Второй получает номер.
    """
    part = slug(name.split("/")[-1]) or slug(name) or "component"
    candidate = part
    index = 2
    while candidate in used:
        candidate = f"{part}-{index}"
        index += 1
    used.add(candidate)
    return candidate
