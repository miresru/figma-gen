"""Сводка токенов: guid переменной Figma -> имя Sass-переменной.

Нужна и стилям, и компонентам: в файле Figma ссылка на переменную хранится как
guid (`45:24`), а в Sass у переменной уже есть готовое имя
(`$test-window-padding`). Таблица строится один раз на файл и заодно помнит,
какие файлы токенов пришлось затронуть, — чтобы в шапку сгенерированного SCSS
попали нужные ``@use``. Без них Sass не увидит переменные: модули ничего не
«протекают» наружу сами по себе.
"""

from __future__ import annotations

import re
from pathlib import Path

from .. import config
from ..paint import is_number
from .errors import InvalidTokenName
from .naming import is_service_name, normalize, rem_from_name, split_name, token_file_name, token_name
from .render import is_token_variable
from .values import number_to_css

# Значение токена, в котором единица измерения уже своя: `16`, `2rem`, `50%`.
_MEASURE = re.compile(r"^-?\d+(?:\.\d+)?([a-z%]+)$", re.IGNORECASE)


def module_name(file_name: str) -> str:
    """Имя Sass-модуля по имени файла токенов: ``_test.scss`` -> ``test``."""
    return Path(file_name).stem.lstrip("_")


def own_unit(name: object, value: object) -> str | None:
    """Единица измерения, которая уже внутри значения токена.

    Числовые токены Figma безразмерные, поэтому единицу к ним дописывает тот,
    кто ссылается: ``#{$size}px``. Но размер может приехать из внешней
    библиотеки в виде имени ``:2rem:`` — тогда единица уже в значении, и
    ``#{$padding}px`` дало бы невалидное ``2rempx``.
    """
    if rem_from_name(name):
        return "rem"
    if isinstance(value, str):
        match = _MEASURE.match(value.strip())
        if match:
            return match.group(1)
    return None


def kind_of(resolved_type: str | None) -> str:
    """Сорт токена.

    Цвета подставляются в CSS как есть, числам нужна интерполяция
    (``#{$x}px``), остальное — строки: в кавычках это просто ``$имя``, а без
    кавычек ``#{$имя}``.
    """
    if resolved_type == "COLOR":
        return "color"
    if resolved_type == "FLOAT":
        return "number"
    return "text"


def default_alias_suffix(model, variable, mode: str) -> str | None:
    """Режимы целей алиаса в том же порядке, что при генерации токенов."""
    modes = []
    seen = set()
    while True:
        identity = (variable.key, mode)
        if identity in seen:
            return None
        seen.add(identity)
        value = next((value for value in variable.values if value.mode == mode), None)
        if value is None:
            return None
        if value.kind != "alias":
            return "".join(f"_{name}" for name in modes)
        if not modes and isinstance(value.value, str) and value.value.startswith("asset:"):
            return ""
        variable = model.variables.get(value.value)
        if variable is None:
            return None
        collection = model.variable_sets.get(variable.set_key)
        if collection is None or not collection.modes:
            return None
        default = collection.modes[0]
        mode = default.key
        if name := normalize(default.name):
            modes.append(name)


