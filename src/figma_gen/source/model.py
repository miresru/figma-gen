"""Semantic layer: turns a raw decoded `Message` into variables and styles.

The wire format is deliberately dumb - everything is a flat list of node
changes. This module restores the relations the design system needs:

* a variable belongs to a variable set (collection) and carries one value per
  mode of that set;
* a style is a node carrying `styleType`; its own `guid` is the style id other
  nodes reference through `styleIdForFill` / `styleIdForStrokeFill` /
  `styleIdForText` / `styleIdForEffect` / `styleIdForGrid`;
* a paint or an effect may be bound to a variable through `colorVar`,
  `radiusVar`, ... or, for gradients, through `stopsVar[]`.

Local references are `{sessionID, localID}` pairs (`26:2`), library references
are `{key}` asset refs (`asset:9a007af6...`). Both are folded into one
comparable key by `guid_key`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .figfile import FigFile

STYLE_TYPE_KEYS = {
    "styleIdForFill": "FILL",
    "styleIdForStrokeFill": "STROKE",
    "styleIdForText": "TEXT",
    "styleIdForEffect": "EFFECT",
    "styleIdForGrid": "GRID",
}

PAINT_KEYS = ("fillPaints", "strokePaints", "backgroundPaints")
VARIABLE_BINDING_KEYS = (
    "colorVar",
    "radiusVar",
    "widthVar",
    "heightVar",
    "opacityVar",
    "spacingVar",
    "fontSizeVar",
    "fontFamilyVar",
    "fontWeightVar",
    "lineHeightVar",
    "letterSpacingVar",
    "strokeWeightVar",
    "cornerRadiusVar",
    "textContentVar",
    "topLeftRadiusVar",
    "topRightRadiusVar",
    "bottomLeftRadiusVar",
    "bottomRightRadiusVar",
    "horizontalPaddingVar",
    "verticalPaddingVar",
    "itemSpacingVar",
    "counterAxisSpacingVar",
    "minWidthVar",
    "maxWidthVar",
    "minHeightVar",
    "maxHeightVar",
    "effectsVar",
    "visibleVar",
)
VALUE_KEYS = ("colorValue", "floatValue", "textValue", "boolValue", "alias", "expressionValue", "mapValue")


def guid_key(ref) -> str:
    """Fold any GUID-shaped value into one comparable string."""
    if isinstance(ref, dict):
        for wrapper in ("guid", "assetRef"):
            inner = ref.get(wrapper)
            if inner:
                return guid_key(inner)
        if ref.get("key"):
            return f"asset:{ref['key']}"
        if "sessionID" in ref or "localID" in ref:
            return f"{ref.get('sessionID', 0)}:{ref.get('localID', 0)}"
    if ref is None:
        return ""
    return str(ref)


@dataclass
class Mode:
    key: str
    name: str
    sort_position: str = ""


@dataclass
class VariableValue:
    mode: str
    mode_name: str
    data_type: str
    resolved_type: str
    kind: str
    value: object

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "modeName": self.mode_name,
            "dataType": self.data_type,
            "resolvedDataType": self.resolved_type,
            "kind": self.kind,
            "value": self.value,
        }


@dataclass
class VariableSet:
    key: str
    name: str
    modes: list[Mode] = field(default_factory=list)
    is_publishable: bool | None = None
    is_soft_deleted: bool = False
    is_library: bool = False
    source_library_key: str | None = None
    node: dict = field(default_factory=dict)

    def mode_name(self, mode_key: str) -> str:
        for mode in self.modes:
            if mode.key == mode_key:
                return mode.name
        return mode_key

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "isLibrary": self.is_library,
            "isSoftDeleted": self.is_soft_deleted,
            "isPublishable": self.is_publishable,
            "modes": [{"key": mode.key, "name": mode.name} for mode in self.modes],
        }


@dataclass
class Variable:
    key: str
    name: str
    set_key: str
    set_name: str
    resolved_type: str | None
    scopes: list[str] | None
    values: list[VariableValue] = field(default_factory=list)
    node: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "set": self.set_key,
            "setName": self.set_name,
            "resolvedDataType": self.resolved_type,
            "scopes": self.scopes,
            "values": [value.as_dict() for value in self.values],
        }


@dataclass
class Style:
    key: str
    name: str
    style_type: str
    description: str | None = None
    is_soft_deleted: bool = False
    is_publishable: bool | None = None
    node: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "styleType": self.style_type,
            "description": self.description,
            "isSoftDeleted": self.is_soft_deleted,
            "isPublishable": self.is_publishable,
        }


@dataclass
class StyleUsage:
    node_index: int
    node_type: str
    node_name: str
    field: str
    style_key: str
    style_name: str | None

    def as_dict(self) -> dict:
        return {
            "nodeIndex": self.node_index,
            "nodeType": self.node_type,
            "nodeName": self.node_name,
            "field": self.field,
            "style": self.style_key,
            "styleName": self.style_name,
        }


class Model:
    """Variables and styles extracted from a `.fig` file."""

    def __init__(self, fig: FigFile) -> None:
        self.fig = fig
        self.changes: list[dict] = fig.node_changes
        self.variable_sets: dict[str, VariableSet] = {}
        self.variables: dict[str, Variable] = {}
        self.styles: dict[str, Style] = {}
        self.style_usages: list[StyleUsage] = []
        self._collect()

    def _collect(self) -> None:
        for index, change in enumerate(self.changes):
            node_type = FigFile.node_type(change)
            if node_type == "VARIABLE_SET":
                self._add_set(change)
            elif node_type == "VARIABLE":
                self._add_variable(change)
            style_type = change.get("styleType")
            if style_type:
                key = guid_key(change.get("guid"))
                self.styles[key] = Style(
                    key=key,
                    name=change.get("name") or "",
                    style_type=style_type,
                    description=change.get("styleDescription") or change.get("description"),
                    is_soft_deleted=bool(change.get("isSoftDeleted")),
                    is_publishable=change.get("isPublishable"),
                    node=change,
                )
            for field_name in STYLE_TYPE_KEYS:
                if field_name in change:
                    style_key = guid_key(change[field_name])
                    master = self.styles.get(style_key)
                    self.style_usages.append(
                        StyleUsage(
                            node_index=index,
                            node_type=node_type,
                            node_name=change.get("name") or "",
                            field=field_name,
                            style_key=style_key,
                            style_name=master.name if master else None,
                        )
                    )

    def _add_set(self, change: dict) -> None:
        key = f"asset:{change['key']}" if change.get("key") else guid_key(change.get("guid"))
        modes = [
            Mode(
                key=guid_key(mode.get("id")),
                name=mode.get("name") or "",
                sort_position=mode.get("sortPosition") or "",
            )
            for mode in change.get("variableSetModes") or []
        ]
        modes.sort(key=lambda mode: mode.sort_position)
        self.variable_sets[key] = VariableSet(
            key=key,
            name=change.get("name") or "",
            modes=modes,
            is_publishable=change.get("isPublishable"),
            is_soft_deleted=bool(change.get("isSoftDeleted")),
            is_library=bool(change.get("key")),
            source_library_key=change.get("sourceLibraryKey"),
            node=change,
        )

    def _add_variable(self, change: dict) -> None:
        set_key = guid_key(change.get("variableSetID"))
        collection = self.variable_sets.get(set_key)
        values = []
        for entry in (change.get("variableDataValues") or {}).get("entries") or []:
            mode_key = guid_key(entry.get("modeID"))
            data = entry.get("variableData") or {}
            kind, value = _decode_value(data.get("value"))
            values.append(
                VariableValue(
                    mode=mode_key,
                    mode_name=collection.mode_name(mode_key) if collection else mode_key,
                    data_type=data.get("dataType"),
                    resolved_type=data.get("resolvedDataType"),
                    kind=kind,
                    value=value,
                )
            )
        key = guid_key(change.get("guid"))
        self.variables[key] = Variable(
            key=key,
            name=change.get("name") or "",
            set_key=set_key,
            set_name=collection.name if collection else "",
            resolved_type=change.get("variableResolvedType"),
            scopes=change.get("variableScopes"),
            values=values,
            node=change,
        )

    def variable(self, ref) -> Variable | None:
        return self.variables.get(guid_key(ref))

    def style(self, ref) -> Style | None:
        return self.styles.get(guid_key(ref))

    def style_usages_for(self, style_key: str) -> list[StyleUsage]:
        return [usage for usage in self.style_usages if usage.style_key == style_key]

    def unresolved_sets(self) -> list[str]:
        return sorted({var.set_key for var in self.variables.values() if not var.set_name})

    def unresolved_styles(self) -> list[str]:
        return sorted({usage.style_key for usage in self.style_usages if usage.style_name is None})

    def report(self) -> dict:
        return {
            "variableSets": [entry.as_dict() for entry in self.variable_sets.values()],
            "variables": [entry.as_dict() for entry in self.variables.values()],
            "styles": [entry.as_dict() for entry in self.styles.values()],
            "styleUsages": [usage.as_dict() for usage in self.style_usages],
            "unresolvedSets": self.unresolved_sets(),
            "unresolvedStyles": self.unresolved_styles(),
        }


def _decode_value(value: dict | None) -> tuple[str, object]:
    """Turn a `VariableAnyValue` into (kind, python value)."""
    if not value:
        return "empty", None
    for key in VALUE_KEYS:
        if key in value:
            payload = value[key]
            if key == "alias":
                return "alias", guid_key(payload)
            if key == "colorValue":
                return "color", {
                    "r": payload.get("r"),
                    "g": payload.get("g"),
                    "b": payload.get("b"),
                    "a": payload.get("a"),
                }
            return key[: -len("Value")] if key.endswith("Value") else key, payload
    return "unknown", None


def variable_bindings(change: dict) -> list[tuple[str, str]]:
    """Every `(field, variable key)` binding found on a node change."""
    found: list[tuple[str, str]] = []
    for key in VARIABLE_BINDING_KEYS:
        if key in change:
            found.append((key, guid_key(change[key])))
    for paint_key in PAINT_KEYS:
        for paint in change.get(paint_key) or []:
            for key, target in _paint_bindings(paint):
                found.append((f"{paint_key}.{key}", target))
    for effect in change.get("effects") or []:
        for key in VARIABLE_BINDING_KEYS:
            if key in effect:
                found.append((f"effects.{key}", guid_key(effect[key])))
    return found


def _paint_bindings(paint: dict) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for key in VARIABLE_BINDING_KEYS:
        if key in paint:
            found.append((key, guid_key(paint[key])))
    for index, stop in enumerate(paint.get("stopsVar") or []):
        for key in VARIABLE_BINDING_KEYS:
            if key in stop:
                found.append((f"stopsVar[{index}].{key}", guid_key(stop[key])))
    return found
