"""Recursive-descent block & inline parser for the 3-tier Litho dialect."""

from __future__ import annotations

import re
from typing import Any

import yaml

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
    SourceSpan,
    Strikethrough,
    Strong,
    Subscript,
    Superscript,
    Table,
    Text,
    ThematicBreak,
    Underline,
)
from ..diagnostics import Diagnostic
from ..tokenizer import Token, TokenKind, Tokenizer, parse_shortcode_attrs

_ALIGN_CELL_RE = re.compile(r"^:?-{3,}:?$")
_HEADING_LABEL_RE = re.compile(r"^(.*?)\s*\{#([A-Za-z0-9_:-]+)\}\s*$")
_GH_ALERT_RE = re.compile(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s+(.*))?$", re.IGNORECASE)
_IMG_WIDTH_ATTR_RE = re.compile(r'width="?([0-9]+(?:\.[0-9]+)?(?:%|cm|mm|in|pt|em|ex)?|0?\.[0-9]+)"?')

_REF_PREFIX_KINDS = {
    "fig:": "Figure",
    "tab:": "Table",
    "chap:": "Chapter",
    "sec:": "Section",
    "eq:": "Equation",
    "app:": "Appendix",
}

# Ordered inline token patterns (longest/most-specific first; backslash escapes first!)
_INLINE_RE = re.compile(
    r"(?P<escaped>\\[*_\[\]`$~\^+=\\{}<>|!])"
    r"|(?P<shortcode>\{\{\s*[A-Za-z][A-Za-z0-9_-]*(?:\s+[^}]*)?\s*\}\})"
    r"|(?P<code>`[^`\n]+`)"
    r"|(?P<math>\$[^$\n]+\$)"
    r"|(?P<inline_fn>\^\[(?P<ifn_body>[^\]\n]+)\])"
    r"|(?P<footnote>\[\^(?P<fn_id>[A-Za-z0-9_-]+)\])"
    r"|(?P<cite>\[@[A-Za-z0-9_:-]+(?:\s*;\s*@[A-Za-z0-9_:-]+)*\])"
    r"|(?P<shorthand_ref>\[#(?P<ref_id>[A-Za-z0-9_:-]+)\])"
    r"|(?P<kbd>\[\[(?P<kbd_body>(?:(?!\]\])[^\n])+)\]\])"
    r'|(?P<image>!\[(?P<img_alt>[^\]]*)\]\((?P<img_url>[^)\s]+)(?:\s+"(?P<img_title>[^"]*)")?\)(?:\{(?P<img_attrs>[^}\n]+)\})?)'
    r"|(?P<link>\[(?P<link_text>[^\]]+)\]\((?P<link_url>(?:[^()\s]+|\([^()\s]*\))+)\))"
    r"|(?P<br><br\s*/?>)"
    r"|(?P<highlight>==(?P<hl_body>[^=\n]+)==)"
    r"|(?P<underline>\+\+(?P<ul_body>[^+\n]+)\+\+)"
    r"|(?P<strike>~~(?P<st_body>[^~\n]+)~~)"
    r"|(?P<smallcaps>\^\^(?P<sc_body>[^\^\n]+)\^\^)"
    r"|(?P<sup>\^(?P<sup_body>[^\^\s\n]+)\^)"
    r"|(?P<sub>~(?P<sub_body>[^~\s\n]+)~)"
    r"|(?P<strong>\*\*(?P<s_body>[^*\n]+)\*\*|__(?P<s_body2>[^_\n]+)__)"
    r"|(?P<em_node>\*(?P<e_body>[^*\n]+)\*|_(?P<e_body2>[^_\n]+)_)"
)
_INLINE_SC_INNER_RE = re.compile(r"^\{\{\s*([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*?))?\s*\}\}$")


def _infer_ref_kind(ref_id: str) -> str:
    low = ref_id.lower()
    for prefix, kind in _REF_PREFIX_KINDS.items():
        if low.startswith(prefix):
            return kind
    return ""


