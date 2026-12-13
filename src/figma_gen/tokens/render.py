"""Stage 2: variables dump -> Sass token files.

ПРОВЕРЕНО: работает. Результат сверен с эталоном на ``figma.fig`` и ``MyWallet.fig``.
Правим только по явной просьбе.

Reads the dump written by the `extract` stage (or any JSON in the shape the
Figma MCP tool used to return) and writes one file per collection found in it,
named after the collection (``[THEME]`` -> ``_theme.scss``). Rules follow
``figma/rules.md`` and the old ``figma/tokens.mjs`` generator:

* collections whose name starts with ``__`` are drafts and get no file at all;
* variables are grouped by the part of the Figma name before the first ``/``;
* a group becomes ``// ---------- <group> ----------`` followed by a blank line;
* the mode segment appears in a token name only when the collection has more
  than one mode;
* aliases to local variables become ``$``-references expanded over the modes of
  the target variable, aliases to library variables keep one value: sizes encoded
  in a name such as ``:2rem:`` become plain ``rem`` values, everything else takes
  the library value;
* files use CRLF endings and end with a blank line, exactly as the committed
  token files do (the latest ``figma/tokens.mjs`` strips that last line), and
  carry a one-off header naming the generator.

Beyond ``figma/tokens.mjs`` two diagnostics are printed (they never change the
generated files): aliases to library variables that cannot be resolved are
reported, and a mode without a value is reported instead of emitting an
invalid token.

Runnable on its own::

    figma-gen tokens [--dump PATH] [--out-dir DIR] [--keep-dump]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .. import config
from ..config import display
from .errors import InvalidTokenName, InvalidTokenNames
from .naming import (
    is_service_name,
    join_token_segments,
    normalize,
    rem_from_name,
    sort_key,
    split_name,
    token_file_name,
)
from .values import value_to_css

# Variables whose name ends in `-t`, `-d` or `-v` are per-theme duplicates.
_THEME_SUFFIX = re.compile(r"-(t|d|v)$")

SEPARATOR = "// " + "=" * 60


def run(dump=None, out_dir=None, keep_dump=False) -> list[str]:
    """Generate the token files and report what was written."""
    dump_path = Path(dump) if dump else config.DUMP_PATH
    directory = Path(out_dir) if out_dir else config.GENERATED_TOKENS_DIR

    data = read_dump(dump_path)
    variables = {variable.get("id"): variable for variable in data["variables"]}
    collections = {collection.get("id"): collection for collection in data["collections"]}
    externals = {external.get("id"): external for external in data.get("externalVariables") or []}

    written: list[str] = []
    warnings: list[str] = []
    unavailable: set[str] = set()
    invalid: list[InvalidTokenName] = []

    for collection in token_collections(collections.values()):
        collection_name = collection.get("name") or ""
        file_name = token_file_name(collection_name)

        selected = select_variables(collection, variables)
        imports: set[str] = set()
        context = {
            "variables": variables,
            "collections": collections,
            "externals": externals,
            "unavailable": unavailable,
            "collection": collection,
            "mode_id": collection.get("defaultModeId"),
            "invalid": invalid,
            "imports": imports,
        }
        content, notes = render_token_file(collection, selected, context)

        target = directory / file_name
        write_scss(target, content)

        written.append(f"{file_name} ({collection_name}): {len(selected)} переменных")
        warnings.extend(notes)

    # Имя, которое Figma отдала, но SCSS не примет, — это не «одна кривая
    # переменная», а повод остановиться: иначе мусор разъедется по всему
    # каталогу токенов и всплывёт далеко от места правки.
    if invalid:
        raise SystemExit(f"[tokens] {InvalidTokenNames(invalid)}")

    index_name = write_token_index(directory)
    if index_name:
        written.append(f"{index_name}: сводка каталога")

    for line in written:
        print(f"[tokens] {line}")
    for warning in warnings:
        print(f"[tokens] внимание: {warning}", file=sys.stderr)
    for warning in sorted(unavailable):
        print(f"[tokens] внимание: {warning}", file=sys.stderr)
    print(f"[tokens] готово: {len(written)} файлов в {display(directory)}/")

    # The dump is one-shot: it is already spread over the token files.
    # When something threw above we never get here, so the dump stays for debugging.
    if not keep_dump:
        dump_path.unlink(missing_ok=True)

    return written


def read_dump(path: Path) -> dict:
    """Read the variables dump, or stop with an explanation of what is wrong with it."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise SystemExit(
            f"нет дампа {display(path)} — сначала запустите `figma-gen extract`, "
            "либо снимите переменные Figma через MCP (инструмент use_figma) "
            "и положите JSON сюда"
        )
    except OSError as error:
        raise SystemExit(f"{display(path)}: файл не читается: {error}")

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise SystemExit(f"{display(path)} не является корректным JSON: {error}")

    if not isinstance(data, dict) or not isinstance(data.get("variables"), list):
        raise SystemExit(f'{display(path)}: ожидался массив "variables"')
    if not isinstance(data.get("collections"), list):
        raise SystemExit(f'{display(path)}: ожидался массив "collections"')
    return data


