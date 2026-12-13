"""Command line entry point.

    figma-gen source info    <file.fig>
    figma-gen source schema  <file.fig> [--out FILE]
    figma-gen source message <file.fig> [--out FILE]
    figma-gen source nodes     <file.fig> [--type NAME]... [--out FILE]
    figma-gen source summary   <file.fig> [--out FILE]
    figma-gen source variables <file.fig> [--out FILE]
    figma-gen source styles    <file.fig> [--out FILE]
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from collections import Counter

from .figfile import FigFile
from .model import Model

STYLE_KEYS = (
    "styleType",
    "styleID",
    "styleIDTag",
    "styleIdForFill",
    "styleIdForStrokeFill",
    "styleIdForText",
    "styleIdForEffect",
    "styleIdForGrid",
)
VARIABLE_KEYS = (
    "variableData",
    "variableDataValues",
    "variableSetID",
    "variableResolvedType",
    "variableSetModes",
    "variableTokenName",
    "variableScopes",
)


def json_default(mode: str):
    def default(value):
        if isinstance(value, (bytes, bytearray)):
            raw = bytes(value)
            if mode == "hex":
                return {"$bytes": len(raw), "$hex": raw.hex()}
            if mode == "base64":
                return {"$bytes": len(raw), "$base64": base64.b64encode(raw).decode("ascii")}
            return {"$bytes": len(raw)}
        raise TypeError(f"not JSON serializable: {type(value)!r}")

    return default


def write_json(payload, out: str | None, mode: str) -> None:
    if out:
        with open(out, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=1, ensure_ascii=False, default=json_default(mode))
        print(f"wrote {out}")
    else:
        json.dump(payload, sys.stdout, indent=1, ensure_ascii=False, default=json_default(mode))
        sys.stdout.write("\n")


def guid_text(guid) -> str:
    if isinstance(guid, dict):
        for key in ("guid", "assetRef"):
            inner = guid.get(key)
            if inner:
                return guid_text(inner)
        if "sessionID" in guid or "localID" in guid:
            return f"{guid.get('sessionID')}:{guid.get('localID')}"
        if "key" in guid:
            return f"asset:{guid['key']}"
    return str(guid)


def cmd_info(args) -> None:
    print(FigFile.load(args.fig).describe())


def cmd_schema(args) -> None:
    fig = FigFile.load(args.fig)
    payload = {
        "definitions": [definition.as_dict() for definition in fig.schema.definitions],
    }
    write_json(payload, args.out, args.bytes)


def cmd_message(args) -> None:
    write_json(FigFile.load(args.fig).message, args.out, args.bytes)


def cmd_nodes(args) -> None:
    fig = FigFile.load(args.fig)
    wanted = set(args.type or ())
    changes = fig.node_changes
    if wanted:
        changes = [change for change in changes if FigFile.node_type(change) in wanted]

    if args.out:
        write_json({"nodeChanges": changes}, args.out, args.bytes)
        return

    print(f"{len(changes)} node change(s)")
    for index, change in enumerate(changes):
        name = change.get("name") or ""
        guid = guid_text(change.get("guid"))
        print(f"{index:>4}  {FigFile.node_type(change):<26} {guid:<12} {name}")


def cmd_summary(args) -> None:
    fig = FigFile.load(args.fig)
    changes = fig.node_changes
    variable_sets = []
    variables = []
    style_nodes = []

    for index, change in enumerate(changes):
        node_type = FigFile.node_type(change)
        if node_type == "VARIABLE_SET":
            variable_sets.append(
                {
                    "index": index,
                    "guid": guid_text(change.get("guid")),
                    "name": change.get("name"),
                    "modes": change.get("variableSetModes"),
                    "keys": sorted(change.keys()),
                }
            )
        elif node_type == "VARIABLE":
            variables.append(
                {
                    "index": index,
                    "guid": guid_text(change.get("guid")),
                    "name": change.get("name"),
                    "set": guid_text(change.get("variableSetID")),
                    "resolvedType": change.get("variableResolvedType"),
                    "scopes": change.get("variableScopes"),
                    "tokenName": change.get("variableTokenName"),
                    "values": change.get("variableDataValues"),
                }
            )
        # style related nodes are recognised by the fields they carry
        if any(key in change for key in STYLE_KEYS):
            style_nodes.append(
                {
                    "index": index,
                    "type": node_type,
                    "name": change.get("name"),
                    "style": {key: change[key] for key in STYLE_KEYS if key in change},
                }
            )

    payload = {
        "file": str(fig.path),
        "magic": fig.container.magic,
        "version": fig.container.version,
        "schemaDefinitions": len(fig.schema),
        "schemaKinds": fig.schema.counts(),
        "messageKeys": {key: (len(value) if isinstance(value, (list, bytes)) else value)
                        for key, value in fig.message.items()
                        if not isinstance(value, str) or len(value) < 40},
        "nodeChangeCount": len(changes),
        "nodeTypes": fig.type_counts(),
        "variableSets": variable_sets,
        "variables": variables,
        "styleNodes": style_nodes,
    }

    if args.out:
        write_json(payload, args.out, args.bytes)
        return

    print(f"node changes : {len(changes)}")
    print("node types   :")
    for name, count in Counter({k: v for k, v in fig.type_counts().items()}).most_common():
        print(f"  {count:>4}  {name}")
    print(f"variable sets: {len(variable_sets)}")
    for entry in variable_sets:
        print(f"  {entry['guid']:<10} {entry['name']}")
    print(f"variables    : {len(variables)}")
    for entry in variables:
        print(f"  {entry['guid']:<10} {entry['set']:<8} {entry['resolvedType']:<8} {entry['name']}")
    print(f"style nodes  : {len(style_nodes)}")
    for entry in style_nodes:
        print(f"  {entry['index']:>4} {entry['type']:<20} {entry['name']}")


def cmd_variables(args) -> None:
    model = Model(FigFile.load(args.fig))
    payload = {
        "variableSets": [entry.as_dict() for entry in model.variable_sets.values()],
        "variables": [entry.as_dict() for entry in model.variables.values()],
        "unresolvedSets": model.unresolved_sets(),
    }
    if args.out:
        write_json(payload, args.out, args.bytes)
        return

    print(f"sets     : {len(model.variable_sets)}")
    for entry in model.variable_sets.values():
        modes = ", ".join(mode.name for mode in entry.modes)
        flags = " [library]" if entry.is_library else ""
        flags += " [deleted]" if entry.is_soft_deleted else ""
        print(f"  {entry.key:<12} {entry.name:<12} modes: {modes}{flags}")
    print(f"variables: {len(model.variables)}")
    for entry in model.variables.values():
        for value in entry.values:
            print(f"  {entry.key:<8} {entry.name:<24} {value.mode_name:<14} {value.kind:<8} {value.value}")
    if payload["unresolvedSets"]:
        print("unresolved sets:", ", ".join(payload["unresolvedSets"]))


def cmd_styles(args) -> None:
    model = Model(FigFile.load(args.fig))
    payload = {
        "styles": [entry.as_dict() for entry in model.styles.values()],
        "styleUsages": [usage.as_dict() for usage in model.style_usages],
        "unresolvedStyles": model.unresolved_styles(),
    }
    if args.out:
        write_json(payload, args.out, args.bytes)
        return

    print(f"masters: {len(model.styles)}")
    for entry in model.styles.values():
        flags = " [deleted]" if entry.is_soft_deleted else ""
        print(f"  {entry.key:<8} {entry.style_type:<8} {entry.name}{flags}")
    print(f"usages : {len(model.style_usages)}")
    for usage in model.style_usages:
        print(f"  #{usage.node_index:<4} {usage.node_type:<18} {usage.field:<22} -> "
              f"{usage.style_key} {usage.style_name}")
    if payload["unresolvedStyles"]:
        print("unresolved styles:", ", ".join(payload["unresolvedStyles"]))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(    prog="figma-gen source", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, help_text):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("fig", help="path to a .fig file")
        sub.set_defaults(handler=handler)
        return sub

    add("info", cmd_info, "show the container layout")
    for name, handler, help_text in (
        ("schema", cmd_schema, "dump the embedded Kiwi schema as JSON"),
        ("message", cmd_message, "dump the decoded Message as JSON"),
    ):
        sub = add(name, handler, help_text)
        sub.add_argument("--out", help="write JSON to this file instead of stdout")
        sub.add_argument("--bytes", choices=("size", "hex", "base64"), default="size",
                         help="how to represent byte arrays (default: size)")

    nodes = add("nodes", cmd_nodes, "list node changes")
    nodes.add_argument("--type", action="append", help="only this node type (repeatable)")
    nodes.add_argument("--out", help="write JSON to this file instead of stdout")
    nodes.add_argument("--bytes", choices=("size", "hex", "base64"), default="size")

    summary = add("summary", cmd_summary, "counts, variables and style nodes")
    summary.add_argument("--out", help="write JSON to this file instead of stdout")
    summary.add_argument("--bytes", choices=("size", "hex", "base64"), default="size")

    for name, handler, help_text in (
        ("variables", cmd_variables, "extract variables and their per-mode values"),
        ("styles", cmd_styles, "extract style masters and their consumers"),
    ):
        sub = add(name, handler, help_text)
        sub.add_argument("--out", help="write JSON to this file instead of stdout")
        sub.add_argument("--bytes", choices=("size", "hex", "base64"), default="size")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.handler(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
