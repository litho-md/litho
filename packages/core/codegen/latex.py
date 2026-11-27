"""LaTeX code generator turning a BoundDocument into compilable .tex source (FR-04)."""

from __future__ import annotations

import re
from typing import Any

from ..ast import (
    ASTNode,
    Blockquote,
    Citation,
    CodeBlock,
    DefItem,
    DefList,
    Document,
    Emphasis,
    FootnoteRef,
    Heading,
    Highlight,
    Image,
    InlineCode,
    InlineFootnote,
    InlineMath,
    LineBreak,
    Link,
    ListBlock,
    ListItem,
    MathBlock,
    MermaidBlock,
    Paragraph,
    ShortcodeNode,
    SmallCaps,
    Strikethrough,
    Strong,
    Subscript,
    Superscript,
    Table,
    Text,
    ThematicBreak,
    Underline,
)
from ..binder import BoundDocument
from ..builtins import resolve_shortcode
from ..loader import FieldDef

_TEX_ESCAPE_MAP = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "%": r"\%",
    "#": r"\#",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
}
_TEX_ESCAPE_RE = re.compile("|".join(re.escape(k) for k in _TEX_ESCAPE_MAP))
_SAFE_TOKEN_PLACEHOLDER_RE = re.compile(r"\{\{@([A-Za-z][A-Za-z0-9_-]*)\}\}")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_-]*)\s*\}\}")
# Supports `{{#if key}}`, `{{#if key == "val"}}`, and `{{#if key != "val"}}` (innermost-first safe for nesting)
_IF_BODY = r"(?:(?!\{\{(?:#if\b|/if\}\}|else\}\})).)*"
_IF_BLOCK_RE = re.compile(
    rf'\{{\{{#if\s+([A-Za-z][A-Za-z0-9_-]*)(?:\s*(==|!=)\s*"([^"]*)")?\s*\}}\}}'
    rf"({_IF_BODY})(?:\{{\{{else\}}\}}({_IF_BODY}))?\{{\{{/if\}}\}}",
    re.DOTALL,
)
_BOOK_CLASS_RE = re.compile(
    r"\\documentclass(?:\[[^\]]*\])?\{[^}]*(?:book|report|thesis|memoir|scrreprt|scrbook)[^}]*\}"
)
_SAFE_URL_RE = re.compile(r"^(?:(?:https?://|mailto:)[^\s]+|(?!/)(?!.*\.\.)[A-Za-z0-9_./-]+)$")
_SAFE_TOKEN_RE = re.compile(r"^(?!/)(?!.*\.\.)[A-Za-z0-9_.:/+-]+$")
_LEN_UNIT_RE = re.compile(r"^\d+(?:\.\d+)?(?:cm|mm|in|pt|em|ex)$")

# Languages guaranteed built into standard TeX Live `listings` (avoids unknown-language compile errors).
_LST_LANG_MAP = {
    "python": "Python",
    "py": "Python",
    "bash": "bash",
    "sh": "sh",
    "shell": "bash",
    "c": "C",
    "cpp": "C++",
    "c++": "C++",
    "java": "Java",
    "sql": "SQL",
    "html": "HTML",
    "xml": "XML",
    "tex": "TeX",
    "latex": "TeX",
    "r": "R",
    "matlab": "Matlab",
    "ruby": "Ruby",
    "php": "PHP",
}

_ALERT_STYLES = {
    "NOTE": ("blue!6", "blue!65!black"),
    "TIP": ("green!7", "green!50!black"),
    "IMPORTANT": ("violet!7", "violet!70!black"),
    "WARNING": ("orange!10", "orange!75!black"),
    "CAUTION": ("red!7", "red!70!black"),
}


def escape_latex(text: str) -> str:
    """Escape plain author text for safe inclusion in LaTeX."""
    return _TEX_ESCAPE_RE.sub(lambda m: _TEX_ESCAPE_MAP[m.group(0)], text)


def _strip_tex_comments(source: str) -> str:
    return "\n".join(re.split(r"(?<!\\)%", line, maxsplit=1)[0] for line in source.splitlines())


def _is_truthy(val: Any) -> bool:
    if val is None or val is False:
        return False
    if isinstance(val, (str, list, dict)):
        return len(val) > 0
    return bool(val)


def _sanitize_url(url: str) -> str:
    if not _SAFE_URL_RE.match(url):
        return ""
    return url.replace("%", r"\%").replace("#", r"\#")


