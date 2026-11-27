"""Line-oriented tokenizer for the 3-tier Litho Markdown dialect."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..diagnostics import Diagnostic


class TokenKind(StrEnum):
    FRONTMATTER = "frontmatter"
    BLANK = "blank"
    HEADING = "heading"
    THEMATIC_BREAK = "thematic_break"
    CODE_FENCE = "code_fence"
    MATH_FENCE = "math_fence"
    SHORTCODE_OPEN = "shortcode_open"
    SHORTCODE_CLOSE = "shortcode_close"
    BLOCKQUOTE = "blockquote"
    LIST_ITEM = "list_item"
    DEF_DESC = "def_desc"
    TABLE_ROW = "table_row"
    FOOTNOTE_DEF = "footnote_def"
    TEXT = "text"
    EOF = "eof"


@dataclass(frozen=True)
class Token:
    kind: TokenKind
    text: str
    line: int
    column: int = 1
    meta: dict[str, Any] = field(default_factory=dict)


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_HR_RE = re.compile(r"^(\*{3,}|-{3,}|_{3,})\s*$")
_CODE_FENCE_RE = re.compile(r"^(\s*)(`{3,})([A-Za-z0-9_+-]*)(?:\s+(.*))?$")
_MATH_FENCE_RE = re.compile(r"^\$\$(?:\s*\{#([A-Za-z0-9_:-]+)\})?\s*$")
_SHORTCODE_OPEN_RE = re.compile(r"^(:{3,})\s*([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*))?$")
_SHORTCODE_CLOSE_RE = re.compile(r"^(:{3,})\s*$")
_BLOCKQUOTE_RE = re.compile(r"^>\s?(.*)$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)(\d+)\.\s+(.*)$")
_TASK_PREFIX_RE = re.compile(r"^\[([xX /])\]\s+(.*)$")
_DEF_DESC_RE = re.compile(r"^:\s+(.*)$")
_TABLE_ROW_RE = re.compile(r"^\|(.+)\|\s*$")
_FOOTNOTE_DEF_RE = re.compile(r"^\[\^([A-Za-z0-9_-]+)\]:\s+(.*)$")
_CODE_OR_COMMENT_RE = re.compile(r"(`+[^`]*`+)|<!--.*?-->|<!--.*$")
_ATTR_RE = re.compile(r'([A-Za-z][A-Za-z0-9_-]*)(?:=(?:"([^"]*)"|([^\s"]+)))?')


def _strip_comments_outside_code(line: str) -> tuple[str, bool]:
    """Strip HTML comments on a single line while preserving inline backtick code spans."""
    opened_multiline = False

    def _repl(m: re.Match[str]) -> str:
        nonlocal opened_multiline
        if m.group(1) is not None:
            return m.group(1)
        if not m.group(0).endswith("-->"):
            opened_multiline = True
        return ""

    return _CODE_OR_COMMENT_RE.sub(_repl, line), opened_multiline


def parse_shortcode_attrs(raw: str, line: int) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Parse `key="value" key2=bare flag` shortcode attributes."""
    attrs: dict[str, Any] = {}
    diags: list[Diagnostic] = []
    if not raw or not raw.strip():
        return attrs, diags

    pos = 0
    s = raw.strip()
    while pos < len(s):
        while pos < len(s) and s[pos].isspace():
            pos += 1
        if pos >= len(s):
            break
        m = _ATTR_RE.match(s, pos)
        if not m:
            diags.append(
                Diagnostic(
                    severity="error",
                    code="LEX_SHORTCODE_ATTR",
                    message=f"Malformed shortcode attribute near: {s[pos:pos + 24]!r}",
                    line=line,
                    column=pos + 1,
                )
            )
            break
        key, quoted, bare = m.group(1), m.group(2), m.group(3)
        if quoted is not None:
            attrs[key] = quoted
        elif bare is not None:
            attrs[key] = _coerce_bare(bare)
        else:
            attrs[key] = True
        pos = m.end()
    return attrs, diags


def _coerce_bare(val: str) -> Any:
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if re.fullmatch(r"-?\d+\.\d+", val):
        return float(val)
    return val


def _leading_indent(raw: str) -> int:
    expanded = raw.expandtabs(2)
    return len(expanded) - len(expanded.lstrip(" "))


