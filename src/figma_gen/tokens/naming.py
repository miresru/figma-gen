"""Figma names -> Sass token names.

Pure helpers, no I/O. The rules mirror the ones the old ``figma/tokens.mjs``
generator used, so regenerating unchanged Figma data produces unchanged
token names.
"""

from __future__ import annotations

import re

from .errors import InvalidTokenName

# Figma allows almost anything in a name. Служебная пунктуация снимается сразу:
# разделители пути, обёртки внешних имён, типографские скобки. Всё, что не
# сводится к CSS-идентификатору, заменяется валидным символом.
_PUNCTUATION = re.compile(r"[\[\]:,]")
_SPACE_OR_SLASH = re.compile(r"[\s/]+")
_UNSAFE_SEGMENT = re.compile(r"[^a-z0-9_]+")
_REM_NAME = re.compile(r"^:([\d.,]+)rem:$")
_UNSAFE_FILE = re.compile(r"[^a-z0-9._-]+")
_ALLOWED = re.compile(r"^[a-z0-9_-]+$")


def token_file_name(collection_name: str) -> str:
    """Имя файла токенов по имени коллекции: ``[THEME]`` -> ``_theme.scss``.

    Правила нормализации те же, что для сегментов имени переменной, плюс замена
    всего, что осталось недопустимым в имени файла. Коллекция, начинающаяся с
    ``__``, файла не получает вовсе — её обрабатывает вызывающий код.
    """
    stem = normalize(collection_name)
    stem = _UNSAFE_FILE.sub("-", stem).strip("-.")
    return f"_{stem or 'collection'}.scss"


def is_service_name(name: str) -> bool:
    """Служебное имя Figma: ``__local__``, ``__TMP__/``, ``__temp__``.

    Признак — двойное подчёркивание в начале. Такие коллекции, группы и
    переменные в токены не попадают.
    """
    return str(name).startswith("__")


def normalize(segment: object) -> str:
    """Normalise one name segment: lowercase, service punctuation dropped, spaces and slashes to dashes.

    Всё, что не заменяется пробелом, слэшем или служебной пунктуацией,
    приводится к валидным символам заменой на ``-``: ``B&W`` -> ``b-w``,
    ``Line height %`` -> ``line-height``. Так имена Figma произвольной формы
    дают рабочее имя токена, а не отбраковываются.
    """
    text = _PUNCTUATION.sub("", str(segment).lower())
    text = _SPACE_OR_SLASH.sub("-", text)
    text = _UNSAFE_SEGMENT.sub("-", text)
    return re.sub(r"-{2,}", "-", text).strip("-")


def sort_key(name: str) -> tuple[str, str]:
    """Sort order of Figma names: case-insensitive, as JavaScript's `localeCompare` gives."""
    return name.casefold(), name


def split_name(name: str) -> tuple[str, str]:
    """Split a Figma variable name into ``(group, leaf)`` at the first slash."""
    slash = name.find("/")
    if slash == -1:
        return "", name
    return name[:slash], name[slash + 1 :]


def token_name(collection_name: str, group: str, leaf: str, mode_name: str | None = None) -> str:
    """Build ``<collection>_<mode>_<group>_<leaf>`` (the ``$`` is added by the caller).

    Коллекция, режим, группа и переменная разделяются подчёркиванием; внутри
    каждого сегмента пробелы и слэши уже стали дефисами, поэтому имя всегда
    разбирается обратно по ``_``.
    """
    segments = [normalize(collection_name)]
    if mode_name:
        segments.append(normalize(mode_name))
    if group:
        segments.append(normalize(group))
    segments.append(normalize(leaf))
    return join_token_segments(segments, collection_name, group, leaf, mode_name)


def join_token_segments(
    segments: list[str],
    collection_name: str,
    group: str,
    leaf: str,
    mode_name: str | None = None,
) -> str:
    """Собрать имя из готовых сегментов, проверив каждый.

    Отдельная функция нужна там, где сегментов больше обычного: у алиаса к нему
    добавляется режим переменной, на которую он ссылается.
    """
    for segment in segments:
        if not segment or not _ALLOWED.match(segment):
            raise InvalidTokenName(collection_name, group, leaf, mode_name, segment)
    return "_".join(segments)


def rem_from_name(name: object) -> str | None:
    """Read a rem size out of an external variable name such as ``:2rem:`` or ``:0,125rem:``.

    A comma is a decimal separator here; a leading dot gets a zero in front.
    """
    if name is None:
        return None
    match = _REM_NAME.match(str(name).strip())
    if not match:
        return None
    value = match.group(1).replace(",", ".")
    if value.startswith("."):
        value = "0" + value
    return f"{value}rem"