def _sanitize_safe_token(val: Any) -> str:
    """Allow unescaped LaTeX identifiers/paths only when strictly free of TeX metacharacters."""
    s = str(val).strip() if val is not None else ""
    return s if _SAFE_TOKEN_RE.match(s) else ""


def _parse_width_expr(raw: str, default: str = r"0.8\textwidth") -> str:
    """Convert '60%', '0.6', or '10cm' into a safe LaTeX width dimension."""
    s = (raw or "").strip()
    if not s:
        return default
    if s.endswith("%") and re.fullmatch(r"\d+(?:\.\d+)?%", s):
        pct = max(5.0, min(100.0, float(s[:-1])))
        return f"{pct / 100.0:.2f}\\textwidth"
    if re.fullmatch(r"0?\.\d+|1(?:\.0+)?", s):
        frac = max(0.05, min(1.0, float(s)))
        return f"{frac:.2f}\\textwidth"
    if _LEN_UNIT_RE.fullmatch(s):
        return s
    return default


def _plain_text(nodes: list[ASTNode]) -> str:
    parts: list[str] = []
    for n in nodes:
        if isinstance(n, (Text, InlineCode, InlineMath)):
            parts.append(n.value)
        elif n.children:
            parts.append(_plain_text(n.children))
    return "".join(parts)


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s-]", "", text.lower())
    return re.sub(r"[\s-]+", "-", cleaned).strip("-")


def _render_conditionals(template_str: str, values: dict[str, Any]) -> str:
    """Evaluate {{#if key [==|!= "val"]}}...{{else}}...{{/if}} blocks (innermost-first)."""
    prev = None
    out = template_str
    while out != prev:
        prev = out

        def _repl(match: re.Match[str]) -> str:
            key, op, rhs = match.group(1), match.group(2), match.group(3)
            truthy_branch = match.group(4)
            falsy_branch = match.group(5) or ""
            val = values.get(key)
            if op == "==":
                cond = str(val) == rhs
            elif op == "!=":
                cond = str(val) != rhs
            else:
                cond = _is_truthy(val)
            return truthy_branch if cond else falsy_branch

        out = _IF_BLOCK_RE.sub(_repl, out)
    return out


def _format_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(escape_latex(str(v)) for v in value)
    return escape_latex(str(value))


def _format_field(value: Any, fdef: FieldDef | None = None) -> str:
    """Format a frontmatter or shortcode field, supporting declarative array item_template/separator."""
    if value is None:
        return ""
    if isinstance(value, list) and fdef and (fdef.item_template or fdef.separator):
        sep = fdef.separator if fdef.separator is not None else ", "
        rendered_items: list[str] = []
        for item in value:
            if isinstance(item, dict) and fdef.item_template:
                expanded = _render_conditionals(fdef.item_template, item)
                rendered_items.append(
                    _PLACEHOLDER_RE.sub(
                        lambda m: escape_latex(str(item[m.group(1)])) if m.group(1) in item else "",
                        expanded,
                    )
                )
            elif fdef.item_template and "{{item}}" in fdef.item_template:
                rendered_items.append(
                    fdef.item_template.replace("{{item}}", escape_latex(str(item)))
                )
            else:
                rendered_items.append(escape_latex(str(item)))
        return sep.join(rendered_items)
    return _format_scalar(value)


def _render_template(
    template_str: str,
    raw_values: dict[str, Any],
    preformatted: dict[str, str],
) -> str:
    """Render conditionals, safe unescaped tokens ({{@id}}), and escaped double-brace fields ({{title}})."""
    step1 = _render_conditionals(template_str, raw_values)
    step2 = _SAFE_TOKEN_PLACEHOLDER_RE.sub(
        lambda m: _sanitize_safe_token(raw_values.get(m.group(1), "")),
        step1,
    )
    return _PLACEHOLDER_RE.sub(
        lambda m: preformatted.get(m.group(1), _format_scalar(raw_values.get(m.group(1)))),
        step2,
    )


