"""Отбор шаблонов и компонентов для экспорта из Figma."""

from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .components.model import Node, build_tree
from .source.figfile import FigFile
from .source.model import guid_key


@dataclass
class ExportPlan:
    templates: list[Node] = field(default_factory=list)
    fragments: dict[str, list[Node]] = field(default_factory=dict)
    components: list[Node] = field(default_factory=list)
    dependencies: dict[str, list[Node]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def build_plan(changes: list[dict]) -> ExportPlan:
    roots, nodes = build_tree(changes)
    plan = ExportPlan()
    components = {
        node.key: node.parent if node.parent and node.parent.get("isStateGroup") else node
        for node in nodes.values()
        if node.type == "SYMBOL"
    }
    active: list[Node] = []

    def dependencies(owner: Node, layers: list[Node], *, template: bool = False) -> None:
        found: dict[str, Node] = {}
        plan.dependencies[owner.key] = []
        fragment_keys = {node.key for node in plan.fragments.get(owner.key, [])}

        def add(key: str, layer: Node) -> None:
            component = components.get(key)
            if component is None:
                plan.warnings.append(
                    f"{describe(layer)}: мастер {key or 'без ID'} отсутствует"
                )
            else:
                found[component.key] = component

        def scan(layer: Node) -> None:
            if template and (
                layer.key in fragment_keys or
                (layer.type == "FRAME" and layer.name.startswith("_"))
            ):
                return
            if layer.type == "SYMBOL":
                add(layer.key, layer)
                return
            if layer.get("isStateGroup"):
                for child in layer.children:
                    if child.type == "SYMBOL":
                        add(child.key, child)
                return
            if layer.type == "INSTANCE":
                add(layer.symbol_key(), layer)
                symbol = layer.get("symbolData") or {}
                for override in symbol.get("symbolOverrides") or []:
                    if "overriddenSymbolID" in override:
                        add(guid_key(override["overriddenSymbolID"]), layer)
            for child in layer.children:
                scan(child)

        for layer in layers:
            scan(layer)
        plan.dependencies[owner.key] = list(found.values())
        for component in found.values():
            visit(component)

    def visit(component: Node) -> None:
        if any(node.key == component.key for node in active):
            cycle = " → ".join(describe(node) for node in [*active, component])
            raise ValueError(f"Цикл зависимостей компонентов: {cycle}")
        if component.key in plan.dependencies:
            return
        active.append(component)
        layers = component.children
        if component.get("isStateGroup"):
            layers = [
                layer for variant in component.children if variant.type == "SYMBOL"
                for layer in variant.children
            ]
        dependencies(component, layers)
        active.pop()
        plan.components.append(component)

    def fragments(owner: Node, layer: Node) -> None:
        if layer.type in {"SYMBOL", "INSTANCE"} or layer.get("isStateGroup"):
            return
        if layer.type == "FRAME":
            if layer.name.startswith("_"):
                return
            if len(layer.name) > 2 and layer.name.startswith("%") and layer.name.endswith("%"):
                plan.fragments.setdefault(owner.key, []).append(layer)
                owner = layer
        for child in layer.children:
            fragments(owner, child)

    def plan_template(node: Node) -> None:
        dependencies(node, node.children, template=True)
        for fragment in plan.fragments.get(node.key, []):
            plan_template(fragment)

    for root in roots:
        canvases = root.children if root.type == "DOCUMENT" else [root]
        for canvas in canvases:
            if canvas.type != "CANVAS" or canvas.name == "Internal Only Canvas":
                continue
            for layer in canvas.children:
                if (
                    layer.type == "FRAME"
                    and not layer.get("isStateGroup")
                    and not layer.name.startswith("_")
                ):
                    plan.templates.append(layer)
                    for child in layer.children:
                        fragments(layer, child)
                    plan_template(layer)
                for node in layer.walk():
                    if node.key in components:
                        visit(components[node.key])
    return plan


def describe(node: Node) -> str:
    return f"{node.name} [{node.key}]"


def run(fig: str | None = None) -> ExportPlan:
    path = Path(fig) if fig else config.SOURCE_FILE
    try:
        plan = build_plan(FigFile.load(path).node_changes)
    except ValueError as error:
        raise SystemExit(str(error)) from error

    def print_template(node: Node, indent: str = "  ") -> None:
        print(f"{indent}{describe(node)}")
        for component in plan.dependencies[node.key]:
            print(f"{indent}  компонент: {describe(component)}")
        for fragment in plan.fragments.get(node.key, []):
            print(f"{indent}  фрагмент:")
            print_template(fragment, indent + "    ")

    print("[plan] Шаблоны")
    for template in plan.templates:
        print_template(template)
    print("[plan] Компоненты в порядке экспорта")
    for component in plan.components:
        dependencies = ", ".join(map(describe, plan.dependencies[component.key]))
        suffix = f" → {dependencies}" if dependencies else ""
        print(f"  {describe(component)}{suffix}")
    for warning in plan.warnings:
        print(f"[plan] {warning}")
    return plan
