"""Stage 1: ``figma/figma.fig`` -> variables dump.

ПРОВЕРЕНО: работает. Этап проверен вручную, результат верный.
Правки — только по явной просьбе.

Reads the local Figma file with no network access and writes its variables in
the shape the Figma MCP tool used to return, so the next stage (`tokens`) only
ever deals with one well-known JSON structure::

    {
      "meta": {"generator": ..., "source": ...},
      "collections": [{"id", "name", "remote", "modes": [{"modeId", "name"}],
                       "defaultModeId", "variableIds": [...]}],
      "variables":   [{"id", "name", "resolvedType", "variableCollectionId",
                       "description", "scopes", "remote", "valuesByMode": {...}}],
      "externalVariables": [{"id", "name", "resolvedType", "value"}]
    }

Values are plain JSON: colours as ``{"r", "g", "b", "a"}``, floats as numbers,
strings as strings, aliases as ``{"type": "VARIABLE_ALIAS", "id": ...}``.

Collections and variables imported from a library stay out of ``collections`` and
``variables``, the way the MCP tool left them out too. The ones a local alias
points at are kept as ``externalVariables``, which is all the `tokens` stage needs
to turn such an alias into a plain value.

An external variable carries values for every mode of its library collection, and
which of them the file actually chose is not written anywhere in the ``.fig``.
So one value is kept — the first mode of the library collection, in the order
Figma shows it. The choice is temporary by design: library values (``@media``
sizes, lorem text) are placeholders for hand-written ones.

Collections and variables the file marks as deleted (``isSoftDeleted``) are left
out as well: Figma does not show them, and only a file clean-up drops them for
good. The flag sits on the collection, so a variable is deleted together with
its collection.

Runnable on its own::

    figma-gen extract [--fig PATH] [--dump PATH]
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from .. import config
from ..config import display
from ..source.figfile import FigFile
from ..source.model import Model, Variable, VariableSet


def run(fig=None, dump=None) -> dict:
    """Write the variables dump and report what went into it."""
    fig_path = Path(fig) if fig else config.SOURCE_FILE
    dump_path = Path(dump) if dump else config.DUMP_PATH
    if not fig_path.is_file():
        raise SystemExit(f"нет файла {display(fig_path)}")

    data, warnings = build_dump(fig_path)
    dump_path.parent.mkdir(parents=True, exist_ok=True)
    with dump_path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
        handle.write("\n")

    print(f"[extract] {display(fig_path)} -> {display(dump_path)}")
    for line in _report(data):
        print(f"[extract] {line}")
    for warning in warnings:
        print(f"[extract] внимание: {warning}")
    return data


def build_dump(fig_path: Path) -> tuple[dict, list[str]]:
    """Decode `fig_path` and build the dump, plus notes about anything missing."""
    model = Model(FigFile.load(fig_path))

    library_variables: dict[str, Variable] = {}
    for variable in model.variables.values():
        library_key = (variable.node or {}).get("key")
        if library_key:
            library_variables[library_key] = variable

    warnings: list[str] = []
    externals: dict[str, dict] = {}

    def resolve_alias(target: str, owner: str) -> str:
        """Alias target -> variable id; library targets get registered as external."""
        if not target.startswith("asset:"):
            return f"VariableID:{target}"
        library_key = target[len("asset:") :]
        variable = library_variables.get(library_key)
        if variable is None:
            warnings.append(f"{owner}: внешняя переменная {library_key} не найдена в файле")
            return f"VariableID:{library_key}"
        identifier = variable_id(variable)
        externals[identifier] = external_variable(variable)
        return identifier

    variables = []
    skipped_variables = 0
    for variable in model.variables.values():
        if (variable.node or {}).get("key"):
            skipped_variables += 1
            continue
        if is_deleted(model, variable):
            skipped_variables += 1
            continue
        values_by_mode = {}
        for value in variable.values:
            if value.kind == "alias" and isinstance(value.value, str):
                values_by_mode[value.mode] = {
                    "type": "VARIABLE_ALIAS",
                    "id": resolve_alias(value.value, variable.name),
                }
            else:
                values_by_mode[value.mode] = plain(value.value)
        variables.append(
            {
                "id": variable_id(variable),
                "name": variable.name,
                "resolvedType": variable.resolved_type,
                "variableCollectionId": collection_of(model, variable),
                "description": (variable.node or {}).get("description") or "",
                "scopes": list(variable.scopes or []),
                "remote": bool((variable.node or {}).get("key")),
                "valuesByMode": values_by_mode,
            }
        )

    collections = []
    skipped_collections = 0
    for variable_set in model.variable_sets.values():
        if variable_set.is_library or variable_set.is_soft_deleted:
            skipped_collections += 1
            continue
        collections.append(
            {
                "id": collection_id(variable_set),
                "name": variable_set.name,
                "remote": variable_set.is_library,
                "modes": [{"modeId": mode.key, "name": mode.name} for mode in variable_set.modes],
                "defaultModeId": variable_set.modes[0].key if variable_set.modes else "",
                "variableIds": [
                    variable_id(variable)
                    for variable in variables_of(model, variable_set.key)
                ],
            }
        )

    data = {
        "meta": {
            "generator": config.GENERATOR,
            "source": display(fig_path),
            "libraryCollections": skipped_collections,
            "libraryVariables": skipped_variables,
        },
        "collections": collections,
        "variables": variables,
        "externalVariables": [
            {"id": identifier, **entry} for identifier, entry in sorted(externals.items())
        ],
    }
    return data, warnings


def external_variable(variable: Variable) -> dict:
    """Внешняя переменная для дампа: имя, тип и одно значение.

    Значений у библиотечной переменной столько же, сколько режимов в её наборе,
    а выбранный режим в ``.fig`` не записан. Берём первый — остальные всё равно
    переопределяются руками при вёрстке.
    """
    value = variable.values[0].value if variable.values else None
    return {
        "name": variable.name,
        "resolvedType": variable.resolved_type,
        "value": plain(value),
    }


def variable_id(variable: Variable) -> str:
    """MCP-style variable id: local guid, or ``<library key>/<version>`` for imported ones."""
    node = variable.node or {}
    library_key = node.get("key")
    if not library_key:
        return f"VariableID:{variable.key}"
    version = node.get("version")
    return f"VariableID:{library_key}/{version}" if version else f"VariableID:{library_key}"


def collection_id(variable_set: VariableSet) -> str:
    """MCP-style collection id: local guid, or ``<library key>/<version>`` for imported ones."""
    node = variable_set.node or {}
    library_key = node.get("key")
    if not library_key:
        return f"VariableCollectionId:{variable_set.key}"
    version = node.get("version")
    suffix = f"{library_key}/{version}" if version else library_key
    return f"VariableCollectionId:{suffix}"


def collection_of(model: Model, variable: Variable) -> str:
    """Collection id of a variable's set."""
    variable_set = model.variable_sets.get(variable.set_key)
    if variable_set is None:
        return f"VariableCollectionId:{variable.set_key}"
    return collection_id(variable_set)