def token_collections(collections) -> list[dict]:
    """Коллекции дампа, которые становятся токенами, — в порядке появления в файле.

    Служебные (``__local__``) пропускаются: они для черновиков и в токены не
    идут. Каталог настроек больше ничего не ограничивает — файл получает каждая
    рабочая коллекция, а имя файла берётся из её имени.
    """
    return [
        collection
        for collection in collections
        if not is_service_name(collection.get("name") or "")
    ]


def select_variables(collection: dict, variables: dict) -> list[dict]:
    """Variables of a collection that become tokens, sorted by Figma name."""
    selected = []
    for variable_id in collection.get("variableIds") or []:
        variable = variables.get(variable_id)
        if not variable:
            continue
        if variable.get("remote"):
            continue
        if not is_token_variable(variable.get("name") or ""):
            continue
        selected.append(variable)
    selected.sort(key=lambda variable: sort_key(variable.get("name") or ""))
    return selected


def is_token_variable(name: str) -> bool:
    """Whether a Figma variable name becomes a token.

    Service names (``__name__``) — both the whole name and the group before the
    slash — and the per-theme string duplicates (``BG/body-bg-1-t``, ``-d``,
    ``-v``) carry no value of their own, so they stay out of the token files —
    and out of the style classes that point at those tokens.
    """
    if is_service_name(name):
        return False
    if is_service_name(split_name(name)[0]):
        return False
    return not _THEME_SUFFIX.search(split_name(name)[1])


def render_token_file(collection: dict, variables: list[dict], context: dict) -> tuple[str, list[str]]:
    """Render one token file: ``(content, warnings)``."""
    by_group: dict[str, list[str]] = {}
    warnings: list[str] = []

    for variable in variables:
        group = split_name(variable.get("name") or "")[0]
        entries: list[str] = []

        description = variable.get("description")
        if description:
            entries.append(f"// {description}")

        values_by_mode = variable.get("valuesByMode") or {}
        for mode in collection.get("modes") or []:
            mode_id = mode.get("modeId")
            if mode_id in values_by_mode:
                rows = token_rows(
                    values_by_mode[mode_id],
                    variable,
                    {**context, "mode_id": mode_id},
                )
            else:
                # Имя проверяется и без значения: у переменной с недопустимым
                # именем причина должна попасть в список ошибок.
                name_of_token(collection, variable, mode_id, context["invalid"])
                rows = None
            if not rows:
                warnings.append(f"  {variable.get('name')}: значение не получено")
                continue
            for name, css in rows:
                entries.append(f"${name}: {css};")

        if not entries:
            continue
        by_group.setdefault(group, []).extend(entries + [""])

    lines = file_header(f'Токены Figma — коллекция "{collection.get("name")}".')
    if imports := context["imports"]:
        lines.extend(f'@use "{module}" as *;' for module in sorted(imports))
        lines.append("")
    for group, entries in by_group.items():
        lines.extend(render_group(group, entries))

    return "\r\n".join(lines), warnings


def render_group(group: str, lines: list[str]) -> list[str]:
    """Section header for one group: ``// ---------- <group> ----------``."""
    return [f"// ---------- {group or 'Без группы'} ----------", "", *lines, ""]


def mode_of(collection: dict, mode_id: object) -> dict | None:
    """Режим коллекции по его id."""
    return next((mode for mode in collection.get("modes") or [] if mode.get("modeId") == mode_id), None)


def segment_mode(collection: dict, mode_id: object) -> str | None:
    """Режим, который попадает в имя переменной.

    У одномодовой коллекции режима в имени нет: он ничего не различает. У
    многомодовой — есть, иначе две переменные одного имени слились бы в одну.
    """
    if len(collection.get("modes") or []) <= 1:
        return None
    mode = mode_of(collection, mode_id)
    return mode.get("name") if mode else None


