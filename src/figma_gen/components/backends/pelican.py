"""Pelican: шаблоны на Jinja2.

Pelican собирает страницы через Jinja2, и макрос можно объявить прямо в файле
компонента. Затем страница импортирует макрос:

.. code-block:: jinja

   {% from "exp/button.html" import button %}
   {{ button("Купить") }}

Аргументы — текст, иконка и лишние классы. Классы идут последними, чтобы
обычный вызов был коротким. Подсказку про импорт печатаем комментарием Jinja2:
в готовый HTML он не попадёт.
"""

from __future__ import annotations

from ..markup import signature
from .base import Backend, File, Prepared, html_header, join


class PelicanBackend(Backend):
    """Печатает по файлу на компонент: один макрос Jinja2."""

    name = "pelican"
    icon_default = '""'

    def instance_call(self, name: str, values: dict[str, str]) -> str:
        args = ", ".join(f"{key}={value}" for key, value in values.items())
        return f"{{{{ {name}({args}) }}}}"

    def imports(self, prepared: Prepared) -> list[str]:
        return [
            f'{{% from "{self.folder()}/{child}.html" import {name} %}}'
            for child, name in prepared.imports
        ]

    def write_component(self, prepared: Prepared) -> None:
        block = prepared.component.block
        lines = html_header(f"Компонент Figma — {prepared.component.name}.")
        lines.append(
            f"{{# Подключение на странице: "
            f"{{% from \"{self.folder()}/{block}.html\" import {prepared.macro} %}} #}}"
        )
        # Импорты нужны телу: инстансы внутри компонента стали вызовами
        # макросов других компонентов, а без импорта Jinja2 их не знает.
        lines.extend(self.imports(prepared))
        if prepared.imports:
            lines.append("")
        lines.append(f"{{% macro {prepared.macro}({self.parameters(prepared)}) %}}")
        lines.extend(prepared.body)
        lines.append("{% endmacro %}")
        lines.append("")
        target = self.directory / f"{block}.html"
        self.files.append(File(target, join(lines)))

    def parameters(self, prepared: Prepared) -> str:
        """Подпись макроса: ``label="Кнопка", icon="", class=""``.

        Значение по умолчанию есть у всех аргументов: у текста — из Figma,
        у иконки и классов — пустая строка. Слот иконки печатается всегда:
        в Figma на её месте фигура, и место под иконку существует, даже если
        вызывающий не передал саму иконку.

        """
        pairs = signature(prepared.names, prepared.values, self.icon_default)
        return ", ".join(f"{name}={value}" for name, value in pairs)