def _build_xltabular_colspec(
    num_cols: int,
    alignments: list[str],
    cols_opt: str,
    max_lens: list[int],
) -> str:
    if cols_opt:
        tokens = [t.strip() for t in re.split(r"[\s,]+", cols_opt.strip()) if t.strip()]
        if len(tokens) == num_cols:
            specs: list[str] = []
            for tok in tokens:
                if tok == "X":
                    specs.append("X")
                elif tok in ("l", "c", "r"):
                    specs.append(tok)
                elif re.fullmatch(r"0?\.\d+", tok):
                    specs.append(f"p{{{tok}\\textwidth}}")
                else:
                    specs.append("X")
            return "@{}" + " ".join(specs) + "@{}"

    # Content-aware column sizing: compact l/c/r for genuinely narrow columns when wide wrapping columns exist
    has_wide = any(w > 24 for w in max_lens)
    align_prefix = {"l": "", "c": r">{\centering\arraybackslash}", "r": r">{\raggedleft\arraybackslash}"}
    specs = []
    for idx in range(num_cols):
        al = alignments[idx] if idx < len(alignments) else "l"
        col_w = max_lens[idx] if idx < len(max_lens) else 20
        if has_wide and col_w <= 14:
            specs.append(al)
        else:
            specs.append(f"{align_prefix.get(al, '')}X")
    # xltabular requires at least one X column
    if not any("X" in s for s in specs):
        specs = [f"{align_prefix.get(alignments[i] if i < len(alignments) else 'l', '')}X" for i in range(num_cols)]
    return "@{}" + " ".join(specs) + "@{}"


def _detect_defined_cmd(active_tex: str, *names: str) -> str | None:
    """Return the first command name defined via \\newcommand/\\newtcbox/\\def in non-comment LaTeX."""
    for name in names:
        pat = rf"\\(?:(?:re)?newcommand\*?|newtcbox|def)\s*\{{?\\{re.escape(name)}\b"
        if re.search(pat, active_tex):
            return name
    return None


def _detect_defined_env(active_tex: str, *names: str) -> str | None:
    """Return the first environment name defined via \\newenvironment/\\newtcolorbox/\\createalertbox."""
    for name in names:
        pat = rf"\\(?:(?:re)?newenvironment|newtcolorbox|createalertbox)\s*\{{?{re.escape(name)}\}}"
        if re.search(pat, active_tex):
            return name
    return None


