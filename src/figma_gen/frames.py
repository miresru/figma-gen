"""Экспорт HTML-заготовок фреймов и их SCSS.

ПРОВЕРЕНО: работает. Этап проверен вручную в конвейере v1.
Правки — только по явной просьбе.
"""

from pathlib import Path
from shutil import rmtree

from . import config
from .components import load, scss
from .components.backends import backend_for, html_header, join
from .components.model import Component, Node, Variant, slug
from .plan import build_plan


def frame_block(node: Node) -> str:
    return f"{slug(node.name.strip('%')) or 'frame'}-{node.key.replace(':', '-')}"


def frame_tree(root: Node, includes: dict[str, str]) -> Node:
    """Сохранить фреймы, которые реально выводятся в этой заготовке."""
    def copy(node: Node, parent: Node | None, *, is_root: bool = False) -> Node:
        result = Node(node.change, parent=parent)
        if not is_root and (node.key in includes or node.type in {"SYMBOL", "INSTANCE"}):
            return result
        result.children = [
            copy(child, result) for child in node.children
            if not (child.type == "FRAME" and child.name.startswith("_"))
            and not child.get("isStateGroup")
        ]
        return result

    return copy(root, root.parent, is_root=True)


def clear_frames(directory: Path, parent: Path) -> None:
    """Удалить только выделенный каталог заготовок внутри заданного родителя."""
    if directory.resolve() != parent.resolve() / "frames" or directory.is_symlink():
        raise SystemExit(f"Нельзя очистить каталог заготовок {directory}")
    if directory.is_dir():
        rmtree(directory)


def run(fig: str | None = None, out_dir: str | None = None) -> list[str]:
    settings = config.current()
    model = load(fig)
    try:
        plan = build_plan(model.changes)
    except ValueError as error:
        raise SystemExit(str(error)) from error

    fragments = [node for children in plan.fragments.values() for node in children]
    includes = {node.key: f"{frame_block(node)}.html" for node in fragments}
    frames = [
        Component(node.name, frame_block(node), [Variant(frame_tree(node, includes))], "frame")
        for node in [*plan.templates, *fragments]
    ]
    html_parent = settings.root / "figma" / config.EXPORT_SUBDIR
    html_dir = Path(out_dir) if out_dir else html_parent / "frames"
    style_dir = html_dir / "scss" if out_dir else settings.components_dir / "frames"
    images = scss.export_component_images(model, frames)

    references = []
    backend = backend_for(settings.framework, settings.template_dir, settings.templatetags_dir)
    if backend is not None:
        if missing := backend.ready():
            raise SystemExit("\n".join(missing))
        components = scss.planned_components(model)
        backend.register(components)
        for component in components:
            backend.collect(component, scss.Renderer(component, model, images=images))
        for frame in frames:
            backend.collect(frame, scss.Renderer(frame, model, images=images, includes=includes))
        backend.prepare_bodies()
        references = [part for part in backend.prepared if part.component.source == "frame"]

    if out_dir is None:
        clear_frames(html_dir, html_parent)
        clear_frames(style_dir, settings.components_dir)
    scss.render_all(model, frames, style_dir, images, includes=includes)
    written = []
    for reference in references:
        title = f"Фрейм Figma — {reference.component.name}."
        lines = [*html_header(title), *backend.imports(reference), *reference.body]
        path = html_dir / f"{reference.component.block}.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(join(lines), encoding="utf-8", newline="")
        written.append(config.display(path))
        print(f"[frames] {written[-1]}")
    return written
