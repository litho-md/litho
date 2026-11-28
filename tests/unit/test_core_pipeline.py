"""Unit tests for tokenizer, parser, AST, validator, security scanner, binder, and codegen."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

LITHO_ROOT = Path(__file__).resolve().parents[2]
if str(LITHO_ROOT) not in sys.path:
    sys.path.insert(0, str(LITHO_ROOT))

from packages.core import (  # noqa: E402
    Interpreter,
    LatexGenerator,
    LithoError,
    NodeKind,
    Parser,
    SandboxPolicy,
    TemplateBinder,
    TemplateLoader,
    TemplateValidator,
    escape_latex,
    scan_tex_security,
)

TEMPLATES_DIR = LITHO_ROOT.parent / "templates"


class TestParserAndAST(unittest.TestCase):
    def test_parses_all_three_tiers(self) -> None:
        md = (
            "---\n"
            "template: template-uet-thesis\n"
            'title: "Test Doc"\n'
            "---\n\n"
            "# Heading 1\n\n"
            "Text with **bold**, *em*, `code`, $x^2$, ==hl==, ++ul++, [@ref1; @ref2], "
            'and {{badge label="OK"}}.\n\n'
            "$$\na + b = c\n$$\n\n"
            "```mermaid\ngraph LR\n  A --> B\n```\n\n"
            "| A | B |\n| :--- | ---: |\n| 1 | 2 |\n\n"
            ':::callout title="Tip" tone="info"\nInner paragraph.\n:::\n'
        )
        doc, diags = Parser.parse_text(md)
        self.assertEqual([d for d in diags if d.severity == "error"], [])
        self.assertEqual(doc.frontmatter["template"], "template-uet-thesis")
        kinds = [node.kind for node in doc.children]
        self.assertEqual(
            kinds,
            [
                NodeKind.HEADING,
                NodeKind.PARAGRAPH,
                NodeKind.MATH_BLOCK,
                NodeKind.MERMAID_BLOCK,
                NodeKind.TABLE,
                NodeKind.SHORTCODE_BLOCK,
            ],
        )
        # Verify AST serialization works for downstream tooling (VS Code / MCP)
        serialized = doc.to_dict()
        self.assertEqual(serialized["kind"], "document")

    def test_reports_unclosed_shortcode_and_bad_yaml(self) -> None:
        doc, diags = Parser.parse_text(":::callout title=\"Oops\"\nNo closing fence\n")
        codes = {d.code for d in diags}
        self.assertIn("PARSE_UNCLOSED_SHORTCODE", codes)

        _, fm_diags = Parser.parse_text("---\ntitle: [unclosed\n---\nBody\n")
        self.assertTrue(any(d.code == "PARSE_FRONTMATTER" for d in fm_diags))


class TestValidatorAndSecurity(unittest.TestCase):
    def test_flagship_uet_thesis_passes_validation(self) -> None:
        loader = TemplateLoader([TEMPLATES_DIR])
        tpl = loader.load("template-uet-thesis")
        self.assertEqual(tpl.id, "template-uet-thesis")
        diags = TemplateValidator().validate(tpl)
        self.assertEqual(diags, [])

    def test_security_scanner_blocks_dangerous_primitives_and_unvetted_packages(self) -> None:
        malicious = (
            "\\documentclass{article}\n"
            "\\usepackage{shellesc}\n"
            "\\begin{document}\n"
            "\\immediate\\write18{id}\n"
            "\\input{|cat /etc/passwd}\n"
            "\\directlua{os.execute('ls')}\n"
            "\\end{document}\n"
        )
        diags = scan_tex_security(malicious)
        codes = {d.code for d in diags}
        self.assertIn("SEC_UNVETTED_PACKAGE", codes)
        self.assertIn("SEC_WRITE18", codes)
        self.assertIn("SEC_PIPE_INPUT", codes)
        self.assertIn("SEC_LUA", codes)

    def test_sandbox_policy_forbids_shell_escape(self) -> None:
        with self.assertRaises(ValueError):
            SandboxPolicy(shell_escape=True)

    def test_validator_rejects_missing_body_hook(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "manifest.json").write_text(
                json.dumps({"name": "Bad Template", "version": "1.0.0", "description": "Missing body hook."}),
                encoding="utf-8",
            )
            (root / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Static\\end{document}",
                encoding="utf-8",
            )
            tpl = TemplateLoader().load(root)
            diags = TemplateValidator().validate(tpl)
            self.assertTrue(any(d.code == "VAL_MISSING_BODY_HOOK" for d in diags))

    def test_minimal_two_file_template_and_asset_autodiscovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "template-quick-note"
            root.mkdir()
            (root / "media").mkdir()
            (root / "media" / "logo.png").write_bytes(b"fake-png")
            (root / "manifest.json").write_text(
                json.dumps({"name": "Quick Note", "version": "1.0.0", "description": "Minimal note template."}),
                encoding="utf-8",
            )
            (root / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\n{{body}}\n\\end{document}\n",
                encoding="utf-8",
            )
            tpl = TemplateLoader().load(root)
            self.assertEqual(tpl.id, "template-quick-note")
            self.assertEqual(tpl.entrypoint, "main.tex")
            self.assertEqual(tpl.assets, ["media/logo.png"])
            self.assertIsNone(tpl.preview_path)
            self.assertEqual(TemplateValidator().validate(tpl), [])

            # preview.png at template root is auto-discovered (and not staged as a LaTeX asset)
            (root / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            tpl2 = TemplateLoader().load(root)
            self.assertEqual(tpl2.preview_path, (root / "preview.png").resolve())
            self.assertEqual(tpl2.assets, ["media/logo.png"])
            self.assertEqual(TemplateValidator().validate(tpl2), [])

            # Local folder stays identified strictly by its folder name even if .git/config points at GitHub
            (root / ".git").mkdir()
            (root / ".git" / "config").write_text(
                '[remote "origin"]\n\turl = https://github.com/Litho-MD/template-quick-note.git\n',
                encoding="utf-8",
            )
            tpl3 = TemplateLoader([Path(td)]).load("template-quick-note")
            self.assertEqual(tpl3.id, "template-quick-note")
            with self.assertRaises(LithoError):
                TemplateLoader([Path(td)]).load("quick-note")
            with self.assertRaises(LithoError):
                TemplateLoader([Path(td)]).load("io.github.litho-md.template-quick-note")

            # Marketplace-downloaded folder named by registry ID uses that exact folder name as its ID
            mkt_root = Path(td) / "io.github.litho-md.template-quick-note"
            mkt_root.mkdir()
            (mkt_root / "manifest.json").write_text(
                json.dumps({"name": "Quick Note", "version": "1.0.0", "description": "Marketplace copy."}),
                encoding="utf-8",
            )
            (mkt_root / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\n{{body}}\n\\end{document}\n",
                encoding="utf-8",
            )
            tpl_mkt = TemplateLoader([Path(td)]).load("io.github.litho-md.template-quick-note")
            self.assertEqual(tpl_mkt.id, "io.github.litho-md.template-quick-note")

            # Removed `id` property in manifest.json is rejected by manifest schema and ignored by loader
            (root / "manifest.json").write_text(
                json.dumps({"id": "custom-id", "name": "Quick Note", "version": "1.0.0", "description": "Invalid."}),
                encoding="utf-8",
            )
            tpl4 = TemplateLoader().load(root)
            self.assertEqual(tpl4.id, "template-quick-note")
            self.assertTrue(any(d.code == "VAL_MANIFEST_SCHEMA" for d in TemplateValidator().validate(tpl4)))


class TestBinderAndCodegen(unittest.TestCase):
    def setUp(self) -> None:
        self.tpl = TemplateLoader([TEMPLATES_DIR]).load("template-uet-thesis")

    def test_binder_enforces_required_fields_and_shortcodes(self) -> None:
        md = (
            "---\n"
            "template: template-uet-thesis\n"
            'session: "invalid-session"\n'
            "---\n\n"
            ":::nonexistent\nHello\n:::\n\n"
            '{{callout title="WrongKind"}}\n'
        )
        doc, _ = Parser.parse_text(md)
        _, diags = TemplateBinder(self.tpl).bind(doc)
        codes = {d.code for d in diags}
        self.assertIn("BIND_MISSING_FIELD", codes)
        self.assertIn("BIND_FIELD_PATTERN", codes)
        self.assertIn("BIND_UNKNOWN_SHORTCODE", codes)
        self.assertIn("BIND_SHORTCODE_KIND", codes)

    def test_codegen_escapes_special_chars_and_blocks_js_urls(self) -> None:
        self.assertEqual(escape_latex("100% $a & b_1 #2"), r"100\% \$a \& b\_1 \#2")
        interp = Interpreter()
        md = (
            "---\n"
            "template: template-uet-thesis\n"
            'title: "Safety & Escaping 100%"\n'
            "authors:\n  - Alice\n"
            'supervisor: "Dr. Bob"\n'
            "---\n\n"
            "[Click](javascript:alert(1)) and [Safe](https://example.com) — R&D 100%.\n"
        )
        tex, _, _, _ = interp.generate_tex(md, is_text=True)
        self.assertIn(r"Safety \& Escaping 100\%", tex)
        self.assertNotIn("javascript:", tex)
        self.assertIn(r"\href{https://example.com}{Safe}", tex)
        self.assertIn(r"R\&D 100\%", tex)

    def test_generate_tex_raises_litho_error_on_schema_violation(self) -> None:
        interp = Interpreter()
        with self.assertRaises(LithoError) as ctx:
            interp.generate_tex("---\ntemplate: template-uet-thesis\n---\nMissing required fields\n", is_text=True)
        self.assertTrue(any(d.code == "BIND_MISSING_FIELD" for d in ctx.exception.diagnostics))

    def test_tier2_builtins_work_in_minimal_template_and_tier3_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "manifest.json").write_text(
                json.dumps({"name": "Minimal Article", "version": "1.0.0", "description": "Minimal article."}),
                encoding="utf-8",
            )
            (root / "main.tex").write_text(
                "\\documentclass{article}\n\\usepackage{graphicx,booktabs}\n\\begin{document}\n{{body}}\n\\end{document}\n",
                encoding="utf-8",
            )

            # Verify packages are auto-extracted from main.tex even with no schema.json
            tpl = TemplateLoader().load(root)
            self.assertEqual(tpl.schema.packages, ["graphicx", "booktabs"])
            self.assertEqual(TemplateValidator().validate(tpl), [])

            md = (
                "# Intro {#sec:intro}\n\n"
                'See {{ref id="tab:t1" kind="Table"}} and {{ref id="fig:f1" kind="Figure"}}.\n\n'
                ':::callout title="Built-in"\nFallback quote without tcolorbox.\n:::\n\n'
                ':::table caption="Simple" label="tab:t1"\n| A | B |\n| :--- | :--- |\n| 1 | 2 |\n:::\n\n'
                ':::figure src="img.png" caption="Pic" width="25%" label="fig:f1"\n:::\n\n'
                ":::pagebreak\n:::\n\n"
                ":::appendix\n# Extra\n:::\n\n"
                ":::references\n1. Ref A\n:::\n"
            )
            interp = Interpreter()
            tex, _, _, diags = interp.generate_tex(md, template_ref=root, is_text=True)
            self.assertEqual([d for d in diags if d.severity == "error"], [])
            self.assertIn(r"\label{sec:intro}", tex)
            self.assertIn(r"Table~\ref{tab:t1}", tex)
            self.assertIn(r"\begin{quote}", tex)  # Fallback callout when tcolorbox absent
            self.assertIn(r"\caption{Simple}", tex)
            self.assertIn(r"\caption{Pic}", tex)
            self.assertIn(r"\clearpage", tex)
            self.assertIn(r"\appendix", tex)
            self.assertIn(r"\section*{References}", tex)

            # Tier-3 override in schema.json wins over Tier-2 built-in callout
            (root / "schema.json").write_text(
                json.dumps(
                    {
                        "shortcodes": {
                            "callout": {
                                "params": {"title": {"default": "Note"}},
                                "latex_template": "\\begin{quote}\\textbf{[CUSTOM {{title}}]} {{body}}\\end{quote}",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            override_md = ':::callout title="Branded"\nBody\n:::\n'
            override_tex, _, _, _ = interp.generate_tex(override_md, template_ref=root, is_text=True)
            self.assertIn(r"\textbf{[CUSTOM Branded]}", override_tex)

    def test_auto_heading_slug_labels_and_deduplication(self) -> None:
        interp = Interpreter()
        md = (
            "---\n"
            "template: template-uet-thesis\n"
            'title: "Slug Test"\n'
            "authors:\n  - A\n"
            'supervisor: "S"\n'
            "---\n\n"
            "# System Design\n\n"
            "## Visual Diagrams\n\n"
            "## Summary\n\n"
            "## Summary\n\n"
            "## Custom Anchor {#sec:my-custom}\n"
        )
        tex, _, _, _ = interp.generate_tex(md, is_text=True)
        self.assertIn(r"\label{chap:system-design}", tex)
        self.assertIn(r"\label{sec:visual-diagrams}", tex)
        self.assertIn(r"\label{sec:summary}", tex)
        self.assertIn(r"\label{sec:summary-2}", tex)
        self.assertIn(r"\label{sec:my-custom}", tex)

    def test_kbd_double_bracket_shorthand(self) -> None:
        interp = Interpreter()
        md = (
            "---\ntemplate: template-modern-notes\ntitle: \"Kbd\"\n---\n\n"
            "Use [[Ctrl]], [[Ctrl+Shift+P]], and [[Alt] + [Enter]] (not `[[raw]]`).\n"
        )
        tex, _, _, diags = interp.generate_tex(md, is_text=True)
        self.assertEqual([d for d in diags if d.severity == "error"], [])
        self.assertIn(r"\kbdkey{Ctrl}", tex)
        self.assertIn(r"\kbdkey{Ctrl}\,{\ttfamily +}\,\kbdkey{Shift}\,{\ttfamily +}\,\kbdkey{P}", tex)
        self.assertIn(r"\kbdkey{Alt}\,{\ttfamily +}\,\kbdkey{Enter}", tex)
        self.assertIn(r"\inlinecode{[[raw]]}", tex)

    def test_xltabular_omits_continue_lines_and_sizes_columns_by_content(self) -> None:
        interp = Interpreter()
        md = (
            "---\ntemplate: template-uet-thesis\ntitle: \"Tbl\"\nauthors:\n  - A\nsupervisor: \"S\"\n---\n\n"
            "| ID | Description of the system component |\n"
            "| :--- | :--- |\n"
            "| A1 | Handles parsing, binding, and code generation cleanly. |\n"
        )
        tex, _, _, diags = interp.generate_tex(md, is_text=True)
        self.assertEqual([d for d in diags if d.severity == "error"], [])
        self.assertNotIn("Continued from previous page", tex)
        self.assertNotIn("Continued on next page", tex)
        self.assertNotIn(r"0.16\textwidth", tex)
        self.assertIn(r"\begin{xltabular}{\textwidth}{@{}l X@{}}", tex)

    def test_generalized_markdown_features(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "manifest.json").write_text(
                json.dumps({"name": "Gen Test", "version": "1.0.0", "description": "General features test."}),
                encoding="utf-8",
            )
            (root / "main.tex").write_text(
                "\\documentclass{scrreprt}\n"
                "\\usepackage{graphicx,tcolorbox,listings}\n"
                "% \\newcommand{\\lithocode}[1]{#1}  <-- commented out, must NOT activate\n"
                "\\begin{document}\n{{body}}\n\\end{document}\n",
                encoding="utf-8",
            )

            md = (
                "<!-- single line comment -->\n"
                "<!--\nmulti-line\ncomment\n-->\n"
                "# Chapter One {#chap:one}\n\n"
                r"Price is \$50 to \$100 and \*not italic\*, plus `<!-- keep in code -->`." "\n\n"
                "See [#chap:one], [#eq:einstein], [#fig:logo], and {{ref id=\"thm:1\" kind=\"Theorem\"}}.\n\n"
                "$$ {#eq:einstein}\nE = mc^2\n$$\n\n"
                "$$\na^2 + b^2 = c^2\n$$\n\n"
                "> [!WARNING] Watch Out\n"
                "> Always verify outputs.\n\n"
                "::::box\n"
                "Outer box.\n\n"
                ":::box\n"
                "Inner box.\n"
                ":::\n"
                "::::\n\n"
                ":::columns\n"
                ":::col width=\"40%\"\nLeft column.\n:::\n"
                ":::col width=\"55%\"\nRight column.\n:::\n"
                ":::\n\n"
                "![Logo](assets/logo.png \"Brand\"){width=60%}\n\n"
                ":::figure src=\"assets/logo.png\" caption=\"Sized\" width=\"10cm\" label=\"fig:logo\"\n:::\n\n"
                "- Step one\n\n"
                "  Continuation paragraph.\n\n"
                "  ```python\n"
                "  x = 1\n"
                "  ```\n"
            )
            interp = Interpreter()
            tex, _, _, diags = interp.generate_tex(md, template_ref=root, is_text=True)
            self.assertEqual([d for d in diags if d.severity == "error"], [])
            # scrreprt uses \chapter
            self.assertIn(r"\chapter{Chapter One}", tex)
            # Commented-out \lithocode must NOT be detected -> falls back to \texttt (with -- ligature broken)
            self.assertNotIn(r"\lithocode{", tex)
            self.assertIn(r"\texttt{<!-{}- keep in code -{}->}", tex)
            # HTML comments outside code are stripped
            self.assertNotIn("single line comment", tex)
            self.assertNotIn("multi-line", tex)
            # Backslash escapes did not become math/emphasis
            self.assertIn(r"Price is \$50 to \$100 and *not italic*", tex)
            # Shorthand & custom refs
            self.assertIn(r"Chapter~\ref{chap:one}", tex)
            self.assertIn(r"Equation~\ref{eq:einstein}", tex)
            self.assertIn(r"Figure~\ref{fig:logo}", tex)
            self.assertIn(r"Theorem~\ref{thm:1}", tex)
            # Labeled vs unlabeled display math
            self.assertIn("\\begin{equation}\n\\label{eq:einstein}\nE = mc^2\n\\end{equation}", tex)
            self.assertIn("\\[\na^2 + b^2 = c^2\n\\]", tex)
            # GitHub alert sugar
            self.assertIn(r"title={\textbf{Watch Out}}", tex)
            self.assertIn("Always verify outputs.", tex)
            # Nested variable-length colon fences
            self.assertEqual(tex.count("Outer box."), 1)
            self.assertEqual(tex.count("Inner box."), 1)
            # Columns minipage
            self.assertIn(r"\begin{minipage}[t]{0.40\textwidth}", tex)
            self.assertIn(r"\begin{minipage}[t]{0.55\textwidth}", tex)
            self.assertIn(r"\hfill", tex)
            # Image & figure widths
            self.assertIn(r"\includegraphics[width=0.60\textwidth,keepaspectratio]{\detokenize{assets/logo.png}}", tex)
            self.assertIn(r"\includegraphics[width=10cm,keepaspectratio]{\detokenize{assets/logo.png}}", tex)
            # Multi-block list item
            self.assertIn("Continuation paragraph.", tex)
            self.assertIn("x = 1", tex)

    def test_conditionals_asset_type_graphicspath_and_validation_fixes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "manifest.json").write_text(
                json.dumps({"name": "Adv", "version": "1.0.0", "description": "Advanced template test."}),
                encoding="utf-8",
            )
            (root / "schema.json").write_text(
                json.dumps(
                    {
                        "fields": {
                            "mode": {"default": "compact"},
                            "cover_img": {"type": "asset", "required": False},
                        },
                        "shortcodes": {
                            "hero": {
                                "kind": "inline",
                                "params": {"img": {"type": "asset", "required": True}},
                                "latex_template": "\\includegraphics{{{@img}}}",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            (root / "main.tex").write_text(
                "\\documentclass{memoir}\n"
                "\\usepackage{graphicx}\n"
                "\\graphicspath{{media/}{diagrams/}}\n"
                "\\begin{document}\n"
                '{{#if mode == "cover"}}COVER-{{#if cover_img}}IMG={{@cover_img}}{{/if}}{{else}}COVER-OFF{{/if}}\n'
                '{{#if mode != "draft"}}FINAL{{/if}}\n'
                "{{body}}\n\\end{document}\n",
                encoding="utf-8",
            )
            tpl = TemplateLoader().load(root)
            self.assertEqual(tpl.graphics_paths, ["media", "diagrams"])
            self.assertEqual(TemplateValidator().validate(tpl), [])

            interp = Interpreter()
            md = '---\nmode: "cover"\ncover_img: "banner.png"\n---\n\n{{hero img="pic.png"}}\n'
            tex, _, _, diags = interp.generate_tex(md, template_ref=root, is_text=True)
            self.assertEqual([d for d in diags if d.severity == "error"], [])
            self.assertIn("COVER-IMG=banner.png", tex)
            self.assertNotIn("COVER-OFF", tex)
            self.assertNotIn("{{/if}}", tex)
            self.assertIn("FINAL", tex)
            self.assertIn(r"\includegraphics{pic.png}", tex)

        # Verify unvetted package is reported once (not duplicated) & missing latex_template gives diagnostic
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "manifest.json").write_text(
                json.dumps({"name": "Bad Pkg", "version": "1.0.0", "description": "Unvetted package test."}),
                encoding="utf-8",
            )
            (root / "schema.json").write_text(
                json.dumps({"shortcodes": {"broken": {"kind": "block"}}}),
                encoding="utf-8",
            )
            (root / "main.tex").write_text(
                "\\documentclass{article}\n\\usepackage{shellesc}\n\\begin{document}\n{{body}}\n\\end{document}\n",
                encoding="utf-8",
            )
            tpl = TemplateLoader().load(root)
            diags = TemplateValidator().validate(tpl)
            unvetted = [d for d in diags if d.code == "SEC_UNVETTED_PACKAGE"]
            self.assertEqual(len(unvetted), 1)
            self.assertTrue(any(d.code == "VAL_TEMPLATE_SCHEMA" for d in diags))


class TestRemoteImageSecurity(unittest.TestCase):
    def test_remote_fetcher_enforces_policy_https_ssrf_size_and_mime(self) -> None:
        import io
        from unittest.mock import patch

        from packages.core.interpreter import RemoteImageError, fetch_remote_image

        # 1. Blocked when network_access=False (default sandbox)
        with self.assertRaises(RemoteImageError):
            fetch_remote_image("https://example.com/pic.png", SandboxPolicy())

        opt_in = SandboxPolicy(network_access=True, max_remote_image_bytes=64)

        # 2. Blocks non-HTTPS schemes
        with self.assertRaises(RemoteImageError):
            fetch_remote_image("http://example.com/pic.png", opt_in)

        # 3. Blocks SSRF to loopback / private / link-local IPs
        for bad_ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1"):
            with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", (bad_ip, 443))]):
                with self.assertRaises(RemoteImageError):
                    fetch_remote_image("https://internal.test/pic.png", opt_in)

        class _FakeResp(io.BytesIO):
            def __init__(self, data: bytes, ctype: str) -> None:
                super().__init__(data)
                self.headers = type("H", (), {"get_content_type": lambda _s: ctype})()

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        pub_dns = [(2, 1, 6, "", ("93.184.216.34", 443))]

        # 4. Rejects disallowed Content-Type (text/html)
        with (
            patch("socket.getaddrinfo", return_value=pub_dns),
            patch("urllib.request.OpenerDirector.open", return_value=_FakeResp(b"<html>bad</html>", "text/html")),
        ):
            with self.assertRaises(RemoteImageError):
                fetch_remote_image("https://example.com/page.png", opt_in)

        # 5. Rejects spoofed magic bytes (claims image/png, sends HTML)
        with (
            patch("socket.getaddrinfo", return_value=pub_dns),
            patch("urllib.request.OpenerDirector.open", return_value=_FakeResp(b"not-a-png", "image/png")),
        ):
            with self.assertRaises(RemoteImageError):
                fetch_remote_image("https://example.com/spoof.png", opt_in)

        # 6. Rejects payloads exceeding max_remote_image_bytes
        big_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
        with (
            patch("socket.getaddrinfo", return_value=pub_dns),
            patch("urllib.request.OpenerDirector.open", return_value=_FakeResp(big_png, "image/png")),
        ):
            with self.assertRaises(RemoteImageError):
                fetch_remote_image("https://example.com/huge.png", opt_in)

        # 7. Accepts valid PNG under limit (including GitHub application/octet-stream)
        small_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        with (
            patch("socket.getaddrinfo", return_value=pub_dns),
            patch(
                "urllib.request.OpenerDirector.open",
                return_value=_FakeResp(small_png, "application/octet-stream"),
            ),
        ):
            rel, raw = fetch_remote_image("https://github.com/user/repo/blob/main/a.png?raw=true", opt_in)
            self.assertTrue(rel.startswith("_remote/") and rel.endswith(".png"))
            self.assertEqual(raw, small_png)


if __name__ == "__main__":
    unittest.main()
