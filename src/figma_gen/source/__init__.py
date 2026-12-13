"""Локальный разбор файлов Figma ``.fig`` без сети.

Конвейер::

    .fig (ZIP) -> canvas.fig -> [блок схемы, блок сообщения]
               -> бинарная схема Kiwi -> разобранное `Message`

На выходе — обычный вложенный `dict` той же формы, что и в сетевом протоколе,
поэтому из него можно собрать токены, классы стилей или компоненты, не обращаясь
к Figma и не привлекая языковую модель.

ПРОВЕРЕНО (read-only, менять нельзя)
------------------------------------
Модуль проверен на двух файлах: ``figma/figma.fig`` и крупном
``figma/MyWallet.fig`` (27 МБ; сообщение 2.4 МБ сжатых -> 11.9 МБ развёрнутых,
8901 узел). Распаковка идёт целиком в память, на диск ничего не пишется, чанки
читаются до последнего байта. Руками модуль не запускается — он работает внутри
стадий. Правки здесь не нужны: сломать проверенное легче, чем починить.
"""

from __future__ import annotations

from .container import FigContainer, canvas_bytes, inflate_chunk, split_chunks
from .figfile import FigFile
from .kiwi import ByteBuffer, Decoder, Definition, Field, Schema, decode_binary_schema
from .model import (
    Mode,
    Model,
    Style,
    StyleUsage,
    Variable,
    VariableSet,
    VariableValue,
    guid_key,
    variable_bindings,
)

__all__ = [
    "ByteBuffer",
    "Decoder",
    "Definition",
    "Field",
    "FigContainer",
    "FigFile",
    "Mode",
    "Model",
    "Schema",
    "Style",
    "StyleUsage",
    "Variable",
    "VariableSet",
    "VariableValue",
    "canvas_bytes",
    "decode_binary_schema",
    "guid_key",
    "inflate_chunk",
    "split_chunks",
    "variable_bindings",
]
