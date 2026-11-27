"""Abstract Syntax Tree (AST) node definitions for the 3-tier Litho dialect."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class NodeKind(StrEnum):
    DOCUMENT = "document"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    CODE_BLOCK = "code_block"
    MERMAID_BLOCK = "mermaid_block"
    MATH_BLOCK = "math_block"
    BLOCKQUOTE = "blockquote"
    LIST = "list"
    LIST_ITEM = "list_item"
    DEF_LIST = "def_list"
    DEF_ITEM = "def_item"
    TABLE = "table"
    THEMATIC_BREAK = "thematic_break"
    SHORTCODE_BLOCK = "shortcode_block"
    TEXT = "text"
    EMPHASIS = "emphasis"
    STRONG = "strong"
    STRIKETHROUGH = "strikethrough"
    SUPERSCRIPT = "superscript"
    SUBSCRIPT = "subscript"
    SMALL_CAPS = "small_caps"
    LINE_BREAK = "line_break"
    INLINE_CODE = "inline_code"
    INLINE_MATH = "inline_math"
    HIGHLIGHT = "highlight"
    UNDERLINE = "underline"
    LINK = "link"
    IMAGE = "image"
    CITATION = "citation"
    FOOTNOTE_REF = "footnote_ref"
    INLINE_FOOTNOTE = "inline_footnote"
    SHORTCODE_INLINE = "shortcode_inline"


@dataclass(frozen=True)
class SourceSpan:
    line: int = 1
    column: int = 1
    end_line: int = 1


@dataclass
class ASTNode:
    kind: NodeKind = field(init=False)
    span: SourceSpan = field(default_factory=SourceSpan, kw_only=True)
    children: list[ASTNode] = field(default_factory=list, kw_only=True)

    def accept(self, visitor: Any) -> Any:
        method = getattr(visitor, f"visit_{self.kind.value}", None)
        if method is None:
            return visitor.generic_visit(self)
        return method(self)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind.value,
            "span": {"line": self.span.line, "column": self.span.column, "end_line": self.span.end_line},
        }
        for key, val in self.__dict__.items():
            if key in {"kind", "span", "children", "source_text"}:
                continue
            if isinstance(val, list):
                out[key] = [
                    [c.to_dict() if isinstance(c, ASTNode) else c for c in item]
                    if isinstance(item, list)
                    else (item.to_dict() if isinstance(item, ASTNode) else item)
                    for item in val
                ]
            elif isinstance(val, ASTNode):
                out[key] = val.to_dict()
            else:
                out[key] = val
        if self.children:
            out["children"] = [c.to_dict() for c in self.children]
        return out


@dataclass
class Document(ASTNode):
    frontmatter: dict[str, Any] = field(default_factory=dict)
    source_text: str = ""
    footnotes: dict[str, list[ASTNode]] = field(default_factory=dict)
    kind: NodeKind = field(default=NodeKind.DOCUMENT, init=False)


@dataclass
class Heading(ASTNode):
    level: int = 1
    label: str = ""
    kind: NodeKind = field(default=NodeKind.HEADING, init=False)


@dataclass
class Paragraph(ASTNode):
    kind: NodeKind = field(default=NodeKind.PARAGRAPH, init=False)


@dataclass
class CodeBlock(ASTNode):
    language: str = ""
    content: str = ""
    kind: NodeKind = field(default=NodeKind.CODE_BLOCK, init=False)


@dataclass
class MermaidBlock(ASTNode):
    content: str = ""
    kind: NodeKind = field(default=NodeKind.MERMAID_BLOCK, init=False)


@dataclass
class MathBlock(ASTNode):
    content: str = ""
    label: str = ""
    kind: NodeKind = field(default=NodeKind.MATH_BLOCK, init=False)


@dataclass
class Blockquote(ASTNode):
    kind: NodeKind = field(default=NodeKind.BLOCKQUOTE, init=False)


@dataclass
class ListItem(ASTNode):
    checked: str | None = None  # None = normal, "x" = done, " " = todo, "/" = partial
    kind: NodeKind = field(default=NodeKind.LIST_ITEM, init=False)


@dataclass
class ListBlock(ASTNode):
    ordered: bool = False
    kind: NodeKind = field(default=NodeKind.LIST, init=False)


@dataclass
class DefItem(ASTNode):
    term: list[ASTNode] = field(default_factory=list)
    definitions: list[list[ASTNode]] = field(default_factory=list)
    kind: NodeKind = field(default=NodeKind.DEF_ITEM, init=False)


@dataclass
class DefList(ASTNode):
    kind: NodeKind = field(default=NodeKind.DEF_LIST, init=False)


@dataclass
class Table(ASTNode):
    headers: list[list[ASTNode]] = field(default_factory=list)
    alignments: list[str] = field(default_factory=list)
    rows: list[list[list[ASTNode]]] = field(default_factory=list)
    caption: str = ""
    kind: NodeKind = field(default=NodeKind.TABLE, init=False)


@dataclass
class ThematicBreak(ASTNode):
    kind: NodeKind = field(default=NodeKind.THEMATIC_BREAK, init=False)


@dataclass
class ShortcodeNode(ASTNode):
    name: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    inline: bool = False

    def __post_init__(self) -> None:
        self.kind = NodeKind.SHORTCODE_INLINE if self.inline else NodeKind.SHORTCODE_BLOCK


@dataclass
class Text(ASTNode):
    value: str = ""
    kind: NodeKind = field(default=NodeKind.TEXT, init=False)


@dataclass
class Emphasis(ASTNode):
    kind: NodeKind = field(default=NodeKind.EMPHASIS, init=False)


@dataclass
class Strong(ASTNode):
    kind: NodeKind = field(default=NodeKind.STRONG, init=False)


@dataclass
class Strikethrough(ASTNode):
    kind: NodeKind = field(default=NodeKind.STRIKETHROUGH, init=False)


@dataclass
class Superscript(ASTNode):
    kind: NodeKind = field(default=NodeKind.SUPERSCRIPT, init=False)


@dataclass
class Subscript(ASTNode):
    kind: NodeKind = field(default=NodeKind.SUBSCRIPT, init=False)


@dataclass
class SmallCaps(ASTNode):
    kind: NodeKind = field(default=NodeKind.SMALL_CAPS, init=False)


@dataclass
class LineBreak(ASTNode):
    kind: NodeKind = field(default=NodeKind.LINE_BREAK, init=False)


@dataclass
class InlineCode(ASTNode):
    value: str = ""
    kind: NodeKind = field(default=NodeKind.INLINE_CODE, init=False)


@dataclass
class InlineMath(ASTNode):
    value: str = ""
    kind: NodeKind = field(default=NodeKind.INLINE_MATH, init=False)


@dataclass
class Highlight(ASTNode):
    kind: NodeKind = field(default=NodeKind.HIGHLIGHT, init=False)


@dataclass
class Underline(ASTNode):
    kind: NodeKind = field(default=NodeKind.UNDERLINE, init=False)


@dataclass
class Link(ASTNode):
    url: str = ""
    kind: NodeKind = field(default=NodeKind.LINK, init=False)


@dataclass
class Image(ASTNode):
    url: str = ""
    alt: str = ""
    title: str = ""
    width: str = ""
    kind: NodeKind = field(default=NodeKind.IMAGE, init=False)


@dataclass
class Citation(ASTNode):
    keys: list[str] = field(default_factory=list)
    kind: NodeKind = field(default=NodeKind.CITATION, init=False)


@dataclass
class FootnoteRef(ASTNode):
    ref_id: str = ""
    kind: NodeKind = field(default=NodeKind.FOOTNOTE_REF, init=False)


@dataclass
class InlineFootnote(ASTNode):
    kind: NodeKind = field(default=NodeKind.INLINE_FOOTNOTE, init=False)
