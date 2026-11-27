"""Binds a parsed Document AST against a Template's declarative schema (FR-03)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..ast import ASTNode, DefItem, Document, ShortcodeNode, Table
from ..builtins import resolve_shortcode
from ..diagnostics import Diagnostic
from ..loader import FieldDef, Template


@dataclass
class BoundDocument:
    document: Document
    template: Template
    resolved_fields: dict[str, Any] = field(default_factory=dict)


def _matches_type(value: Any, expected: str) -> bool:
    if expected in ("string", "asset"):
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return False


def _validate_value(
    value: Any,
    fdef: FieldDef,
    code_prefix: str,
    context: str,
    line: int,
    diags: list[Diagnostic],
) -> None:
    if not _matches_type(value, fdef.type):
        diags.append(
            Diagnostic(
                severity="error",
                code=f"{code_prefix}_TYPE",
                message=f"{context} '{fdef.name}' expects type '{fdef.type}', got '{type(value).__name__}'.",
                line=line,
            )
        )
        return
    if fdef.enum is not None and value not in fdef.enum:
        diags.append(
            Diagnostic(
                severity="error",
                code=f"{code_prefix}_ENUM",
                message=f"{context} '{fdef.name}' must be one of {fdef.enum!r}, got {value!r}.",
                line=line,
            )
        )
    if fdef.pattern is not None and isinstance(value, str) and not re.search(fdef.pattern, value):
        diags.append(
            Diagnostic(
                severity="error",
                code=f"{code_prefix}_PATTERN",
                message=f"{context} '{fdef.name}' does not match pattern {fdef.pattern!r}.",
                line=line,
            )
        )


class TemplateBinder:
    """Validates frontmatter fields & Tier-3 shortcodes and produces a BoundDocument."""

    def __init__(self, template: Template) -> None:
        self.template = template

    def bind(self, doc: Document) -> tuple[BoundDocument, list[Diagnostic]]:
        diags: list[Diagnostic] = []
        resolved: dict[str, Any] = {}

        # 1. Validate & resolve frontmatter fields
        for name, fdef in self.template.schema.fields.items():
            if name in doc.frontmatter and doc.frontmatter[name] is not None:
                val = doc.frontmatter[name]
                _validate_value(val, fdef, "BIND_FIELD", "Frontmatter field", 1, diags)
                resolved[name] = val
            elif fdef.default is not None:
                resolved[name] = fdef.default
            elif fdef.required:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="BIND_MISSING_FIELD",
                        message=f"Required frontmatter field '{name}' is missing for template '{self.template.id}'.",
                        line=1,
                    )
                )

        # Warn on unknown frontmatter keys (except reserved 'template' and 'vars' keys)
        for key in doc.frontmatter:
            if key not in {"template", "vars"} and key not in self.template.schema.fields:
                diags.append(
                    Diagnostic(
                        severity="warning",
                        code="BIND_UNKNOWN_FIELD",
                        message=f"Frontmatter field '{key}' is not declared by template '{self.template.id}'.",
                        line=1,
                    )
                )

        # 2. Walk AST and validate every Tier-3 / Tier-2 shortcode node
        self._doc_vars = doc.frontmatter.get("vars") if isinstance(doc.frontmatter.get("vars"), dict) else {}
        self._walk_validate(doc, diags)

        return BoundDocument(document=doc, template=self.template, resolved_fields=resolved), diags

    def _walk_validate(self, node: ASTNode, diags: list[Diagnostic]) -> None:
        if isinstance(node, ShortcodeNode):
            self._validate_shortcode(node, diags)

        for child in node.children:
            self._walk_validate(child, diags)

        if isinstance(node, DefItem):
            for inline in node.term:
                self._walk_validate(inline, diags)
            for def_inlines in node.definitions:
                for inline in def_inlines:
                    self._walk_validate(inline, diags)

        if isinstance(node, Table):
            for cell in node.headers:
                for inline in cell:
                    self._walk_validate(inline, diags)
            for row in node.rows:
                for cell in row:
                    for inline in cell:
                        self._walk_validate(inline, diags)

    def _validate_shortcode(self, node: ShortcodeNode, diags: list[Diagnostic]) -> None:
        sc_def = resolve_shortcode(self.template, node.name)
        if sc_def is None:
            # Allow {{var_name}} interpolation when declared under frontmatter `vars:`
            if node.inline and not node.args and node.name in self._doc_vars:
                return
            diags.append(
                Diagnostic(
                    severity="error",
                    code="BIND_UNKNOWN_SHORTCODE",
                    message=f"Shortcode '{node.name}' is not declared by template '{self.template.id}'.",
                    line=node.span.line,
                    column=node.span.column,
                )
            )
            return

        expected_kind = "inline" if node.inline else "block"
        if sc_def.kind != expected_kind:
            diags.append(
                Diagnostic(
                    severity="error",
                    code="BIND_SHORTCODE_KIND",
                    message=(
                        f"Shortcode '{node.name}' is declared as '{sc_def.kind}', "
                        f"but used as '{expected_kind}'."
                    ),
                    line=node.span.line,
                    column=node.span.column,
                )
            )

        for pname, pdef in sc_def.params.items():
            if pname in node.args:
                _validate_value(
                    node.args[pname],
                    pdef,
                    "BIND_SHORTCODE_PARAM",
                    f"Shortcode '{node.name}' parameter",
                    node.span.line,
                    diags,
                )
            elif pdef.required and pdef.default is None:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="BIND_SHORTCODE_MISSING_PARAM",
                        message=f"Shortcode '{node.name}' is missing required parameter '{pname}'.",
                        line=node.span.line,
                        column=node.span.column,
                    )
                )

        for arg_name in node.args:
            if arg_name not in sc_def.params:
                diags.append(
                    Diagnostic(
                        severity="warning",
                        code="BIND_SHORTCODE_UNKNOWN_PARAM",
                        message=f"Shortcode '{node.name}' received undeclared parameter '{arg_name}'.",
                        line=node.span.line,
                        column=node.span.column,
                    )
                )