class LatexGenerator:
    """Generates LaTeX source from a BoundDocument using the AST visitor pattern."""

    def generate(self, bound: BoundDocument, asset_map: dict[str, str] | None = None) -> str:
        self._bound = bound
        entry = bound.template.entrypoint_source
        active_tex = _strip_tex_comments(entry)
        self._active_tex = active_tex
        self._pkgs = set(bound.template.schema.packages)
        self._use_chapters = bool(_BOOK_CLASS_RE.search(active_tex))
        self._use_xltabular = "xltabular" in self._pkgs

        # Comment-safe hook detection (supports canonical litho* hooks and legacy md* hooks)
        self._inlinecode_cmd = _detect_defined_cmd(active_tex, "lithocode", "inlinecode")
        self._kbdkey_cmd = _detect_defined_cmd(active_tex, "lithokbd", "kbdkey")
        self._blockquote_env = _detect_defined_env(active_tex, "lithoquote", "mdblockquote")
        self._box_env = _detect_defined_env(active_tex, "lithobox", "mdbox")

        self._asset_map: dict[str, str] = dict(asset_map or {})
        self._doc_vars = (
            bound.document.frontmatter.get("vars")
            if isinstance(bound.document.frontmatter.get("vars"), dict)
            else {}
        )
        self._pending_table_opts: dict[str, Any] | None = None
        self._used_labels: set[str] = set()

        body_tex = self._render_blocks(bound.document.children)

        # Resolve asset-typed frontmatter fields through asset_map (e.g. opt-in HTTPS logos)
        resolved_fields: dict[str, Any] = {}
        for key, val in bound.resolved_fields.items():
            fdef = bound.template.schema.fields.get(key)
            if fdef and fdef.type == "asset" and isinstance(val, str) and val in self._asset_map:
                resolved_fields[key] = self._asset_map[val]
            else:
                resolved_fields[key] = val

        raw_values: dict[str, Any] = {
            **resolved_fields,
            "body": body_tex,
            "template_id": bound.template.id,
            "template_version": bound.template.version,
        }
        preformatted: dict[str, str] = {
            "body": body_tex,
            "template_id": escape_latex(bound.template.id),
            "template_version": escape_latex(bound.template.version),
        }
        for key, val in resolved_fields.items():
            fdef = bound.template.schema.fields.get(key)
            preformatted[key] = _format_field(val, fdef)

        return _render_template(entry, raw_values, preformatted)

    def _render_blocks(self, nodes: list[ASTNode]) -> str:
        rendered = [node.accept(self) for node in nodes]
        return "\n\n".join(part for part in rendered if part)

    def _render_inlines(self, nodes: list[ASTNode]) -> str:
        return "".join(node.accept(self) for node in nodes)

    def generic_visit(self, node: ASTNode) -> str:
        return self._render_inlines(node.children)

    def visit_document(self, node: Document) -> str:
        return self._render_blocks(node.children)

    def visit_heading(self, node: Heading) -> str:
        content = self._render_inlines(node.children)
        if self._use_chapters:
            cmds = {
                1: "chapter",
                2: "section",
                3: "subsection",
                4: "subsubsection",
                5: "paragraph",
                6: "subparagraph",
            }
        else:
            cmds = {
                1: "section",
                2: "subsection",
                3: "subsubsection",
                4: "paragraph",
                5: "subparagraph",
                6: "subparagraph",
            }
        cmd = cmds.get(node.level, "subparagraph")
        label = _sanitize_safe_token(node.label)
        if not label:
            slug = _slugify(_plain_text(node.children))
            if slug:
                prefix = "chap" if (self._use_chapters and node.level == 1) else "sec"
                base = f"{prefix}:{slug}"
                label = base
                idx = 2
                while label in self._used_labels:
                    label = f"{base}-{idx}"
                    idx += 1
        if label:
            self._used_labels.add(label)
        suffix = f"\n\\label{{{label}}}" if label else ""
        return f"\\{cmd}{{{content}}}{suffix}"

    def visit_paragraph(self, node: Paragraph) -> str:
        return self._render_inlines(node.children)

    def visit_code_block(self, node: CodeBlock) -> str:
        if "listings" in self._pkgs:
            lang_raw = (node.language or "").strip()
            lst_lang = _LST_LANG_MAP.get(lang_raw.lower())
            opts = [
                "basicstyle=\\small\\ttfamily",
                "breaklines=true",
                "columns=fullflexible",
                "keepspaces=true",
                "showstringspaces=false",
            ]
            if lst_lang:
                opts.append(f"language={lst_lang}")
            if any(ord(ch) > 127 for ch in node.content):
                opts.append(
                    "literate={—}{{\\textemdash}}1 {–}{{\\textendash}}1 "
                    "{“}{{``}}1 {”}{{''}}1 {‘}{{`}}1 {’}{{'}}1 "
                    "{…}{{\\ldots}}1 {→}{{$\\rightarrow$}}1 {←}{{$\\leftarrow$}}1"
                )
            opt_str = ",".join(opts)
            listing = f"\\begin{{lstlisting}}[{opt_str}]\n{node.content}\n\\end{{lstlisting}}"
            if "tcolorbox" in self._pkgs:
                title_part = f", title={{\\scriptsize\\ttfamily {escape_latex(lang_raw)}}}" if lang_raw else ""
                return (
                    f"\\begin{{tcolorbox}}[colback=black!3, colframe=black!15, boxrule=0.5pt, arc=3pt"
                    f"{title_part}]\n{listing}\n\\end{{tcolorbox}}"
                )
            return listing
        return f"\\begin{{verbatim}}\n{node.content}\n\\end{{verbatim}}"

    def visit_mermaid_block(self, node: MermaidBlock) -> str:
        # ponytail: verbatim diagram placeholder until headless Mermaid->SVG/PDF renderer is added.
        return (
            "\\begin{quote}\n"
            "\\textbf{[Mermaid Diagram]}\n"
            f"\\begin{{verbatim}}\n{node.content}\n\\end{{verbatim}}\n"
            "\\end{quote}"
        )

    def visit_math_block(self, node: MathBlock) -> str:
        label = _sanitize_safe_token(node.label)
        if label:
            self._used_labels.add(label)
            return f"\\begin{{equation}}\n\\label{{{label}}}\n{node.content}\n\\end{{equation}}"
        return f"\\[\n{node.content}\n\\]"

    def visit_blockquote(self, node: Blockquote) -> str:
        inner = self._render_blocks(node.children)
        env = self._blockquote_env or "quote"
        return f"\\begin{{{env}}}\n{inner}\n\\end{{{env}}}"

    def visit_list(self, node: ListBlock) -> str:
        env = "enumerate" if node.ordered else "itemize"
        items = "\n".join(item.accept(self) for item in node.children)
        return f"\\begin{{{env}}}\n{items}\n\\end{{{env}}}"

    def _render_checkbox(self, state: str) -> str:
        if "tikz" in self._pkgs:
            if state == "x":
                return (
                    r"\tikz[baseline=0.2ex]{\draw[line width=0.5pt,rounded corners=1pt] (0,0) rectangle (1.8ex,1.8ex);"
                    r" \draw[line width=1.2pt] (0.3ex,0.9ex) -- (0.75ex,0.45ex) -- (1.5ex,1.35ex);}"
                )
            if state == "/":
                return (
                    r"\tikz[baseline=0.2ex]{\draw[line width=0.5pt,rounded corners=1pt] (0,0) rectangle (1.8ex,1.8ex);"
                    r" \fill[black!70] (0.4ex,0.4ex) rectangle (1.4ex,1.4ex);}"
                )
            return r"\tikz[baseline=0.2ex]{\draw[line width=0.5pt,rounded corners=1pt] (0,0) rectangle (1.8ex,1.8ex);}"
        if "amssymb" in self._pkgs:
            return {"x": r"$\boxtimes$", "/": r"$\boxminus$", " ": r"$\square$"}.get(state, r"$\square$")
        return f"[{state}]"

    def visit_list_item(self, node: ListItem) -> str:
        block_types = (ListBlock, Paragraph, CodeBlock, MermaidBlock, MathBlock, Blockquote, Table, ShortcodeNode)
        inlines = [c for c in node.children if not isinstance(c, block_types) or (isinstance(c, ShortcodeNode) and c.inline)]
        blocks = [c for c in node.children if c not in inlines]
        prefix = f"[{{{self._render_checkbox(node.checked)}}}] " if node.checked is not None else " "
        line = f"  \\item{prefix}{self._render_inlines(inlines)}"
        if blocks:
            sub = "\n\n".join(b.accept(self) for b in blocks)
            return f"{line}\n\n{sub}"
        return line

    def visit_def_list(self, node: DefList) -> str:
        parts = [item.accept(self) for item in node.children]
        return "\\begin{description}\n" + "\n".join(parts) + "\n\\end{description}"

    def visit_def_item(self, node: DefItem) -> str:
        term_tex = self._render_inlines(node.term)
        defs_tex = " \\\\\n  ".join(self._render_inlines(d) for d in node.definitions)
        return f"  \\item[{{{term_tex}}}] {defs_tex}"

    def visit_table(self, node: Table) -> str:
        opts = self._pending_table_opts or {}
        self._pending_table_opts = None
        caption = str(opts.get("caption", "") or node.caption).strip()
        label = _sanitize_safe_token(opts.get("label", ""))
        cols_opt = str(opts.get("cols", "")).strip()

        num_cols = len(node.headers)
        max_lens = [len(_plain_text(c)) for c in node.headers]
        for row in node.rows:
            for i, cell in enumerate(row):
                if i < num_cols:
                    max_lens[i] = max(max_lens[i], len(_plain_text(cell)))

        header_line = " & ".join(f"\\textbf{{{self._render_inlines(c)}}}" for c in node.headers) + r" \\"
        body_lines = [
            " & ".join(self._render_inlines(c) for c in row) + r" \\"
            for row in node.rows
        ]
        rows_tex = "\n".join(body_lines)

        if self._use_xltabular:
            col_spec = _build_xltabular_colspec(num_cols, node.alignments, cols_opt, max_lens)
            cap_line = ""
            if caption:
                lbl_part = f"\\label{{{label}}}" if label else ""
                cap_line = f"\\caption{{{escape_latex(caption)}}}{lbl_part}\\\\\n"
            return (
                f"\\begin{{xltabular}}{{\\textwidth}}{{{col_spec}}}\n"
                f"{cap_line}"
                "\\toprule\n"
                f"{header_line}\n"
                "\\midrule\n"
                "\\endfirsthead\n"
                "\\toprule\n"
                f"{header_line}\n"
                "\\midrule\n"
                "\\endhead\n"
                "\\bottomrule\n"
                "\\endfoot\n"
                "\\bottomrule\n"
                "\\endlastfoot\n"
                f"{rows_tex}\n"
                "\\end{xltabular}"
            )

        col_spec = "".join(node.alignments) if node.alignments else "l" * num_cols
        tabular = (
            f"\\begin{{tabular}}{{{col_spec}}}\n"
            "\\toprule\n"
            f"{header_line}\n"
            "\\midrule\n"
            f"{rows_tex}\n"
            "\\bottomrule\n"
            "\\end{tabular}"
        )
        if caption:
            lbl_part = f"\\label{{{label}}}\n" if label else ""
            pos = "[H]" if "float" in self._pkgs else "[htbp]"
            return (
                f"\\begin{{table}}{pos}\n"
                "\\centering\n"
                f"\\caption{{{escape_latex(caption)}}}\n"
                f"{lbl_part}"
                f"{tabular}\n"
                "\\end{table}"
            )
        return f"\\begin{{center}}\n{tabular}\n\\end{{center}}"

    def visit_thematic_break(self, _node: ThematicBreak) -> str:
        return r"\par\noindent\rule{\textwidth}{0.4pt}\par"

    def visit_shortcode_block(self, node: ShortcodeNode) -> str:
        return self._render_shortcode(node)

    def visit_shortcode_inline(self, node: ShortcodeNode) -> str:
        return self._render_shortcode(node)

    def _render_shortcode(self, node: ShortcodeNode) -> str:
        sc_def = resolve_shortcode(self._bound.template, node.name)
        if sc_def is None:
            return escape_latex(str(self._doc_vars.get(node.name, "")))

        resolved_params: dict[str, Any] = {}
        for pname, pdef in sc_def.params.items():
            if pname in node.args:
                val = node.args[pname]
            elif pdef.default is not None:
                val = pdef.default
            else:
                continue
            if pdef.type == "asset" and isinstance(val, str) and val in self._asset_map:
                val = self._asset_map[val]
            resolved_params[pname] = val

        tpl = sc_def.latex_template
        if tpl == "__BUILTIN_COLUMNS__":
            return self._render_builtin_columns(node)
        if tpl == "__BUILTIN_COL__":
            w = _parse_width_expr(str(resolved_params.get("width", "")), default=r"0.48\textwidth")
            body = self._render_blocks(node.children)
            return f"\\begin{{minipage}}[t]{{{w}}}\n{body}\n\\end{{minipage}}"

        is_table_wrapper = (
            not node.inline
            and tpl.strip() == "{{body}}"
            and any(isinstance(c, Table) for c in node.children)
        )
        if is_table_wrapper:
            self._pending_table_opts = resolved_params

        body_tex = self._render_blocks(node.children) if not node.inline else ""
        self._pending_table_opts = None

        if tpl == "__BUILTIN_FIGURE__":
            return self._render_builtin_figure(resolved_params)
        if tpl == "__BUILTIN_CALLOUT__":
            return self._render_builtin_callout(resolved_params, body_tex)
        if tpl.startswith("__BUILTIN_ALERT_"):
            kind = tpl.removeprefix("__BUILTIN_ALERT_").removesuffix("__")
            return self._render_builtin_alert(kind, resolved_params, body_tex)
        if tpl == "__BUILTIN_BOX__":
            if self._box_env:
                return f"\\begin{{{self._box_env}}}\n{body_tex}\n\\end{{{self._box_env}}}"
            if "tcolorbox" in self._pkgs:
                return (
                    "\\begin{tcolorbox}[colback=white, colframe=black!25, boxrule=0.8pt, sharp corners]\n"
                    f"{body_tex}\n\\end{{tcolorbox}}"
                )
            return f"\\noindent\\fbox{{\\parbox{{0.96\\textwidth}}{{{body_tex}}}}}"
        if tpl == "__BUILTIN_KBD__":
            return self._render_builtin_kbd(str(resolved_params.get("keys", "")))
        if tpl == "__BUILTIN_APPENDIX__":
            prefix = "\\addtocontents{toc}{\\vspace{2em}}\n" if self._use_chapters else ""
            return f"{prefix}\\appendix\n{body_tex}"
        if tpl == "__BUILTIN_REFERENCES__":
            title = escape_latex(str(resolved_params.get("title", "References")))
            if self._use_chapters:
                return (
                    "\\addtocontents{toc}{\\vspace{2em}}\n"
                    "\\backmatter\n"
                    f"\\phantomsection\\chapter*{{{title}}}\n"
                    f"\\addcontentsline{{toc}}{{chapter}}{{{title}}}\n"
                    f"\\markboth{{{title}}}{{{title}}}\n"
                    f"{body_tex}"
                )
            return f"\\section*{{{title}}}\n{body_tex}"

        raw_values = {**resolved_params, "body": body_tex}
        preformatted = {k: _format_scalar(v) for k, v in resolved_params.items()}
        preformatted["body"] = body_tex
        return _render_template(tpl, raw_values, preformatted)

    def _render_builtin_columns(self, node: ShortcodeNode) -> str:
        cols = [c for c in node.children if isinstance(c, ShortcodeNode) and c.name == "col"]
        if not cols:
            return self._render_blocks(node.children)
        auto_w = f"{max(0.15, (0.96 - 0.03 * (len(cols) - 1)) / len(cols)):.2f}\\textwidth"
        rendered_cols: list[str] = []
        for col in cols:
            w = _parse_width_expr(str(col.args.get("width", "")), default=auto_w)
            inner = self._render_blocks(col.children)
            rendered_cols.append(f"\\begin{{minipage}}[t]{{{w}}}\n{inner}\n\\end{{minipage}}")
        return "\\noindent\n" + "\n\\hfill\n".join(rendered_cols) + "\n\\par"

    def _render_builtin_figure(self, params: dict[str, Any]) -> str:
        raw_src = str(params.get("src", "")).strip()
        caption = escape_latex(str(params.get("caption", "")))
        width_raw = str(params.get("width", "")).strip()

        if raw_src.startswith(("http://", "https://")):
            mapped = self._asset_map.get(raw_src)
            if not mapped:
                safe_url = _sanitize_url(raw_src)
                label_text = caption or escape_latex(raw_src)
                return f"\\href{{{safe_url}}}{{[Remote Image: {label_text}]}}" if safe_url else label_text
            src = _sanitize_safe_token(mapped)
        else:
            src = _sanitize_safe_token(raw_src)

        label = _sanitize_safe_token(params.get("label") or f"fig:{src}")

        if width_raw:
            w_expr = _parse_width_expr(width_raw, default=r"\textwidth")
            img = f"\\includegraphics[width={w_expr},keepaspectratio]{{\\detokenize{{{src}}}}}"
        elif "adjustbox" in self._pkgs:
            img = (
                "\\adjustbox{max width=\\textwidth,max height=0.65\\textheight}"
                f"{{\\includegraphics{{\\detokenize{{{src}}}}}}}"
            )
        else:
            img = f"\\includegraphics[width=\\textwidth,height=0.5\\textheight,keepaspectratio]{{\\detokenize{{{src}}}}}"

        pos = "[H]" if "float" in self._pkgs else "[htbp]"
        return (
            f"\\begin{{figure}}{pos}\n"
            "  \\centering\n"
            f"  {img}\n"
            f"  \\caption{{{caption}}}\n"
            f"  \\label{{{label}}}\n"
            "\\end{figure}"
        )

    def _render_builtin_callout(self, params: dict[str, Any], body_tex: str) -> str:
        title = escape_latex(str(params.get("title", "Note")))
        tone = str(params.get("tone", "info")).upper()
        bg, border = _ALERT_STYLES.get("NOTE" if tone == "INFO" else tone, ("gray!6", "black!65"))
        if "tcolorbox" in self._pkgs:
            return (
                f"\\begin{{tcolorbox}}[title={{\\textbf{{{title}}}}}, colback={bg}, colframe={border}]\n"
                f"{body_tex}\n"
                "\\end{tcolorbox}"
            )
        return f"\\begin{{quote}}\n\\textbf{{{title}:}}\\par\n{body_tex}\n\\end{{quote}}"

    def _render_builtin_alert(self, kind: str, params: dict[str, Any], body_tex: str) -> str:
        low = kind.lower()
        custom_env = _detect_defined_env(self._active_tex, f"lithoalert{low}", f"mdalert{low}")
        if custom_env and params.get("title", kind) == kind:
            return f"\\begin{{{custom_env}}}\n{body_tex}\n\\end{{{custom_env}}}"
        title = escape_latex(str(params.get("title", kind)))
        bg, border = _ALERT_STYLES.get(kind, ("gray!6", "black!65"))
        if "tcolorbox" in self._pkgs:
            return (
                f"\\begin{{tcolorbox}}[colback={bg}, colframe={border}, boxrule=0.8pt, sharp corners, "
                f"title={{\\textbf{{{title}}}}}]\n{body_tex}\n\\end{{tcolorbox}}"
            )
        return f"\\begin{{quote}}\n\\textbf{{{title}:}}\\par\n{body_tex}\n\\end{{quote}}"

    def _render_builtin_kbd(self, keys: str) -> str:
        stripped = keys.strip()
        parts = ["+"] if stripped == "+" else [p.strip() for p in stripped.split("+") if p.strip()]
        if not parts:
            return ""
        if self._kbdkey_cmd:
            return r"\,{\ttfamily +}\,".join(f"\\{self._kbdkey_cmd}{{{escape_latex(p)}}}" for p in parts)
        return r"\,+\,".join(f"\\fbox{{\\small\\ttfamily {escape_latex(p)}}}" for p in parts)

    def visit_text(self, node: Text) -> str:
        return escape_latex(node.value)

    def visit_emphasis(self, node: Emphasis) -> str:
        return f"\\emph{{{self._render_inlines(node.children)}}}"

    def visit_strong(self, node: Strong) -> str:
        return f"\\textbf{{{self._render_inlines(node.children)}}}"

    def visit_strikethrough(self, node: Strikethrough) -> str:
        inner = self._render_inlines(node.children)
        return f"\\sout{{{inner}}}" if "ulem" in self._pkgs else inner

    def visit_superscript(self, node: Superscript) -> str:
        return f"\\textsuperscript{{{self._render_inlines(node.children)}}}"

    def visit_subscript(self, node: Subscript) -> str:
        return f"\\textsubscript{{{self._render_inlines(node.children)}}}"

    def visit_small_caps(self, node: SmallCaps) -> str:
        return f"\\textsc{{{self._render_inlines(node.children)}}}"

    def visit_line_break(self, _node: LineBreak) -> str:
        return r"\\" + "\n"

    def visit_inline_code(self, node: InlineCode) -> str:
        escaped = escape_latex(node.value).replace("--", "-{}-")
        if self._inlinecode_cmd:
            return f"\\{self._inlinecode_cmd}{{{escaped}}}"
        return f"\\texttt{{{escaped}}}"

    def visit_inline_math(self, node: InlineMath) -> str:
        return f"${node.value}$"

    def visit_highlight(self, node: Highlight) -> str:
        inner = self._render_inlines(node.children)
        if "xcolor" in self._pkgs:
            return f"\\colorbox{{yellow!30}}{{{inner}}}"
        return inner

    def visit_underline(self, node: Underline) -> str:
        return f"\\underline{{{self._render_inlines(node.children)}}}"

    def visit_link(self, node: Link) -> str:
        safe = _sanitize_url(node.url)
        label = self._render_inlines(node.children)
        if not safe:
            return label
        return f"\\href{{{safe}}}{{{label}}}"

    def visit_image(self, node: Image) -> str:
        raw_url = node.url.strip()
        caption = escape_latex(node.title or node.alt)

        if raw_url.startswith(("http://", "https://")):
            mapped = self._asset_map.get(raw_url)
            if not mapped:
                safe_url = _sanitize_url(raw_url)
                label_text = caption or escape_latex(raw_url)
                return f"\\href{{{safe_url}}}{{[Remote Image: {label_text}]}}" if safe_url else label_text
            img_path = mapped
        else:
            img_path = _sanitize_url(raw_url)
            if not img_path:
                return escape_latex(node.alt)

        cap_line = f"\\caption{{{caption}}}\n" if caption else ""
        pos = "[H]" if "float" in self._pkgs else "[htbp]"
        w_expr = _parse_width_expr(node.width, default=r"0.8\textwidth")
        height_opt = "" if node.width else ",height=0.5\\textheight"
        return (
            f"\\begin{{figure}}{pos}\n"
            "\\centering\n"
            f"\\includegraphics[width={w_expr}{height_opt},keepaspectratio]{{\\detokenize{{{img_path}}}}}\n"
            f"{cap_line}"
            "\\end{figure}"
        )

    def visit_citation(self, node: Citation) -> str:
        keys = ",".join(node.keys)
        return f"\\cite{{{keys}}}"

    def visit_footnote_ref(self, node: FootnoteRef) -> str:
        inlines = self._bound.document.footnotes.get(node.ref_id)
        if not inlines:
            return ""
        return f"\\footnote{{{self._render_inlines(inlines)}}}"

    def visit_inline_footnote(self, node: InlineFootnote) -> str:
        return f"\\footnote{{{self._render_inlines(node.children)}}}"