def token_segments(collection: dict, variable: dict, mode_id: object) -> list[str]:
    """Сегменты имени переменной: коллекция, режим, группа, переменная."""
    segments = [normalize(collection.get("name") or "")]
    mode_name = segment_mode(collection, mode_id)
    if mode_name:
        segments.append(normalize(mode_name))
    group, leaf = split_name(variable.get("name") or "")
    if group:
        segments.append(normalize(group))
    segments.append(normalize(leaf))
    return segments


def name_of_target(collection: dict, variable: dict, mode_id: object) -> str | None:
    """Имя токена цели: ``[PRIMARY]_blue_text_normal-on-lite``.

    Режим в имени есть только у многомодовой коллекции, поэтому одна и та же
    переменная в однорежимной коллекции зовётся без него.
    """
    return name_of_token(collection, variable, mode_id)


def name_of_token(collection: dict, variable: dict, mode_id: object, invalid: list | None = None) -> str | None:
    """Token name with the mode segment, included only for multi-mode collections.

    ``None`` возвращается, когда имя содержит символы, недопустимые в SCSS;
    сама причина при этом попадает в ``invalid``.
    """
    return token_name_from(
        collection, variable, token_segments(collection, variable, mode_id), invalid
    )


def token_name_from(
    collection: dict,
    variable: dict,
    segments: list[str],
    invalid: list | None = None,
) -> str | None:
    """Проверить и склеить готовые сегменты имени, а ``None`` — если SCSS не примет."""
    group, leaf = split_name(variable.get("name") or "")
    try:
        return join_token_segments(
            segments,
            collection.get("name") or "",
            group,
            leaf,
            segment_mode(collection, None),
        )
    except InvalidTokenName as problem:
        if invalid is not None:
            invalid.append(problem)
        return None


def token_rows(value: object, variable: dict, context: dict) -> list | None:
    """Строки одной переменной в одном режиме — пары ``(имя, значение)``.

    Алиас на переменную многомодовой коллекции разворачивается во все её
    режимы, поэтому строк у переменной может быть больше, чем режимов у неё.
    """
    if isinstance(value, dict) and value.get("type") == "VARIABLE_ALIAS":
        return alias_rows(value, variable, context)

    css = value_to_css(value, variable.get("resolvedType"))
    if css is None:
        return None
    name = name_of_token(context["collection"], variable, context["mode_id"], context["invalid"])
    return [(name, css)] if name is not None else None


def alias_rows(value: dict, variable: dict, context: dict) -> list | None:
    """Строки алиаса: по строке на каждую комбинацию режимов вдоль цепочки целей.

    Имя строки — своё плюс режимы целей в порядке цепочки, значение — токен
    последней цели. Цепочка ``[THEME]_lite → [PRIMARY]_blue`` даёт
    ``$theme_lite_text_text-normal_blue: $primary_blue_text_normal-on-lite``.
    Внешние библиотеки — исключение: у них ссылку поставить не на что, поэтому
    подставляется значение.
    """
    target = context["variables"].get(value.get("id"))
    target_collection = (
        context["collections"].get(target.get("variableCollectionId")) if target else None
    )
    if target is None or target_collection is None:
        return external_rows(value, variable, context)

    own = token_segments(context["collection"], variable, context["mode_id"])
    return alias_chain_rows(variable, target, target_collection, own, context)


def alias_chain_rows(
    own_variable: dict,
    target: dict,
    target_collection: dict,
    segments: list[str],
    context: dict,
) -> list | None:
    """Развернуть цель во все её режимы, рекурсивно уходя вглубь по алиасам.

    Режим цели всегда пишется в имя и задаёт, какой режим цели взят. Если
    значение в этом режиме — снова алиас, режимы следующей цели дописываются
    дальше: у A (3 режима) → B (3) → C (4) выйдет 3 × 3 × 4 строк.
    """
    own_collection = context["collection"]
    rows: list = []
    for mode in target_collection.get("modes") or []:
        mode_id = mode.get("modeId")
        mode_name = mode.get("name")
        suffix = normalize(mode_name) if mode_name else None
        here = [*segments, suffix] if suffix else segments
        inner = (target.get("valuesByMode") or {}).get(mode_id)
        if isinstance(inner, dict) and inner.get("type") == "VARIABLE_ALIAS":
            deeper = context["variables"].get(inner.get("id"))
            deeper_collection = (
                context["collections"].get(deeper.get("variableCollectionId")) if deeper else None
            )
            if deeper is None or deeper_collection is None:
                continue
            nested = alias_chain_rows(own_variable, deeper, deeper_collection, here, context)
            if nested:
                rows.extend(nested)
            continue
        name = token_name_from(own_collection, own_variable, here, context["invalid"])
        target_name = token_name_from(
            target_collection, target, token_segments(target_collection, target, mode_id), None
        )
        if name is None or target_name is None:
            continue
        if target_collection.get("id") != own_collection.get("id"):
            module = token_file_name(target_collection.get("name") or "")
            context["imports"].add(Path(module).stem.removeprefix("_"))
        rows.append((name, f"${target_name}"))
    return rows or None


