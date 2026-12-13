"""Общее для движков вёрстки: подготовка компонента и запись файлов.

Движок вёрстки — это Pelican (Jinja2) или Django. Разметка у них одна, а обёртка
вокруг неё разная, поэтому общая часть живёт здесь:

* :func:`prepare` достаёт из компонента всё, что нужно любому движку;
* :class:`File` описывает файл, который надо записать;
* :class:`Backend` — базовый класс движка;
* :func:`html_header` печатает шапку шаблона.

Шапка обязательна для каждого сгенерированного файла: человек должен сразу
видеть, что файл перезапишется, и не править его руками.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ... import config
from ...source.model import guid_key
from ..markup import (Part, assign_arguments, build, defaults, identifier,
                      instance_overrides, literal, macro_calls, render_body, symbol_macros, walk)
from ..model import Component
from ..scss import Renderer, node_path

# Скрипт ждёт перевод строки в стиле Windows: файлы в проекте такие же.
LINE_END = "\r\n"


@dataclass
class File:
    """Файл шаблона: куда писать и что писать."""

    path: Path
    content: str
    #: ``True`` — файл пишем только если его ещё нет. Так поступаем со
    #: служебными файлами (``templatetags/__init__.py``): у них может быть
    #: своё содержимое, и затирать его нельзя.
    only_if_missing: bool = False


@dataclass
class Prepared:
    """Всё, что нужно любому движку, чтобы напечатать один компонент."""

    component: Component
    root: Part
    names: list[str] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)
    body: list[str] = field(default_factory=list)
    macro: str = ""
    #: Импорты макросов, которые вызывает тело: ``[(блок, имя макроса), ...]``.
    imports: list[tuple[str, str]] = field(default_factory=list)


def prepare(component: Component, root: Part) -> Prepared:
    """Разобрать компонент на аргументы, значения по умолчанию и тело."""
    names = assign_arguments(root)
    return Prepared(
        component=component,
        root=root,
        names=names,
        values=defaults(root),
        macro=identifier(component.block),
        imports=macro_calls(root),
    )


def html_header(title: str) -> list[str]:
    """Шапка HTML-шаблона.

    В SCSS предупреждение пишется через ``//``, а в HTML так нельзя, поэтому
    комментарии другие, а текст тот же: файл сгенерирован автоматически.
    """
    line = "<!-- " + "=" * 60 + " -->"
    return [
        line,
        f"<!-- {title} -->",
        "<!-- -->",
        f"<!-- Файл сгенерирован автоматически: {config.GENERATOR}. -->",
        "<!-- Руками не правим — изменения перезапишутся. -->",
        line,
        "",
    ]


def join(lines: list[str]) -> str:
    """Собрать строки в файл с переводом строки как в остальном проекте."""
    return LINE_END.join(lines) + LINE_END


class Backend:
    """Движок вёрстки: печатает шаблоны компонентов.

    Движки, у которых шаблон и код тега лежат в разных файлах (Django), копят
    компоненты и печатают общий файл в :meth:`emit`. У Jinja2 макрос лежит
    прямо в шаблоне, поэтому там писать проще.
    """

    #: Имя движка, как в конфиге (``pelican``, ``django``).
    name = ""
    #: Как записать «иконки нет» в языке шаблона.
    icon_default = "none"
    #: Нужен ли движку общий файл, собираемый из всех компонентов.
    accumulates = False

    def __init__(self, directory: Path | None,
                 templatetags: Path | None = None) -> None:
        self.directory = directory
        self.templatetags = templatetags
        self.files: list[File] = []
        self.tags: list[Prepared] = []
        self.macros: dict[str, str] = {}
        self.blocks: dict[str, str] = {}
        self.prepared: list[Prepared] = []
        self.changes: list[dict] = []

    def register(self, components: list[Component]) -> None:
        """Запомнить, какой компонент каким шаблоном вызывается.

        Нужно, чтобы инстанс внутри одного компонента стал вызовом макроса
        другого, а не копией его разметки.
        """
        self.macros = symbol_macros(components)
        self.blocks = {identifier(component.block): component.block
                       for component in components}

    def ready(self) -> list[str]:
        """Чего не хватает в настройках, чтобы вообще печатать шаблоны."""
        if self.directory is None:
            return ["не задан каталог шаблонов ([components.<движок>] templates)"]
        return []

    def folder(self) -> str:
        """Имя каталога шаблонов в подсказках для человека.

        Важен не путь на диске, а то, как шаблон ищет движок вёрстки, поэтому
        берём последний отрезок каталога: у Pelican это ``exp``
        внутри ``templates`` темы.
        """
        return self.directory.name if self.directory is not None else ""

    def collect(self, component: Component, renderer: Renderer) -> None:
        """Подготовить разметку и параметры компонента."""
        root = build(component, renderer, self.macros)
        prepared = prepare(component, root)
        self.changes = renderer.model.changes
        self.prepared.append(prepared)

    def instance_call(self, name: str, values: dict[str, str]) -> str:
        """Вывести вызов вложенного компонента средствами движка."""
        raise NotImplementedError

    def write_component(self, prepared: Prepared) -> None:
        """Напечатать файлы одного компонента."""
        raise NotImplementedError

    def imports(self, prepared: Prepared) -> list[str]:
        """Подключения вложенных компонентов для шаблона."""
        raise NotImplementedError

    def prepare_bodies(self) -> None:
        """Связать вызовы компонентов и собрать разметку."""
        by_macro = {prepared.macro: prepared for prepared in self.prepared}
        paths: dict[str, dict[tuple[str, ...], str]] = {}
        aliases: dict[str, str] = {}
        variants: dict[str, str] = {}
        for prepared in self.prepared:
            component = prepared.component
            base = component.base
            base_nodes = {node_path(base.root, node): node for node in base.root.walk()}
            for variant in component.variants:
                if variant is base:
                    continue
                selector = component.selector_of(variant).split(":", 1)[0]
                variants[variant.key] = " ".join(
                    name for name in selector.split(".") if name and name != component.block
                )
                for node in variant.root.walk():
                    if original := base_nodes.get(node_path(variant.root, node)):
                        if original.type == node.type:
                            aliases[node.key] = original.key

        def canonical(path: tuple[str, ...]) -> tuple[str, ...]:
            return tuple(aliases.get(key, key) for key in path)

        swaps: dict[str, set[str]] = {}
        for change in self.changes:
            symbol = change.get("symbolData") or {}
            for override in symbol.get("symbolOverrides") or []:
                replacement = self.macros.get(guid_key(override.get("overriddenSymbolID")))
                guids = (override.get("guidPath") or {}).get("guids") or []
                if replacement and guids:
                    original = guid_key(guids[-1])
                    swaps.setdefault(aliases.get(original, original), set()).add(replacement)

        def link(prepared: Prepared) -> dict[tuple[str, ...], str]:
            if prepared.macro in paths:
                return paths[prepared.macro]
            parts = walk(prepared.root)
            parameters = {
                (part.node.key,): part.argument for part in parts
                if part.node.type == "TEXT" and part.argument
            }
            paths[prepared.macro] = parameters
            instances = (part for part in parts if part.macro)
            for index, part in enumerate(instances, start=1):
                target = by_macro.get(identifier(part.macro))
                if target is None:
                    continue
                classes = " ".join(filter(None, (part.classes, variants.get(part.node.symbol_key()))))
                if classes:
                    part.call_values["class"] = literal(classes)
                overrides = {
                    canonical(path): value
                    for path, value in instance_overrides(part.node.change, self.macros).items()
                }
                if prepared.root.node.type == "SYMBOL":
                    alternatives = swaps.get(part.node.key, set()) - {part.macro}
                    if alternatives:
                        part.swap_argument = f"item{index}_component"
                        part.swap_macros = sorted(alternatives)
                        parameters[(part.node.key,)] = part.swap_argument
                        prepared.names.append(part.swap_argument)
                        prepared.values[part.swap_argument] = part.macro
                        for block in part.swap_macros:
                            entry = (block, identifier(block))
                            if entry not in prepared.imports:
                                prepared.imports.append(entry)
                for path, argument in link(target).items():
                    if prepared.root.node.type != "SYMBOL":
                        if path in overrides:
                            part.call_values[argument] = literal(overrides[path])
                        continue
                    name = f"item{index}_{argument}"
                    parameters[(part.node.key, *path)] = name
                    prepared.names.append(name)
                    prepared.values[name] = overrides.get(path, target.values[argument])
                    part.call_values[argument] = name
            return parameters

        for prepared in self.prepared:
            link(prepared)
            prepared.body = render_body(prepared.root, self.instance_call)

    def emit(self) -> list[File]:
        """Все файлы, которые надо записать."""
        self.prepare_bodies()
        for prepared in self.prepared:
            self.write_component(prepared)
        return list(self.files)