def variables_of(model: Model, variable_set_key: str) -> list[Variable]:
    """Переменные коллекции.

    Удалённые переменные удаляются вместе с коллекцией: в файле Figma признак
    `isSoftDeleted` есть только у коллекции, поэтому фильтровать их надо через
    `set_key`, а не по самой переменной.
    """
    return [
        variable
        for variable in model.variables.values()
        if variable.set_key == variable_set_key
    ]


def is_deleted(model: Model, variable: Variable) -> bool:
    """Переменная из удалённой коллекции — в дамп не попадает."""
    variable_set = model.variable_sets.get(variable.set_key)
    return variable_set is None or variable_set.is_soft_deleted


def plain(value: object) -> object:
    """JSON-friendly copy: whole floats become integers, the way JS writes numbers."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return value
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def _report(data: dict) -> list[str]:
    """Human-readable summary of the dump."""
    collections = data["collections"]
    meta = data.get("meta") or {}
    lines = [
        f"коллекции: {len(collections)} "
        f"(библиотечных пропущено: {meta.get('libraryCollections', 0)})"
    ]
    variables = data["variables"]
    for collection in collections:
        count = len(collection["variableIds"])
        modes = len(collection["modes"])
        lines.append(f"  {collection['name']}: {count} переменных, режимов: {modes}")
    lines.append(
        f"переменные: {len(variables)} "
        f"(библиотечных пропущено: {meta.get('libraryVariables', 0)}), "
        f"внешние: {len(data['externalVariables'])}"
    )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="figma-gen extract",
        description="Стадия extract: figma/figma.fig -> дамп переменных",
    )
    parser.add_argument("--fig", help=f"входной .fig (по умолчанию {display(config.SOURCE_FILE)})")
    parser.add_argument("--dump", help=f"куда писать дамп (по умолчанию {display(config.DUMP_PATH)})")
    args = parser.parse_args(argv)
    run(fig=args.fig, dump=args.dump)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
