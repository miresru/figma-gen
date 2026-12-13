"""Stage 3: styles -> Sass classes.

Turns every style master of the local `.fig` into a CSS class that mimics what
Figma shows in its style panel. Binding rules:

* a paint, an effect radius, a shadow colour or a typography field bound to a
  variable becomes a reference to the token generated for that variable
  (``$theme-lite-border-color``, ``#{$test-font-text-font-size}px``);
* anything not bound to a variable is written out as the raw value
  (``#000000``, ``0px``, ``180deg``);
* FLOAT tokens carry no unit, so a length borrowed from a token is always
  interpolated — ``#{$token}px`` — otherwise Sass would print a bare number.

Unlike the `tokens` stage this one reads the decoded model directly, because
style bindings refer to variables by guid (``45:24``) while the dump uses
MCP-style ids (``VariableID:45:24``); going through the dump would mean
re-implementing that mapping for no gain.

Styles deleted softly in Figma stay out of the file, as do styles of a type
CSS has no equivalent for (GRID) — both are reported as notes.

Runnable on its own::

    figma-gen styles [--fig PATH] [--out-dir DIR]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import config
from ..assets import Manifest, export as export_manifest
from ..config import display
from ..paint import (
    alias_key,
    background_properties,
    first_visible as _first_visible,
    is_number as _is_number,
    paint_layers,
    solid_color,
)
from ..source.figfile import FigFile
from ..source.model import Model, Style
from ..text import bound, consumed_fields, text_declarations as _text_declarations
from ..tokens.index import TokenIndex
from ..tokens.naming import normalize, sort_key
from ..tokens.render import file_header, render_group, write_scss
from ..tokens.values import color_to_css, number_to_css

# Order of the sections in the generated file.
STYLE_ORDER = ("FILL", "STROKE", "TEXT", "EFFECT", "GRID")

#: Комментарий внутри класса, который в CSS не переносится.
IMPOSSIBLE = "невозможно повторить"


def export_images(model: Model) -> Manifest:
    """Картинки, на которые ссылаются заливки стилей, — в статику проекта.

    Файл `.fig` держит картинки отдельно от красок, поэтому перед генерацией
    их надо вынуть из архива: SCSS ссылается на них по URL, и без файла в
    статике заливка окажется пустой.

    Разбираются только узлы-стили (`styleType`): картинка нужна стадии ровно
    тогда, когда на неё ссылается стиль, а не потому, что она вообще лежит в
    документе.

    Модель восстанавливается из исходного архива: `Model` получает уже
    распакованный `canvas.fig` и до картинок не дотягивается.
    """
    fig = FigFile.load(config.SOURCE_FILE)
    masters = [change for change in model.changes if change.get("styleType")]
    return export_manifest(fig, masters)


def run(fig=None, out_dir=None) -> list[str]:
    """Generate the style file and report the classes that were written."""
    fig_path = Path(fig) if fig else config.SOURCE_FILE
    directory = Path(out_dir) if out_dir else config.STYLES_DIR
    if not fig_path.is_file():
        raise SystemExit(f"нет файла {display(fig_path)}")

    model = Model(FigFile.load(fig_path))
    renderer = Renderer(model)
    content = renderer.render_file(directory)

    target = directory / config.STYLES_FILE
    write_scss(target, content)

    print(f"[styles] токенов доступно: {len(renderer.tokens)}")
    for name in renderer.classes:
        print(f"[styles]   .{name}")
    for warning in renderer.warnings:
        print(f"[styles] внимание: {warning}", file=sys.stderr)
    print(f"[styles] готово: {len(renderer.classes)} классов в {display(target)}")
    return renderer.classes


class Renderer:
    """Figma styles -> Sass class blocks."""

    def __init__(self, model: Model, *, images: Manifest | None = None) -> None:
        self.model = model
        self.tokens = TokenIndex(model)
        self.images = export_images(model) if images is None else images
        self.warnings: list[str] = []
        self.classes: list[str] = []

    def warn(self, style: Style, message: str) -> None:
        """Record a note about a style that could not be translated one-to-one."""
        self.warnings.append(f'{style.style_type} "{style.name}": {message}')

    def render_file(self, out_dir: Path | None = None) -> str:
        """Whole file: sections in ``STYLE_ORDER``, styles sorted by name inside a section."""
        sections: list[str] = []
        for style_type in STYLE_ORDER:
            blocks: list[str] = []
            for style in self._styles_of(style_type):
                block = self.style_block(style)
                if block:
                    blocks.extend(block)
            if blocks:
                sections.extend(render_group(style_type, blocks))

        lines = file_header("Стили Figma — цвета, типографика, эффекты.")
        lines.extend(self.import_lines(out_dir))
        lines.extend(sections)
        return "\r\n".join(lines)

    def import_lines(self, out_dir: Path | None = None) -> list[str]:
        """``@use`` for the token files this stylesheet reads.

        Sass модули ничего не «протекают» наружу, поэтому переменные токенов
        видны здесь, только если файл подключит их сам.

        Путь считается от каталога, куда попадёт файл стилей, до каталога
        сгенерированных токенов: файл и токены лежат в разных каталогах, а
        относительный путь в ``@use`` всегда от файла, где он написан.
        """
        modules = sorted(self.tokens.used_modules)
        if not modules:
            return []
        prefix = token_prefix(out_dir)
        return [f'@use "{prefix}{module}" as *;' for module in modules] + [""]

    def _styles_of(self, style_type: str) -> list[Style]:
        return sorted(
            (style for style in self.model.styles.values() if style.style_type == style_type),
            key=lambda style: sort_key(style.name),
        )

    def style_block(self, style: Style) -> list[str] | None:
        """One ``.class { ... }`` block, or ``None`` when the style is not rendered.

        Класс создаётся даже тогда, когда перенести нечего: пустое тело с
        комментарием «невозможно повторить» честнее молчаливого пропуска —
        видно, что стиль в Figma есть, а в CSS его нет. Исключение — стиль,
        удалённый в Figma мягко (``isSoftDeleted``).
        """
        class_name = normalize(style.name)
        if style.is_soft_deleted:
            return None

        declarations = self.declarations(style)

        block: list[str] = []
        if style.description:
            block.append(f"// {style.description}")
        block.append(f".{class_name} {{")
        if declarations:
            block.extend(f"  {declaration}" for declaration in declarations)
        else:
            block.append(f"  // {IMPOSSIBLE}")
        block.append("}")
        block.append("")
        self.classes.append(class_name)
        return block

    def declarations(self, style: Style) -> list[str] | None:
        """CSS declarations of a style, by style type."""
        node = style.node or {}
        if style.style_type == "FILL":
            return self.fill_declarations(style, node)
        if style.style_type == "STROKE":
            return self.stroke_declarations(style, node)
        if style.style_type == "TEXT":
            return self.text_declarations(style, node)
        if style.style_type == "EFFECT":
            return self.effect_declarations(style, node)
        if style.style_type == "GRID":
            self.warn(style, "сетка (GRID) в CSS не переносится")
            return None
        self.warn(style, f"тип стиля {style.style_type} не переносится в CSS")
        return None

    # ---------------------------------------------------------------- FILL

    def fill_declarations(self, style: Style, node: dict) -> list[str] | None:
        paints = node.get("fillPaints")
        layers = paint_layers(paints, self.resolve_paint, self.warner(style))
        if not layers:
            self.warn(style, "нет заливки")
            return None
        # Figma lists paints bottom-first, CSS lists background layers top-first.
        declarations = [f"background: {', '.join(reversed(layers))};"]
        declarations.extend(background_properties(paints, self.warner(style)))
        return declarations

    def solid(self, style: Style, paint: dict) -> str | None:
        """A solid paint: the bound token, or the raw colour."""
        return solid_color(paint, self.tokens.reference, self.warner(style))

    def warner(self, style: Style):
        """Warnings of one style as a plain callable, for the shared paint helpers."""
        return lambda message: self.warn(style, message)

    def resolve_paint(self, key: str) -> str | None:
        """What a paint key means in CSS: a token for a variable, a URL for an image.

        Figma links a paint to a variable through ``colorVar`` and an image paint
        through the hash of the image itself. Both arrive here as one string, so
        the token index is asked first and the export manifest second.
        """
        reference = self.tokens.reference(key)
        if reference is not None:
            return reference
        return self.images.url(key, config.IMAGES_URL)

    # -------------------------------------------------------------- STROKE

    def stroke_declarations(self, style: Style, node: dict) -> list[str] | None:
        declarations: list[str] = []
        weight = self.length(style, node.get("strokeWeight"), node.get("strokeWeightVar"), "толщина обводки")
        if weight is not None:
            declarations.append(f"border-width: {weight};")

        paint = _first_visible(node.get("strokePaints"))
        if paint is None:
            self.warn(style, "нет цвета обводки")
        elif paint.get("type") != "SOLID":
            self.warn(style, f"обводка {paint.get('type')} в CSS не переносится")
        else:
            color = self.solid(style, paint)
            if color is not None:
                declarations.append(f"border-color: {color};")
        return declarations or None

    def length(self, style: Style, value: object, binding: object, label: str) -> str | None:
        """A pixel length: the bound token or the raw number followed by ``px``."""
        key = alias_key(binding)
        if key is not None:
            reference = self.tokens.reference(key, "px")
            if reference is None:
                self.warn(style, f"{label}: переменная {key} не входит в токены")
                return None
            return reference
        if _is_number(value):
            return f"{number_to_css(value)}px"
        self.warn(style, f"{label}: значение не задано")
        return None

    # ---------------------------------------------------------------- TEXT

    def text_declarations(self, style: Style, node: dict) -> list[str] | None:
        """Типографика текстового стиля — общий разбор в :mod:`figma_gen.text`."""
        declarations = _text_declarations(node, self.tokens, self.warner(style))
        paragraph_spacing = bound(
            self.tokens, self.warner(style), consumed_fields(node).get("PARAGRAPH_SPACING"),
            "интервал между абзацами", unit="px",
        )
        if paragraph_spacing is None and _is_number(node.get("paragraphSpacing")):
            paragraph_spacing = f"{number_to_css(node['paragraphSpacing'])}px"
        if paragraph_spacing is not None:
            declarations.append(f"--figma-paragraph-spacing: {paragraph_spacing};")
        return declarations or None

    # -------------------------------------------------------------- EFFECT

    def effect_declarations(self, style: Style, node: dict) -> list[str] | None:
        """Effects of an effect style: shadows, blurs."""
        declarations: list[str] = []
        shadows: list[str] = []
        effects = node.get("effects")
        for effect in effects if isinstance(effects, list) else []:
            if not isinstance(effect, dict) or effect.get("visible") is False:
                continue
            effect_type = effect.get("type")
            if effect_type in ("DROP_SHADOW", "INNER_SHADOW"):
                shadow = self.shadow(style, effect)
                if shadow is not None:
                    shadows.append(shadow)
            elif effect_type == "LAYER_BLUR":
                blur = self.blur(style, effect, "размытие слоя")
                if blur is not None:
                    declarations.append(f"filter: blur({blur});")
            elif effect_type == "BACKGROUND_BLUR":
                blur = self.blur(style, effect, "размытие фона")
                if blur is not None:
                    declarations.append(f"backdrop-filter: blur({blur});")
            else:
                self.warn(style, f"эффект {effect_type} в CSS не переносится")
        if shadows:
            declarations.insert(0, f"box-shadow: {', '.join(shadows)};")
        return declarations or None

    def shadow(self, style: Style, effect: dict) -> str | None:
        """One drop/inner shadow as a ``box-shadow`` layer."""
        offset = effect.get("offset")
        offset = offset if isinstance(offset, dict) else {}
        x = offset.get("x")
        y = offset.get("y")
        x = f"{number_to_css(x)}px" if _is_number(x) else "0px"
        y = f"{number_to_css(y)}px" if _is_number(y) else "0px"

        blur = self.blur(style, effect, "радиус тени")
        if blur is None:
            return None

        spread = effect.get("spread")
        spread = f"{number_to_css(spread)}px" if _is_number(spread) and spread else "0px"

        color = self.shadow_color(style, effect)
        if color is None:
            return None

        parts = ["inset"] if effect.get("type") == "INNER_SHADOW" else []
        return " ".join([*parts, x, y, blur, spread, color])

    def shadow_color(self, style: Style, effect: dict) -> str | None:
        """Shadow colour: the bound token, or the raw colour."""
        key = alias_key(effect.get("colorVar"))
        if key is not None:
            reference = self.tokens.reference(key)
            if reference is not None:
                return reference
            self.warn(style, f"цвет тени: переменная {key} не входит в токены")
        color = effect.get("color")
        if isinstance(color, dict):
            return color_to_css(color)
        self.warn(style, "цвет тени: значение не задано")
        return None

    def blur(self, style: Style, effect: dict, label: str) -> str | None:
        """Blur radius: the bound token or the raw number followed by ``px``."""
        return self.length(style, effect.get("radius"), effect.get("radiusVar"), label)


def token_prefix(out_dir: Path | None) -> str:
    """Путь от каталога файла стилей до каталога сгенерированных токенов."""
    return config.scss_path(out_dir or config.STYLES_DIR, config.GENERATED_TOKENS_DIR)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="figma-gen styles",
        description=f"Стадия styles: figma.fig -> {config.STYLES_FILE}",
    )
    parser.add_argument(
        "--fig", help=f"входной .fig (по умолчанию {display(config.SOURCE_FILE)})"
    )
    parser.add_argument(
        "--out-dir", help=f"куда писать стили (по умолчанию {display(config.STYLES_DIR)})"
    )
    args = parser.parse_args(argv)
    run(fig=args.fig, out_dir=args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