def external_missing_token() -> str:
    """Значение внешней переменной, которую не удалось прочитать.

    Ссылку на неё ставить нельзя: токена с таким именем в проекте нет. Место
    помечается ``null``, чтобы заполнить его руками.
    """
    return "null"


def external_rows(value: dict, variable: dict, context: dict) -> list | None:
    """Строки алиаса на переменную внешней библиотеки.

    Размер приезжает готовым в имени (``:3,5rem:``), остальные значения — из
    ``externalVariables``: у библиотечной переменной их по одному на каждый
    режим её набора, а выбранный в ``.fig`` не записан, поэтому берётся первый.
    """
    external = context["externals"].get(value.get("id"))
    name = value.get("name") or (external or {}).get("name")

    token = name_of_token(context["collection"], variable, context["mode_id"], context["invalid"])
    if token is None:
        return None

    rem = rem_from_name(name)
    if rem:
        return [(token, rem)]
    if external is None:
        return [(token, external_missing_token())]
    return external_rows_of(external, token)


def external_rows_of(external: dict, token: str) -> list | None:
    """Готовая строка из прочитанного значения внешней переменной."""
    css = value_to_css(external.get("value"), external.get("resolvedType"))
    if css is None:
        css = external_missing_token()
    return [(token, css)]


def file_header(title: str) -> list[str]:
    """Comment header shared by every generated file."""
    return [
        SEPARATOR,
        f"// {title}",
        "//",
        f"// Файл сгенерирован автоматически: {config.GENERATOR}.",
        "// Руками не правим — изменения перезапишутся.",
        SEPARATOR,
        "",
    ]


def write_token_index(directory: Path) -> str | None:
    """Сводный файл каталога токенов — ``_index.scss``.

    Зачем он нужен: остальные файлы токенов должны быть подключены, иначе
    Sass про них не знает. Подключать каждый руками — значит каждый раз
    править ``main.scss``, а его правки рано или поздно затрёт человек или
    скрипт. Поэтому генератор кладёт рядом файл-сводку, а в ``main.scss``
    человек пишет один раз и навсегда::

        @use '../tokens';

    Sass сам читает ``_index.scss``, когда просят каталог.

    Файлы собираются по маске ``_*.scss``, то есть сводка видит всё, что
    оказалось в каталоге, и добавлять сгенерированный файл в неё вручную не надо.
    Сам ``_index.scss`` из списка исключён, иначе модуль сослался бы на себя.

    Каталог — только сгенерированный: написанное руками лежит выше, и его
    подключает ручной ``tokens/_index.scss``.
    """
    modules = sorted(
        path.stem.lstrip("_")
        for path in directory.glob("_*.scss")
        if path.name != config.INDEX_FILE
    )
    if not modules:
        return None

    lines = file_header("Токены Figma — сводка.")
    for module in modules:
        lines.append(f'@forward "{module}";')
    lines.append("")

    target = directory / config.INDEX_FILE
    write_scss(target, "\r\n".join(lines))
    return config.INDEX_FILE


def write_scss(path: Path, content: str) -> None:
    """Write generated Sass with CRLF endings, creating the directory if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="figma-gen tokens",
        description="Стадия tokens: дамп переменных -> tokens/*.scss",
    )
    parser.add_argument("--dump", help=f"дамп переменных (по умолчанию {display(config.DUMP_PATH)})")
    parser.add_argument(
        "--out-dir",
        help=f"куда писать токены (по умолчанию {display(config.GENERATED_TOKENS_DIR)})",
    )
    parser.add_argument("--keep-dump", action="store_true", help="не удалять дамп после генерации")
    args = parser.parse_args(argv)
    run(dump=args.dump, out_dir=args.out_dir, keep_dump=args.keep_dump)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
