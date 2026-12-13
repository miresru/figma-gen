"""Компоненты Figma.

ПРОВЕРЕНО: работает. Экспорт для Pelican проверен на странице Accounts.
Правки — только по явной просьбе.

Стадия делает две вещи подряд:

1. печатает SCSS компонентов (``scss.py``) — это общий CSS и для Pelican,
   и для Django;
2. печатает шаблоны под выбранный движок вёрстки (``backends``).

Движок берётся из ``[components] framework``. При ``none`` печатается только
SCSS.

Инстансы компонентов со страниц Figma сюда не попадают: это этап вёрстки,
человек собирает страницы сам.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from .. import config
from ..config import display
from ..source.figfile import FigFile
from ..source.model import Model
from . import scss
from .backends import Backend, backend_for
from .model import Component
from .scss import Renderer


def load(fig: str | None = None) -> Model:
    """Прочитать документ Figma.

    Модель нужна и для SCSS, и для шаблонов, поэтому строим её один раз.
    """
    fig_path = Path(fig) if fig else config.SOURCE_FILE
    if not fig_path.is_file():
        raise SystemExit(f"нет файла {display(fig_path)}")
    return Model(FigFile.load(fig_path))


def run(fig: str | None = None, out_dir: str | None = None) -> list[str]:
    """Напечатать SCSS компонентов и шаблоны под движок вёрстки."""
    model = load(fig)
    components = scss.planned_components(model)
    images = scss.export_component_images(model, components)

    written = list(scss.run(fig=fig, out_dir=out_dir, model=model,
                            components=components, images=images))

    backend = backend_for(config.FRAMEWORK, config.TEMPLATE_DIR,
                          config.TEMPLATETAGS_DIR)
    if backend is None:
        print("[components] движок вёрстки не выбран — шаблоны не печатаем")
        return written

    missing = backend.ready()
    if missing:
        for item in missing:
            print(f"[components] {item}")
        raise SystemExit("Не хватает настроек для шаблонов")

    backend.register(components)
    printed, broken = write_markup(components, model, backend, images)
    written.extend(printed)
    print(f"[components] шаблоны ({backend.name}): {len(printed)}")
    if broken:
        raise SystemExit(f"Часть компонентов не напечатана: {broken}")
    return written


def write_markup(components: list[Component], model: Model,
                 backend: Backend, images: scss.Manifest | None = None) -> tuple[list[str], list[str]]:
    """Напечатать шаблоны всех компонентов.

    Один сломанный компонент не должен рушить остальные: собираем имена
    сломанных и рассказываем о них в конце.
    """
    written: list[str] = []
    broken: list[str] = []
    for component in components:
        renderer = Renderer(component, model, images=images)
        try:
            backend.collect(component, renderer)
        except Exception as error:
            broken.append(f"{component.name}: {type(error).__name__}: {error}")
    for item in backend.emit():
        if item.only_if_missing and item.path.exists():
            continue
        item.path.parent.mkdir(parents=True, exist_ok=True)
        item.path.write_text(item.content, encoding="utf-8", newline="")
        written.append(display(item.path))
    return written, broken


def main(argv: list[str] | None = None) -> int:
    """Точка входа стадии ``components``."""
    parser = argparse.ArgumentParser(prog="figma-gen components")
    parser.add_argument("--fig", help="путь к .fig вместо конфига")
    parser.add_argument("--out-dir", help="каталог для SCSS компонентов")
    options = parser.parse_args(argv)
    run(fig=options.fig, out_dir=options.out_dir)
    return 0
