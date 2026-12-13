"""Текстовые стили Figma в синтаксисе SCSS, в отдельном TXT-файле.

ПРОВЕРЕНО: работает. Этап проверен вручную в конвейере v1.
Правки — только по явной просьбе.
"""

from pathlib import Path

from .. import config
from ..assets import Manifest
from ..source.figfile import FigFile
from ..source.model import Model
from ..tokens.render import file_header
from .render import Renderer


def run(fig: str | None = None, out_dir: str | None = None) -> list[str]:
    path = Path(fig) if fig else config.SOURCE_FILE
    directory = Path(out_dir) if out_dir else config.current().root / "tokens" / "_figma"
    if not path.is_file():
        raise SystemExit(f"нет файла {config.display(path)}")

    model = Model(FigFile.load(path))
    renderer = Renderer(model, images=Manifest())
    blocks = []
    names = []
    for style in sorted(model.styles.values(), key=lambda style: (style.name.casefold(), style.key)):
        if style.style_type != "TEXT":
            continue
        if block := renderer.style_block(style):
            names.append(style.name)
            blocks.extend([f"// {style.name} [{style.key}]", *block])

    lines = [*file_header("Текстовые стили Figma."), *renderer.import_lines(directory), *blocks]
    if renderer.warnings:
        lines.extend([*(f"// {warning}" for warning in renderer.warnings), ""])
    target = directory / "_fonts.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    print(f"[styles] {len(names)} текстовых стилей в {config.display(target)}")
    return names