class TokenIndex:
    """Токены коллекций дампа, доступные по guid переменной.

    В таблицу не попадают ровно те переменные, которых нет среди токенов:
    библиотечные, удалённые, служебные коллекции (``__local__``) и служебные
    имена (``__...__``, суффиксы ``-t``/``-d``/``-v``). Поэтому ссылка на такую
    переменную честно попадает в предупреждения, а не пропадает молча.
    """

    def __init__(self, model) -> None:
        self.variable_sets = model.variable_sets
        self.library_variables = {}
        self.library_lengths: dict[str, str] = {}
        # guid переменной -> имя Sass-переменной без `$`
        self.names: dict[str, str] = {}
        self.mode_names: dict[tuple[str, str], str] = {}
        self.active_modes: dict[str, str] = {}
        self.collections: dict[str, str] = {}
        # guid переменной -> сорт токена (`color` / `number` / `text`)
        self.kinds: dict[str, str] = {}
        # guid переменной -> имя модуля токенов (`test`, `theme`)
        self.modules: dict[str, str] = {}
        # guid переменной -> её значение (для проверок и отладки)
        self.values: dict[str, object] = {}
        # guid переменной -> единица измерения внутри значения (`rem`), если есть
        self.own_units: dict[str, str] = {}
        # переменные, чьё имя SCSS не примет (список ведёт стадия токенов)
        self.invalid: list[InvalidTokenName] = []
        # файлы токенов, на которые сослались при отрисовке
        self.used_modules: set[str] = set()

        # Библиотечные переменные лежат в файле отдельно и зовутся по-своему
        # (`:2rem:`). Ссылка на такую переменную хранит не guid, а библиотечный
        # ключ, поэтому имена собираем заранее — по одному проходу.
        library_names: dict[str, str] = {}
        for variable in model.variables.values():
            library_key = (variable.node or {}).get("key")
            if library_key:
                library_names[library_key] = variable.name
                self.library_variables[f"asset:{library_key}"] = variable

        for variable in model.variables.values():
            variable_set = model.variable_sets.get(variable.set_key)
            if variable_set is None:
                continue
            if variable_set.is_library or variable_set.is_soft_deleted:
                continue
            if is_service_name(variable_set.name):
                continue
            if not is_token_variable(variable.name):
                continue

            # Режим участвует в имени только у многомодовых коллекций (`[THEME]`).
            mode_name = variable_set.modes[0].name if len(variable_set.modes) > 1 else None
            group, leaf = split_name(variable.name)
            try:
                name = token_name(variable_set.name, group, leaf, mode_name)
            except InvalidTokenName as problem:
                # Список уже собирает стадия токенов: здесь только не даём
                # сводке упасть раньше и потерять остальные ссылки.
                self.invalid.append(problem)
                continue
            if not variable_set.modes:
                continue
            suffix = default_alias_suffix(model, variable, variable_set.modes[0].key)
            if suffix is None:
                continue
            self.names[variable.key] = name + suffix
            self.collections[variable.key] = variable_set.key
            for mode in variable_set.modes[1:]:
                suffix = default_alias_suffix(model, variable, mode.key)
                if suffix is None:
                    continue
                try:
                    self.mode_names[variable.key, mode.key] = (
                        token_name(variable_set.name, group, leaf, mode.name) + suffix
                    )
                except InvalidTokenName:
                    continue
            self.kinds[variable.key] = kind_of(variable.resolved_type)
            self.modules[variable.key] = module_name(token_file_name(variable_set.name))
            value = variable.values[0].value if variable.values else None
            self.values[variable.key] = value
            unit = own_unit(variable.name, value)
            if unit is None and isinstance(value, str) and value.startswith("asset:"):
                # Значение приехало из внешней библиотеки: единица измерения
                # написана в имени библиотечной переменной (`:2rem:`), а не
                # здесь. Иначе к ссылке приклеилось бы `px` и вышло `2rempx`.
                unit = own_unit(library_names.get(value[len("asset:") :], ""), None)
            if unit:
                self.own_units[variable.key] = unit

    def __len__(self) -> int:
        return len(self.names)

    def value_of(self, key: str | None) -> object:
        """Значение токена по guid — для тех мест, где его надо посмотреть."""
        return self.values.get(key) if key else None

    def library_length(self, key: str | None) -> str | None:
        """Длина из напрямую подключённой библиотечной переменной Figma."""
        variable = self.library_variables.get(key)
        if variable is None:
            return None
        collection = self.variable_sets.get(variable.set_key)
        if collection is None or collection.is_soft_deleted or not collection.modes:
            return None
        mode_key = self.active_modes.get(collection.key, collection.modes[0].key)
        mode = next((entry for entry in collection.modes if entry.key == mode_key), None)
        value = next((entry.value for entry in variable.values if entry.mode == mode_key), None)
        if mode is None:
            return None
        length = rem_from_name(variable.name)
        if length is None:
            if not is_number(value):
                return None
            length = f"{number_to_css(value)}px"
        group, leaf = split_name(variable.name)
        try:
            name = token_name(
                f"figma-{collection.name}", group, leaf,
                mode.name if len(collection.modes) > 1 else None,
            )
        except InvalidTokenName:
            return None
        self.library_lengths[name] = length
        return f"${name}"

    def reference(self, key: str | None, unit: str = "", quoted: bool = True) -> str | None:
        """Ссылка на токен по guid переменной, либо ``None``, если это не токен.

        Три случая, потому что Sass подставляет значения по-разному:

        * цвет — ``$имя``, значение подставляется как есть;
        * число — ``#{$имя}px``: значение токена безразмерное, поэтому единица
          измерения едет вместе с интерполяцией;
        * строка — ``$имя``, а когда кавычка не нужна, ``#{$имя}``.

        У токена с собственной единицей (``:2rem:`` из внешней библиотеки)
        чужая единица не дописывается: ``2rem`` + ``px`` = ``2rempx``.
        """
        mode = self.active_modes.get(self.collections.get(key, ""))
        name = self.mode_names.get((key, mode), self.names.get(key))
        if name is None:
            return None
        self.used_modules.add(self.modules[key])

        kind = self.kinds[key]
        if kind == "color":
            return f"${name}"
        if kind == "number":
            if key in self.own_units:
                return f"#{{${name}}}"
            return f"#{{${name}}}{unit}"
        return f"${name}" if quoted else f"#{{${name}}}"
