"""Django: шаблон плюс тег.

В Django вызов шаблона делается через тег, поэтому нужно два файла:

* шаблон ``templates/exp/<компонент>.html`` — только разметка;
* тег ``templatetags/figma_exp.py`` — функции ``{% <компонент> ... %}``.

Файл тегов один на все компоненты: Django подключает его целиком, и держать
десяток модулей незачем. Имя модуля фиксировано (``figma_exp``), потому что
имя ставит человек в ``{% load figma_exp %}``.

Часть параметров в Python нельзя назвать как в шаблоне: ``class`` —
ключевое слово, поэтому в функции это ``class_``, а в контекст шаблона
возвращается как ``class``.
"""

from __future__ import annotations

from ..markup import signature
from .base import Backend, File, Prepared, html_header, join
from ... import config
#: Имя модуля тегов: его пишут в ``{% load ... %}``.
TAG_MODULE = "figma_exp"

#: Имена, которые в Python заняты: параметр переименовываем, ключ возвращаем.
RESERVED = {"class": "class_"}


def python_parameter(name: str) -> str:
    """Имя параметра функции: ``class`` → ``class_``."""
    return RESERVED.get(name, name)


class DjangoBackend(Backend):
    """Печатает шаблон на компонент и общий модуль тегов."""

    name = "django"
    icon_default = '""'
    accumulates = True

    def ready(self) -> list[str]:
        missing = super().ready()
        if self.templatetags is None:
            missing.append(
                "не задан каталог тегов ([components.django] templatetags)"
            )
        return missing

    def instance_call(self, name: str, values: dict[str, str]) -> str:
        args = " ".join(f"{python_parameter(key)}={value}" for key, value in values.items())
        call = f"{name} {args}" if args else name
        return f"{{% {call} %}}"

    def imports(self, prepared: Prepared) -> list[str]:
        return [f"{{% load {TAG_MODULE} %}}"] if prepared.imports else []

    def write_component(self, prepared: Prepared) -> None:
        block = prepared.component.block
        lines = html_header(f"Компонент Figma — {prepared.component.name}.")
        lines.extend(self.imports(prepared))
        lines.extend(prepared.body)
        lines.append("")
        target = self.directory / f"{block}.html"
        self.files.append(File(target, join(lines)))
        self.tags.append(prepared)
        # Пакету тегов нужен __init__.py, иначе Django его не увидит. Если файл
        # уже есть — не трогаем.
        self.files.append(File(self.templatetags / "__init__.py", "",
                               only_if_missing=True))

    def emit(self) -> list[File]:
        files = super().emit()
        if self.tags:
            files.append(File(self.templatetags / f"{TAG_MODULE}.py",
                              self.tag_module()))
        return files

    def tag_module(self) -> str:
        """Содержимое ``templatetags/figma_exp.py``."""
        lines = [
            '"""Теги компонентов Figma: вызов шаблонов из шаблонов Django.',
            "",
            f"Файл сгенерирован автоматически: {config.GENERATOR}.",
            "Руками не правим — изменения перезапишутся.",
            '"""',
            "",
            "from django import template",
            "",
            "register = template.Library()",
            "",
        ]
        for prepared in self.tags:
            lines.extend(self.tag(prepared))
        lines.append("")
        return join(lines)

    def tag(self, prepared: Prepared) -> list[str]:
        """Один тег: ``@register.inclusion_tag("...")`` и функция."""
        name = prepared.macro
        pairs = signature(prepared.names, prepared.values, self.icon_default)
        parameters = ", ".join(
            f"{python_parameter(item)}={value}" for item, value in pairs
        )
        context = ", ".join(
            f"\"{item}\": {python_parameter(item)}" for item, _ in pairs
        )
        return [
            f"@register.inclusion_tag(\"{self.template_name(prepared)}\")",
            f"def {name}({parameters}):",
            f"    \"\"\"Вывести компонент «{prepared.component.name}».\"\"\"",
            f"    return {{{context}}}",
            "",
        ]

    def template_name(self, prepared: Prepared) -> str:
        """Имя шаблона так, как его ищет Django: относительно ``templates``."""
        parts = self.directory.parts
        index = max(
            (number for number, part in enumerate(parts) if part == "templates"),
            default=-1,
        )
        tail = parts[index + 1:] if index >= 0 else (parts[-1],)
        return "/".join([*tail, f"{prepared.component.block}.html"])
