"""Tier-2 built-in shortcodes available across every Litho template (overridable by Tier-3 schema.json)."""

from __future__ import annotations

from dataclasses import replace

from .loader import FieldDef, ShortcodeDef, Template

_ALERT_SHORTCODES = {
    name: ShortcodeDef(
        name=name,
        kind="block",
        description=f"GitHub-style {name.upper()} alert box.",
        params={"title": FieldDef(name="title", type="string", required=False, default=name.upper())},
        latex_template=f"__BUILTIN_ALERT_{name.upper()}__",
    )
    for name in ("note", "tip", "important", "warning", "caution")
}

_FIGURE_DEF = ShortcodeDef(
    name="figure",
    kind="block",
    description="Insert a captioned, labeled image with optional width (e.g. '75%', '0.6', '10cm').",
    params={
        "src": FieldDef(name="src", type="asset", required=True),
        "caption": FieldDef(name="caption", type="string", required=True),
        "width": FieldDef(name="width", type="string", required=False, default=""),
        "label": FieldDef(name="label", type="string", required=False, default=""),
    },
    latex_template="__BUILTIN_FIGURE__",
)

BUILTIN_SHORTCODES: dict[str, ShortcodeDef] = {
    **_ALERT_SHORTCODES,
    "table": ShortcodeDef(
        name="table",
        kind="block",
        description="Wrap a Markdown pipe table with caption, label, and optional column widths.",
        params={
            "caption": FieldDef(name="caption", type="string", required=False, default=""),
            "label": FieldDef(name="label", type="string", required=False, default=""),
            "cols": FieldDef(name="cols", type="string", required=False, default=""),
        },
        latex_template="{{body}}",
    ),
    "figure": _FIGURE_DEF,
    "diagram": replace(_FIGURE_DEF, name="diagram", description="Alias for :::figure."),
    "callout": ShortcodeDef(
        name="callout",
        kind="block",
        description="Styled callout box for notes, warnings, or important remarks.",
        params={
            "title": FieldDef(name="title", type="string", required=False, default="Note"),
            "tone": FieldDef(
                name="tone",
                type="string",
                required=False,
                default="info",
                enum=["info", "tip", "important", "warning", "caution"],
            ),
        },
        latex_template="__BUILTIN_CALLOUT__",
    ),
    "center": ShortcodeDef(
        name="center",
        kind="block",
        description="Center-aligned content container.",
        params={},
        latex_template="\\begin{center}\n{{body}}\n\\end{center}",
    ),
    "right": ShortcodeDef(
        name="right",
        kind="block",
        description="Right-aligned content container.",
        params={},
        latex_template="\\begin{flushright}\n{{body}}\n\\end{flushright}",
    ),
    "box": ShortcodeDef(
        name="box",
        kind="block",
        description="Clean bordered container box.",
        params={},
        latex_template="__BUILTIN_BOX__",
    ),
    "columns": ShortcodeDef(
        name="columns",
        kind="block",
        description="Side-by-side multi-column layout container (place :::col blocks inside).",
        params={},
        latex_template="__BUILTIN_COLUMNS__",
    ),
    "col": ShortcodeDef(
        name="col",
        kind="block",
        description="Single column inside :::columns (optional width fraction like '0.48' or '45%').",
        params={
            "width": FieldDef(name="width", type="string", required=False, default=""),
        },
        latex_template="__BUILTIN_COL__",
    ),
    "appendix": ShortcodeDef(
        name="appendix",
        kind="block",
        description="Switch subsequent top-level headings to lettered Appendices (A, B, ...).",
        params={},
        latex_template="__BUILTIN_APPENDIX__",
    ),
    "references": ShortcodeDef(
        name="references",
        kind="block",
        description="Plain-Markdown References section without requiring BibTeX.",
        params={
            "title": FieldDef(name="title", type="string", required=False, default="References"),
        },
        latex_template="__BUILTIN_REFERENCES__",
    ),
    "pagebreak": ShortcodeDef(
        name="pagebreak",
        kind="block",
        description="Explicit page break.",
        params={},
        latex_template="\\clearpage",
    ),
    "ref": ShortcodeDef(
        name="ref",
        kind="inline",
        description="Cross-reference to any labeled Figure, Table, Chapter, Section, Theorem, Listing, or Equation.",
        params={
            "id": FieldDef(name="id", type="string", required=True),
            "kind": FieldDef(name="kind", type="string", required=False, default=""),
        },
        latex_template="{{#if kind}}{{kind}}~{{/if}}\\ref{{{@id}}}",
    ),
    "kbd": ShortcodeDef(
        name="kbd",
        kind="inline",
        description="Styled keyboard shortcut (e.g. [[Ctrl+Shift+P]] or {{kbd keys=\"Ctrl+Shift+P\"}}).",
        params={
            "keys": FieldDef(name="keys", type="string", required=True),
        },
        latex_template="__BUILTIN_KBD__",
    ),
}


def resolve_shortcode(template: Template, name: str) -> ShortcodeDef | None:
    """Resolve shortcode definition with Tier-3 (template) taking precedence over Tier-2 (built-in)."""
    return template.schema.shortcodes.get(name) or BUILTIN_SHORTCODES.get(name)
