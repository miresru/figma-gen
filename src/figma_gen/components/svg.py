"""Контуры Figma в локальной системе координат SVG."""

from html import escape
from struct import unpack_from

from ..paint import alias_key, first_visible, paint_opacity
from ..source.figfile import FigFile
from ..tokens.values import color_to_css
from .model import GLYPH_TYPES, Node


# В commandsBlob за кодом команды идут координаты float32 little-endian.
PATH_COMMANDS = (("Z", 0), ("M", 2), ("L", 2), ("Q", 4), ("C", 6))
MATRIX_KEYS = ("m00", "m10", "m01", "m11", "m02", "m12")
IDENTITY = (1, 0, 0, 1, 0, 0)
VECTOR_PAINTS = (
    ("fillGeometry", "fillPaints", "--figma-vector-fill"),
    ("strokeGeometry", "strokePaints", "--figma-vector-stroke"),
)


def number(value: float) -> str:
    return format(value, ".8g")


def path_data(blob: bytes) -> str:
    commands = []
    offset = 0
    while offset < len(blob):
        opcode = blob[offset]
        if opcode >= len(PATH_COMMANDS):
            raise ValueError(f"неизвестная команда контура Figma: {opcode}")
        command, count = PATH_COMMANDS[opcode]
        offset += 1
        if offset + 4 * count > len(blob):
            raise ValueError("обрезанный контур Figma")
        values = unpack_from(f"<{count}f", blob, offset)
        commands.append(" ".join([command, *map(number, values)]))
        offset += 4 * count
    return " ".join(commands)


def has_paths(node: Node) -> bool:
    return (node.type in GLYPH_TYPES or bool(node.get("vectorData"))) and bool(
        node.get("fillGeometry") or node.get("strokeGeometry")
    )


def is_vector_tree(root: Node) -> bool:
    descendants = root.descendants()
    return any(has_paths(node) for node in descendants) and all(
        has_paths(node) or (node.type == "FRAME" and bool(node.children))
        for node in descendants
    )


def svg_children(root: Node, fig: FigFile, prefix: str) -> list[str]:
    """Вернуть разметку контуров, групп и масок без внешнего тега svg."""
    blobs = fig.blobs

    def paths(node: Node, outline: bool) -> list[str]:
        result = []
        for field, paint_field, property_name in VECTOR_PAINTS:
            paint = first_visible(node.get(paint_field))
            color = "white" if outline else "none"
            opacity = 1
            if not outline and paint is not None and paint.get("type") == "SOLID":
                raw_color = paint.get("color")
                if isinstance(raw_color, dict):
                    color = color_to_css(raw_color)
                if node is root and alias_key(paint.get("colorVar")):
                    color = f"var({property_name}, {color})"
                opacity = paint_opacity(paint)
            alpha = f' fill-opacity="{number(opacity)}"' if opacity != 1 else ""
            for geometry in node.get(field) or []:
                blob = blobs[geometry["commandsBlob"]]
                data = path_data(blob["bytes"] if isinstance(blob, dict) else blob)
                rule = "evenodd" if geometry.get("windingRule") == "EVENODD" else "nonzero"
                result.append(f'<path data-figma-node="{node.key}" d="{data}" fill="{escape(color)}" fill-rule="{rule}"{alpha}/>')
        return result

    def draw(node: Node, *, transformed: bool = True, outline: bool = False) -> list[str]:
        if node.get("visible") is False:
            return []
        lines = paths(node, outline) if has_paths(node) else []
        mask_open = False
        children = [] if has_paths(node) else node.children
        for child in children:
            if child.get("visible") is False:
                continue
            if child.get("mask"):
                if mask_open:
                    lines.append("</g>")
                mask_id = f"{prefix}-mask-{child.key.replace(':', '-')}"
                mask_type = child.get("maskType")
                mode = "luminance" if mask_type == "LUMINANCE" else "alpha"
                lines.append(f'<mask id="{mask_id}" style="mask-type:{mode}">')
                lines.extend(draw(child, outline=mask_type == "OUTLINE"))
                lines.append("</mask>")
                lines.append(f'<g mask="url(#{mask_id})">')
                mask_open = True
            else:
                lines.extend(draw(child, outline=outline))
        if mask_open:
            lines.append("</g>")

        attributes = []
        transform = node.get("transform") or {}
        matrix = tuple(transform.get(key, default) for key, default in zip(MATRIX_KEYS, IDENTITY))
        if transformed and matrix != IDENTITY:
            attributes.append(f'transform="matrix({" ".join(map(number, matrix))})"')
        opacity = node.get("opacity", 1)
        if opacity != 1 and not outline:
            attributes.append(f'opacity="{number(opacity)}"')
        if lines and attributes:
            return [f'<g {" ".join(attributes)}>', *lines, "</g>"]
        return lines

    return draw(root, transformed=False)