def parse_inlines(text: str, line: int, diags: list[Diagnostic]) -> list[ASTNode]:
    """Parse Tier 1, Tier 2, and Tier 3 inline constructs."""
    nodes: list[ASTNode] = []
    pos = 0
    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            nodes.append(Text(value=text[pos : m.start()], span=SourceSpan(line, pos + 1, line)))
        span = SourceSpan(line, m.start() + 1, line)
        kind = m.lastgroup

        if kind == "escaped":
            nodes.append(Text(value=m.group(0)[1], span=span))
        elif kind == "shortcode":
            inner = _INLINE_SC_INNER_RE.match(m.group(0))
            if inner:
                attrs, attr_diags = parse_shortcode_attrs(inner.group(2) or "", line)
                diags.extend(attr_diags)
                nodes.append(ShortcodeNode(name=inner.group(1), args=attrs, inline=True, span=span))
        elif kind == "code":
            nodes.append(InlineCode(value=m.group(0)[1:-1], span=span))
        elif kind == "math":
            nodes.append(InlineMath(value=m.group(0)[1:-1], span=span))
        elif kind == "inline_fn":
            nodes.append(
                InlineFootnote(children=parse_inlines(m.group("ifn_body"), line, diags), span=span)
            )
        elif kind == "footnote":
            nodes.append(FootnoteRef(ref_id=m.group("fn_id"), span=span))
        elif kind == "cite":
            keys = [part.strip().lstrip("@") for part in m.group(0)[1:-1].split(";")]
            nodes.append(Citation(keys=keys, span=span))
        elif kind == "shorthand_ref":
            rid = m.group("ref_id")
            nodes.append(
                ShortcodeNode(
                    name="ref",
                    args={"id": rid, "kind": _infer_ref_kind(rid)},
                    inline=True,
                    span=span,
                )
            )
        elif kind == "kbd":
            cleaned = re.sub(r"[\[\]]", "", m.group("kbd_body")).strip()
            nodes.append(ShortcodeNode(name="kbd", args={"keys": cleaned}, inline=True, span=span))
        elif kind == "image":
            width = ""
            raw_attrs = m.group("img_attrs") or ""
            if wm := _IMG_WIDTH_ATTR_RE.search(raw_attrs):
                width = wm.group(1)
            nodes.append(
                Image(
                    url=m.group("img_url"),
                    alt=m.group("img_alt"),
                    title=m.group("img_title") or "",
                    width=width,
                    span=span,
                )
            )
        elif kind == "link":
            children = parse_inlines(m.group("link_text"), line, diags)
            nodes.append(Link(url=m.group("link_url"), children=children, span=span))
        elif kind == "br":
            nodes.append(LineBreak(span=span))
        elif kind == "highlight":
            nodes.append(Highlight(children=parse_inlines(m.group("hl_body"), line, diags), span=span))
        elif kind == "underline":
            nodes.append(Underline(children=parse_inlines(m.group("ul_body"), line, diags), span=span))
        elif kind == "strike":
            nodes.append(Strikethrough(children=parse_inlines(m.group("st_body"), line, diags), span=span))
        elif kind == "smallcaps":
            nodes.append(SmallCaps(children=parse_inlines(m.group("sc_body"), line, diags), span=span))
        elif kind == "sup":
            nodes.append(Superscript(children=parse_inlines(m.group("sup_body"), line, diags), span=span))
        elif kind == "sub":
            nodes.append(Subscript(children=parse_inlines(m.group("sub_body"), line, diags), span=span))
        elif kind == "strong":
            body = m.group("s_body") or m.group("s_body2") or ""
            nodes.append(Strong(children=parse_inlines(body, line, diags), span=span))
        elif kind == "em_node":
            body = m.group("e_body") or m.group("e_body2") or ""
            nodes.append(Emphasis(children=parse_inlines(body, line, diags), span=span))

        pos = m.end()

    if pos < len(text):
        nodes.append(Text(value=text[pos:], span=SourceSpan(line, pos + 1, line)))
    return nodes