class Tokenizer:
    """Produces block-level tokens with accurate 1-based line numbers."""

    def __init__(self, text: str) -> None:
        self.text = text

    def tokenize(self) -> tuple[list[Token], list[Diagnostic]]:
        normalized = self.text.replace("\r\n", "\n").replace("\r", "\n")
        lines = normalized.split("\n")
        tokens: list[Token] = []
        diags: list[Diagnostic] = []
        idx = 0
        n = len(lines)

        # Optional YAML frontmatter at line 1
        if n > 0 and lines[0].strip() == "---":
            end_idx = None
            for j in range(1, n):
                if lines[j].strip() == "---":
                    end_idx = j
                    break
            if end_idx is None:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="LEX_UNCLOSED_FRONTMATTER",
                        message="Unclosed YAML frontmatter block (missing closing '---').",
                        line=1,
                        column=1,
                    )
                )
                return [Token(TokenKind.EOF, "", n + 1)], diags
            fm_body = "\n".join(lines[1:end_idx])
            tokens.append(
                Token(
                    TokenKind.FRONTMATTER,
                    fm_body,
                    line=1,
                    meta={"end_line": end_idx + 1},
                )
            )
            idx = end_idx + 1

        in_code = False
        code_fence_len = 3
        code_indent = 0
        in_math = False
        in_html_comment = False

        while idx < n:
            raw = lines[idx]
            line_no = idx + 1

            if in_code:
                stripped = raw.strip()
                if stripped and stripped == "`" * len(stripped) and len(stripped) >= code_fence_len:
                    tokens.append(Token(TokenKind.CODE_FENCE, raw, line_no, meta={"closing": True}))
                    in_code = False
                else:
                    # Dedent code inside indented list items cleanly
                    content_line = raw[code_indent:] if code_indent and len(raw) >= code_indent and raw[:code_indent].isspace() else raw
                    tokens.append(Token(TokenKind.TEXT, content_line, line_no))
                idx += 1
                continue

            if in_math:
                if m := _MATH_FENCE_RE.match(raw):
                    tokens.append(
                        Token(TokenKind.MATH_FENCE, raw, line_no, meta={"closing": True, "label": m.group(1) or ""})
                    )
                    in_math = False
                else:
                    tokens.append(Token(TokenKind.TEXT, raw, line_no))
                idx += 1
                continue

            # Strip HTML comments outside code/math blocks (single-line & multi-line)
            if in_html_comment:
                end_pos = raw.find("-->")
                if end_pos == -1:
                    idx += 1
                    continue
                raw = raw[end_pos + 3 :]
                in_html_comment = False
                if not raw.strip():
                    idx += 1
                    continue

            if "<!--" in raw:
                cleaned, opens_multi = _strip_comments_outside_code(raw)
                if opens_multi:
                    in_html_comment = True
                raw = cleaned
                if not raw.strip():
                    idx += 1
                    continue

            if not raw.strip():
                tokens.append(Token(TokenKind.BLANK, raw, line_no))
            elif m := _CODE_FENCE_RE.match(raw):
                code_indent = len(m.group(1).expandtabs(2))
                code_fence_len = len(m.group(2))
                tokens.append(
                    Token(
                        TokenKind.CODE_FENCE,
                        raw,
                        line_no,
                        meta={"language": m.group(3), "indent": code_indent},
                    )
                )
                in_code = True
            elif m := _MATH_FENCE_RE.match(raw):
                tokens.append(Token(TokenKind.MATH_FENCE, raw, line_no, meta={"label": m.group(1) or ""}))
                in_math = True
            elif m := _SHORTCODE_CLOSE_RE.match(raw):
                tokens.append(Token(TokenKind.SHORTCODE_CLOSE, raw, line_no, meta={"colons": len(m.group(1))}))
            elif m := _SHORTCODE_OPEN_RE.match(raw):
                attrs, attr_diags = parse_shortcode_attrs(m.group(3) or "", line_no)
                diags.extend(attr_diags)
                tokens.append(
                    Token(
                        TokenKind.SHORTCODE_OPEN,
                        raw,
                        line_no,
                        meta={"name": m.group(2).lower(), "args": attrs, "colons": len(m.group(1))},
                    )
                )
            elif m := _HEADING_RE.match(raw):
                tokens.append(
                    Token(
                        TokenKind.HEADING,
                        m.group(2).strip(),
                        line_no,
                        meta={"level": len(m.group(1))},
                    )
                )
            elif _HR_RE.match(raw):
                tokens.append(Token(TokenKind.THEMATIC_BREAK, raw, line_no))
            elif m := _BLOCKQUOTE_RE.match(raw):
                tokens.append(Token(TokenKind.BLOCKQUOTE, m.group(1), line_no))
            elif m := _FOOTNOTE_DEF_RE.match(raw):
                tokens.append(
                    Token(TokenKind.FOOTNOTE_DEF, m.group(2), line_no, meta={"id": m.group(1)})
                )
            elif m := _UL_RE.match(raw):
                indent = len(m.group(1).expandtabs(2))
                item_text = m.group(2)
                checked = None
                if tm := _TASK_PREFIX_RE.match(item_text):
                    checked = tm.group(1).lower()
                    item_text = tm.group(2)
                tokens.append(
                    Token(
                        TokenKind.LIST_ITEM,
                        item_text,
                        line_no,
                        meta={"ordered": False, "indent": indent, "checked": checked},
                    )
                )
            elif m := _OL_RE.match(raw):
                indent = len(m.group(1).expandtabs(2))
                tokens.append(
                    Token(
                        TokenKind.LIST_ITEM,
                        m.group(3),
                        line_no,
                        meta={"ordered": True, "indent": indent, "checked": None},
                    )
                )
            elif m := _DEF_DESC_RE.match(raw):
                tokens.append(Token(TokenKind.DEF_DESC, m.group(1), line_no))
            elif _TABLE_ROW_RE.match(raw):
                tokens.append(Token(TokenKind.TABLE_ROW, raw.strip(), line_no))
            else:
                tokens.append(Token(TokenKind.TEXT, raw, line_no, meta={"indent": _leading_indent(raw)}))

            idx += 1

        tokens.append(Token(TokenKind.EOF, "", n + 1))
        return tokens, diags
