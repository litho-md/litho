"""Manifest schema validation and static LaTeX security baseline scanner (NFR-08 / SE-03 / SE-04)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

from ..diagnostics import Diagnostic
from ..loader import Template

# Vetted CTAN packages permitted in declarative templates (SE-03 / NFR-08).
VETTED_PACKAGES: frozenset[str] = frozenset(
    {
        "adjustbox",
        "amscd",
        "amsfonts",
        "amsmath",
        "amssymb",
        "amsthm",
        "array",
        "biblatex",
        "booktabs",
        "caption",
        "cite",
        "colortbl",
        "endnotes",
        "enumitem",
        "etoolbox",
        "fancyhdr",
        "float",
        "fontenc",
        "fontspec",
        "footmisc",
        "geometry",
        "graphicx",
        "hyperref",
        "hyphenat",
        "inputenc",
        "listings",
        "lmodern",
        "longtable",
        "microtype",
        "multirow",
        "natbib",
        "parskip",
        "pgfgantt",
        "ragged2e",
        "rotating",
        "setspace",
        "soul",
        "subcaption",
        "subfigure",
        "tabularx",
        "tcolorbox",
        "tikz",
        "titlesec",
        "titletoc",
        "titling",
        "tocloft",
        "ulem",
        "url",
        "verbatim",
        "vmargin",
        "xcolor",
        "xltabular",
        "xspace",
    }
)

# Forbidden LaTeX primitives that enable shell escape, arbitrary file I/O, or Lua execution.
_FORBIDDEN_TEX_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("SEC_WRITE18", re.compile(r"\\(?:immediate\s*)?\\?write\s*18\b"), "Shell escape via \\write18 is forbidden."),
    ("SEC_SHELL_ESCAPE", re.compile(r"\\ShellEscape\b"), "\\ShellEscape is forbidden."),
    ("SEC_PIPE_INPUT", re.compile(r"\\(?:input|include)\s*\{\s*\|"), "Piped command execution in \\input is forbidden."),
    ("SEC_FILE_IO", re.compile(r"\\(?:openin|openout|newwrite|newread)\b"), "Arbitrary TeX file I/O primitives are forbidden."),
    ("SEC_LUA", re.compile(r"\\(?:directlua|latelua)\b"), "Arbitrary Lua execution in templates is forbidden."),
    ("SEC_CATCODE", re.compile(r"\\catcode\b"), "Dynamic \\catcode mutation is forbidden in declarative templates."),
]

_USEPACKAGE_RE = re.compile(r"\\usepackage(?:\[[^\]]*\])?\{([^}]+)\}")


def _default_schema_dir() -> Path:
    # litho/packages/core/validator/validator.py -> litho/spec/schemas
    return Path(__file__).resolve().parents[3] / "spec" / "schemas"


def scan_tex_security(source: str, source_name: str = "template.tex") -> list[Diagnostic]:
    """Statically scan LaTeX source for forbidden primitives and unvetted packages."""
    diags: list[Diagnostic] = []
    for line_no, line in enumerate(source.splitlines(), start=1):
        # Ignore pure LaTeX comments (unescaped %)
        code_part = re.split(r"(?<!\\)%", line, maxsplit=1)[0]
        for code, pattern, msg in _FORBIDDEN_TEX_PATTERNS:
            m = pattern.search(code_part)
            if m:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code=code,
                        message=msg,
                        line=line_no,
                        column=m.start() + 1,
                        source=source_name,
                    )
                )
        for m in _USEPACKAGE_RE.finditer(code_part):
            for pkg in (p.strip() for p in m.group(1).split(",") if p.strip()):
                if pkg not in VETTED_PACKAGES:
                    diags.append(
                        Diagnostic(
                            severity="error",
                            code="SEC_UNVETTED_PACKAGE",
                            message=f"LaTeX package '{pkg}' is not in the vetted package allowlist.",
                            line=line_no,
                            column=m.start() + 1,
                            source=source_name,
                        )
                    )
    return diags


class TemplateValidator:
    """Validates a Template package against canonical JSON schemas and security baselines."""

    def __init__(self, schema_dir: Path | None = None) -> None:
        sdir = schema_dir or _default_schema_dir()
        manifest_schema = json.loads((sdir / "manifest.schema.json").read_text(encoding="utf-8"))
        schema_schema = json.loads((sdir / "schema.schema.json").read_text(encoding="utf-8"))
        self._manifest_validator = Draft202012Validator(manifest_schema)
        self._schema_validator = Draft202012Validator(schema_schema)

    def validate(self, template: Template) -> list[Diagnostic]:
        diags: list[Diagnostic] = []

        # 1. Validate manifest.json against canonical schema
        for err in self._manifest_validator.iter_errors(template.manifest.raw):
            path = ".".join(str(p) for p in err.path) or "<root>"
            diags.append(
                Diagnostic(
                    severity="error",
                    code="VAL_MANIFEST_SCHEMA",
                    message=f"manifest.json ({path}): {err.message}",
                    source="manifest.json",
                )
            )

        # 2. Validate schema.json against canonical schema
        for err in self._schema_validator.iter_errors(template.schema.raw):
            path = ".".join(str(p) for p in err.path) or "<root>"
            diags.append(
                Diagnostic(
                    severity="error",
                    code="VAL_TEMPLATE_SCHEMA",
                    message=f"schema.json ({path}): {err.message}",
                    source=template.manifest.schema_path,
                )
            )

        # 3. Verify explicitly declared schema.json packages are in the vetted allowlist
        #    (packages extracted from .tex files are checked with file:line precision in step 6)
        for pkg in template.schema.raw.get("packages", []):
            if pkg not in VETTED_PACKAGES:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="SEC_UNVETTED_PACKAGE",
                        message=f"Declared package '{pkg}' is not in the vetted allowlist.",
                        source=template.manifest.schema_path,
                    )
                )

        # 4. Verify declared assets exist inside package root
        root_resolved = template.root.resolve()
        for asset in template.manifest.assets:
            asset_path = (root_resolved / asset).resolve()
            try:
                asset_path.relative_to(root_resolved)
            except ValueError:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="VAL_ASSET_TRAVERSAL",
                        message=f"Asset path escapes package root: {asset}",
                        source="manifest.json",
                    )
                )
                continue
            if not asset_path.is_file():
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="VAL_ASSET_MISSING",
                        message=f"Declared asset not found in package: {asset}",
                        source="manifest.json",
                    )
                )

        # 5. Verify entrypoint contains required {{body}} insertion hook
        if "{{body}}" not in template.entrypoint_source:
            diags.append(
                Diagnostic(
                    severity="error",
                    code="VAL_MISSING_BODY_HOOK",
                    message="Template entrypoint must contain a '{{body}}' placeholder.",
                    source=template.manifest.entrypoint,
                )
            )

        # 6. Static security scan across all .tex/.sty/.cls files and shortcode templates
        for ext in ("*.tex", "*.sty", "*.cls"):
            for tex_file in sorted(template.root.rglob(ext)):
                rel = str(tex_file.relative_to(template.root))
                diags.extend(scan_tex_security(tex_file.read_text(encoding="utf-8"), source_name=rel))

        for sc_name, sc_def in template.schema.shortcodes.items():
            diags.extend(
                scan_tex_security(
                    sc_def.latex_template,
                    source_name=f"{template.manifest.schema_path}#shortcodes.{sc_name}",
                )
            )

        for fname, fdef in template.schema.fields.items():
            if fdef.item_template:
                diags.extend(
                    scan_tex_security(
                        fdef.item_template,
                        source_name=f"{template.manifest.schema_path}#fields.{fname}.item_template",
                    )
                )
            if fdef.separator:
                diags.extend(
                    scan_tex_security(
                        fdef.separator,
                        source_name=f"{template.manifest.schema_path}#fields.{fname}.separator",
                    )
                )

        return diags