class Parser:
    """Parses Litho tokens into a Document AST with structured diagnostics."""

    def __init__(self, tokens: list[Token], source_text: str = "") -> None:
        self.tokens = tokens
        self.source_text = source_text
        self.pos = 0
        self.diagnostics: list[Diagnostic] = []
        self.footnotes: dict[str, list[ASTNode]] = {}

    @classmethod
    def parse_text(cls, text: str) -> tuple[Document, list[Diagnostic]]:
        tokens, lex_diags = Tokenizer(text).tokenize()
        parser = cls(tokens, source_text=text)
        doc = parser.parse()
        return doc, [*lex_diags, *parser.diagnostics]

    def _peek(self) -> Token:
        return self.tokens[self.pos]

    def _advance(self) -> Token:
        tok = self.tokens[self.pos]
        if tok.kind != TokenKind.EOF:
            self.pos += 1
        return tok

    def parse(self) -> Document:
        frontmatter: dict[str, Any] = {}
        if self._peek().kind == TokenKind.FRONTMATTER:
            fm_tok = self._advance()
            frontmatter = self._parse_frontmatter(fm_tok)

        children = self._parse_blocks(close_colons=0)
        end_line = self.tokens[-1].line if self.tokens else 1
        return Document(
            frontmatter=frontmatter,
            source_text=self.source_text,
            footnotes=self.footnotes,
            children=children,
            span=SourceSpan(1, 1, end_line),
        )

    def _parse_frontmatter(self, tok: Token) -> dict[str, Any]:
        if not tok.text.strip():
            return {}
        try:
            loaded = yaml.safe_load(tok.text)
        except yaml.YAMLError as exc:
            line = tok.line + 1
            col = 1
            if hasattr(exc, "problem_mark") and exc.problem_mark is not None:
                line = tok.line + 1 + exc.problem_mark.line
                col = exc.problem_mark.column + 1
            self.diagnostics.append(
                Diagnostic(
                    severity="error",
                    code="PARSE_FRONTMATTER",
                    message=f"Invalid YAML frontmatter: {exc}",
                    line=line,
                    column=col,
                )
            )
            return {}
        if not isinstance(loaded, dict):
            self.diagnostics.append(
                Diagnostic(
                    severity="error",
                    code="PARSE_FRONTMATTER_TYPE",
                    message="Frontmatter must be a YAML mapping (key: value).",
                    line=tok.line,
                )
            )
            return {}
        return loaded

    def _parse_blocks(self, close_colons: int = 0) -> list[ASTNode]:
        blocks: list[ASTNode] = []
        while self._peek().kind != TokenKind.EOF:
            tok = self._peek()
            if tok.kind == TokenKind.BLANK:
                self._advance()
                continue
            if tok.kind == TokenKind.SHORTCODE_CLOSE:
                tok_colons = tok.meta.get("colons", 3)
                if close_colons and tok_colons >= close_colons:
                    break
                if close_colons:
                    # Shorter closing fence inside a larger outer fence — treat as unmatched warning/break
                    break
                self.diagnostics.append(
                    Diagnostic(
                        severity="error",
                        code="PARSE_UNMATCHED_SHORTCODE",
                        message="Unexpected ':::' without matching opening shortcode block.",
                        line=tok.line,
                    )
                )
                self._advance()
                continue
            node = self._parse_block()
            if node is not None:
                blocks.append(node)
        return blocks

    def _parse_block(self) -> ASTNode | None:
        tok = self._peek()
        if tok.kind == TokenKind.FOOTNOTE_DEF:
            self._advance()
            self.footnotes[tok.meta["id"]] = parse_inlines(tok.text, tok.line, self.diagnostics)
            return None
        if tok.kind == TokenKind.HEADING:
            self._advance()
            heading_text = tok.text
            label = ""
            if m := _HEADING_LABEL_RE.match(heading_text):
                heading_text = m.group(1).strip()
                label = m.group(2)
            inlines = parse_inlines(heading_text, tok.line, self.diagnostics)
            return Heading(
                level=tok.meta["level"],
                label=label,
                children=inlines,
                span=SourceSpan(tok.line, 1, tok.line),
            )
        if tok.kind == TokenKind.THEMATIC_BREAK:
            self._advance()
            return ThematicBreak(span=SourceSpan(tok.line, 1, tok.line))
        if tok.kind == TokenKind.CODE_FENCE:
            return self._parse_code_fence()
        if tok.kind == TokenKind.MATH_FENCE:
            return self._parse_math_block()
        if tok.kind == TokenKind.SHORTCODE_OPEN:
            return self._parse_shortcode_block()
        if tok.kind == TokenKind.BLOCKQUOTE:
            return self._parse_blockquote()
        if tok.kind == TokenKind.LIST_ITEM:
            return self._parse_list()
        if tok.kind == TokenKind.TABLE_ROW:
            return self._parse_table()
        if (
            tok.kind == TokenKind.TEXT
            and self.pos + 1 < len(self.tokens)
            and self.tokens[self.pos + 1].kind == TokenKind.DEF_DESC
        ):
            return self._parse_def_list()
        return self._parse_paragraph()

    def _parse_code_fence(self) -> CodeBlock | MermaidBlock:
        open_tok = self._advance()
        lang = open_tok.meta.get("language", "")
        lines: list[str] = []
        end_line = open_tok.line
        closed = False
        while self._peek().kind != TokenKind.EOF:
            t = self._advance()
            end_line = t.line
            if t.kind == TokenKind.CODE_FENCE and t.meta.get("closing"):
                closed = True
                break
            lines.append(t.text)
        if not closed:
            self.diagnostics.append(
                Diagnostic(
                    severity="error",
                    code="PARSE_UNCLOSED_CODE_FENCE",
                    message="Unclosed fenced code block (missing closing '```').",
                    line=open_tok.line,
                )
            )
        content = "\n".join(lines)
        span = SourceSpan(open_tok.line, 1, end_line)
        if lang.lower() == "mermaid":
            return MermaidBlock(content=content, span=span)
        return CodeBlock(language=lang, content=content, span=span)

    def _parse_math_block(self) -> MathBlock:
        open_tok = self._advance()
        label = open_tok.meta.get("label", "")
        lines: list[str] = []
        end_line = open_tok.line
        closed = False
        while self._peek().kind != TokenKind.EOF:
            t = self._advance()
            end_line = t.line
            if t.kind == TokenKind.MATH_FENCE and t.meta.get("closing"):
                closed = True
                if t.meta.get("label"):
                    label = t.meta["label"]
                break
            lines.append(t.text)
        if not closed:
            self.diagnostics.append(
                Diagnostic(
                    severity="error",
                    code="PARSE_UNCLOSED_MATH",
                    message="Unclosed display math block (missing closing '$$').",
                    line=open_tok.line,
                )
            )
        return MathBlock(content="\n".join(lines), label=label, span=SourceSpan(open_tok.line, 1, end_line))

    def _parse_shortcode_block(self) -> ShortcodeNode:
        open_tok = self._advance()
        open_colons = open_tok.meta.get("colons", 3)
        children = self._parse_blocks(close_colons=open_colons)
        end_line = open_tok.line
        if self._peek().kind == TokenKind.SHORTCODE_CLOSE:
            end_line = self._advance().line
        else:
            self.diagnostics.append(
                Diagnostic(
                    severity="error",
                    code="PARSE_UNCLOSED_SHORTCODE",
                    message=f"Unclosed shortcode block ':::{open_tok.meta['name']}' (missing closing ':::').",
                    line=open_tok.line,
                )
            )
        return ShortcodeNode(
            name=open_tok.meta["name"],
            args=dict(open_tok.meta.get("args", {})),
            inline=False,
            children=children,
            span=SourceSpan(open_tok.line, 1, end_line),
        )

    def _parse_blockquote(self) -> Blockquote | ShortcodeNode:
        start = self._peek().line
        lines: list[str] = []
        end_line = start
        while self._peek().kind == TokenKind.BLOCKQUOTE:
            t = self._advance()
            lines.append(t.text)
            end_line = t.line

        # GitHub / Obsidian alert sugar: `> [!NOTE] Optional Title` -> ShortcodeNode("note")
        if lines and (m := _GH_ALERT_RE.match(lines[0].strip())):
            alert_kind = m.group(1).lower()
            custom_title = (m.group(2) or "").strip()
            body_text = "\n".join(lines[1:])
            inner_doc, inner_diags = Parser.parse_text(body_text)
            self.diagnostics.extend(inner_diags)
            args = {"title": custom_title} if custom_title else {}
            return ShortcodeNode(
                name=alert_kind,
                args=args,
                inline=False,
                children=inner_doc.children,
                span=SourceSpan(start, 1, end_line),
            )

        inner_doc, inner_diags = Parser.parse_text("\n".join(lines))
        self.diagnostics.extend(inner_diags)
        return Blockquote(children=inner_doc.children, span=SourceSpan(start, 1, end_line))

    def _parse_list(self, min_indent: int | None = None) -> ListBlock:
        first = self._peek()
        base_indent = first.meta.get("indent", 0) if min_indent is None else min_indent
        ordered = bool(first.meta.get("ordered", False))
        items: list[ASTNode] = []
        end_line = first.line

        while True:
            cur = self._peek()
            # Allow a single blank line before an indented continuation block or next list item
            if cur.kind == TokenKind.BLANK:
                nxt = self.tokens[self.pos + 1] if self.pos + 1 < len(self.tokens) else None
                if nxt is None:
                    break
                if nxt.kind == TokenKind.CODE_FENCE and nxt.meta.get("indent", 0) > base_indent and items:
                    self._advance()  # consume blank
                    block = self._parse_code_fence()
                    items[-1].children.append(block)
                    end_line = block.span.end_line
                    continue
                if nxt.kind == TokenKind.TEXT and nxt.meta.get("indent", 0) > base_indent and items:
                    self._advance()  # consume blank
                    para = self._parse_indented_paragraph(base_indent)
                    items[-1].children.append(para)
                    end_line = para.span.end_line
                    continue
                if nxt.kind == TokenKind.LIST_ITEM and nxt.meta.get("indent", 0) >= base_indent:
                    if nxt.meta.get("indent", 0) == base_indent and bool(nxt.meta.get("ordered", False)) != ordered:
                        break
                    self._advance()  # consume blank between loose list items
                    continue
                break

            if cur.kind == TokenKind.CODE_FENCE and cur.meta.get("indent", 0) > base_indent and items:
                block = self._parse_code_fence()
                items[-1].children.append(block)
                end_line = block.span.end_line
                continue

            if cur.kind == TokenKind.TEXT and cur.meta.get("indent", 0) > base_indent and items:
                para = self._parse_indented_paragraph(base_indent)
                items[-1].children.append(para)
                end_line = para.span.end_line
                continue

            if cur.kind != TokenKind.LIST_ITEM:
                break

            cur_indent = cur.meta.get("indent", 0)
            if cur_indent < base_indent:
                break
            if cur_indent > base_indent:
                nested = self._parse_list(min_indent=cur_indent)
                if items:
                    items[-1].children.append(nested)
                    end_line = nested.span.end_line
                else:
                    items.append(nested)
                    end_line = nested.span.end_line
                continue
            if bool(cur.meta.get("ordered", False)) != ordered:
                break

            t = self._advance()
            end_line = t.line
            items.append(
                ListItem(
                    checked=t.meta.get("checked"),
                    children=parse_inlines(t.text, t.line, self.diagnostics),
                    span=SourceSpan(t.line, 1, t.line),
                )
            )
        return ListBlock(ordered=ordered, children=items, span=SourceSpan(first.line, 1, end_line))

    def _parse_indented_paragraph(self, base_indent: int) -> Paragraph:
        start = self._peek().line
        raw_lines: list[tuple[str, int]] = []
        end_line = start
        while self._peek().kind == TokenKind.TEXT and self._peek().meta.get("indent", 0) > base_indent:
            t = self._advance()
            raw_lines.append((t.text, t.line))
            end_line = t.line
        return self._build_paragraph_from_lines(raw_lines, start, end_line)

    def _parse_def_list(self) -> DefList:
        start = self._peek().line
        items: list[ASTNode] = []
        end_line = start
        while (
            self._peek().kind == TokenKind.TEXT
            and self.pos + 1 < len(self.tokens)
            and self.tokens[self.pos + 1].kind == TokenKind.DEF_DESC
        ):
            term_tok = self._advance()
            defs: list[list[ASTNode]] = []
            while self._peek().kind == TokenKind.DEF_DESC:
                d_tok = self._advance()
                end_line = d_tok.line
                defs.append(parse_inlines(d_tok.text, d_tok.line, self.diagnostics))
            items.append(
                DefItem(
                    term=parse_inlines(term_tok.text, term_tok.line, self.diagnostics),
                    definitions=defs,
                    span=SourceSpan(term_tok.line, 1, end_line),
                )
            )
            if (
                self._peek().kind == TokenKind.BLANK
                and self.pos + 2 < len(self.tokens)
                and self.tokens[self.pos + 1].kind == TokenKind.TEXT
                and self.tokens[self.pos + 2].kind == TokenKind.DEF_DESC
            ):
                self._advance()
        return DefList(children=items, span=SourceSpan(start, 1, end_line))

    def _parse_table(self) -> Table | Paragraph:
        start_tok = self._peek()
        if self.pos + 1 >= len(self.tokens) or self.tokens[self.pos + 1].kind != TokenKind.TABLE_ROW:
            return self._parse_paragraph()
        sep_cells = _split_table_row(self.tokens[self.pos + 1].text)
        if not sep_cells or not all(_ALIGN_CELL_RE.match(c) for c in sep_cells):
            return self._parse_paragraph()

        header_tok = self._advance()
        self._advance()  # consume separator row
        alignments = [_parse_alignment(c) for c in sep_cells]
        headers = [
            parse_inlines(c, header_tok.line, self.diagnostics)
            for c in _split_table_row(header_tok.text)
        ]
        rows: list[list[list[ASTNode]]] = []
        end_line = header_tok.line + 1
        while self._peek().kind == TokenKind.TABLE_ROW:
            r_tok = self._advance()
            end_line = r_tok.line
            rows.append([parse_inlines(c, r_tok.line, self.diagnostics) for c in _split_table_row(r_tok.text)])

        caption = ""
        look = self.pos + 1 if self._peek().kind == TokenKind.BLANK else self.pos
        if look < len(self.tokens) and self.tokens[look].kind == TokenKind.DEF_DESC:
            if self._peek().kind == TokenKind.BLANK:
                self._advance()
            cap_tok = self._advance()
            caption = cap_tok.text.strip()
            end_line = cap_tok.line

        return Table(
            headers=headers,
            alignments=alignments,
            rows=rows,
            caption=caption,
            span=SourceSpan(start_tok.line, 1, end_line),
        )

    def _parse_paragraph(self) -> Paragraph:
        start = self._peek().line
        raw_lines: list[tuple[str, int]] = []
        end_line = start
        while self._peek().kind in {TokenKind.TEXT, TokenKind.TABLE_ROW}:
            if (
                raw_lines
                and self._peek().kind == TokenKind.TEXT
                and self.pos + 1 < len(self.tokens)
                and self.tokens[self.pos + 1].kind == TokenKind.DEF_DESC
            ):
                break
            t = self._advance()
            raw_lines.append((t.text, t.line))
            end_line = t.line
        return self._build_paragraph_from_lines(raw_lines, start, end_line)

    def _build_paragraph_from_lines(
        self, raw_lines: list[tuple[str, int]], start: int, end_line: int
    ) -> Paragraph:
        children: list[ASTNode] = []
        for idx, (raw, ln) in enumerate(raw_lines):
            hard_break = idx < len(raw_lines) - 1 and (raw.endswith("  ") or raw.endswith("\\"))
            cleaned = raw[:-1].rstrip() if raw.endswith("\\") else raw.strip()
            if idx > 0 and children and not isinstance(children[-1], LineBreak):
                children.append(Text(value=" ", span=SourceSpan(ln, 1, ln)))
            children.extend(parse_inlines(cleaned, ln, self.diagnostics))
            if hard_break:
                children.append(LineBreak(span=SourceSpan(ln, len(raw), ln)))
        return Paragraph(children=children, span=SourceSpan(start, 1, end_line))


def _split_table_row(row_text: str) -> list[str]:
    inner = row_text.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [c.strip() for c in inner.split("|")]


def _parse_alignment(spec: str) -> str:
    left = spec.startswith(":")
    right = spec.endswith(":")
    if left and right:
        return "c"
    if right:
        return "r"
    return "l"
