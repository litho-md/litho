"""End-to-end compilation and byte-for-byte PDF XMP metadata round-trip tests (FR-05..08, FR-12, NFR-05)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LITHO_ROOT = Path(__file__).resolve().parents[2]
if str(LITHO_ROOT) not in sys.path:
    sys.path.insert(0, str(LITHO_ROOT))

from packages.core import Interpreter, LithoError, MetadataEmbedder, PdfMetadata  # noqa: E402

SAMPLE_MD = LITHO_ROOT.parent / "templates" / "template-uet-thesis" / "examples" / "sample.md"


class TestEndToEndBuildAndRoundTrip(unittest.TestCase):
    def test_full_build_qpdf_valid_and_byte_for_byte_restore(self) -> None:
        interp = Interpreter()
        original_md = SAMPLE_MD.read_text(encoding="utf-8")

        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "uet-sample.pdf"
            result = interp.build(SAMPLE_MD, output_path=out_pdf)

            self.assertTrue(out_pdf.is_file())
            self.assertTrue(result.pdf_bytes.startswith(b"%PDF-"))
            self.assertEqual(result.template_id, "template-uet-thesis")
            self.assertEqual(result.template_version, "1.0.0")
            self.assertLess(result.duration_sec, 10.0)

            # 1. Verify byte-for-byte exact Markdown restoration
            restored = interp.extract_source(out_pdf)
            self.assertEqual(restored.markdown_source, original_md)
            self.assertEqual(restored.template_id, "template-uet-thesis")
            self.assertEqual(restored.template_version, "1.0.0")

            # 2. Verify generated PDF passes strict structural check with qpdf
            if shutil.which("qpdf"):
                chk = subprocess.run(["qpdf", "--check", str(out_pdf)], capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, msg=f"qpdf --check failed:\n{chk.stdout}\n{chk.stderr}")

            # 3. Verify XMP metadata stream is visible to standard pdfinfo -meta
            if shutil.which("pdfinfo"):
                info = subprocess.run(["pdfinfo", "-meta", str(out_pdf)], capture_output=True, text=True)
                self.assertEqual(info.returncode, 0)
                self.assertIn("litho:templateId", info.stdout)
                self.assertIn("template-uet-thesis", info.stdout)

            # 4. Verify rendered text includes TOC/LOF/LOT, tables, appendices, References, and resolved refs (no '??')
            if shutil.which("pdftotext"):
                txt = subprocess.run(["pdftotext", str(out_pdf), "-"], capture_output=True, text=True).stdout
                self.assertIn("Contents", txt)
                self.assertIn("List of Figures", txt)
                self.assertIn("List of Tables", txt)
                self.assertIn("Table 1.1", txt)
                self.assertIn("Table 2.1", txt)
                self.assertIn("Appendix A", txt)
                self.assertIn("Appendix B", txt)
                self.assertIn("References", txt)
                self.assertNotIn("??", txt)

    def test_document_local_diagram_staging_and_multipage_table(self) -> None:
        interp = Interpreter()
        fig_src = LITHO_ROOT.parent / "uet-fyp-docs" / "design-document" / "Figures" / "system-context.png"
        if not fig_src.is_file():
            self.skipTest("system-context.png fixture not present")

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / "Figures").mkdir()
            shutil.copy2(fig_src, work / "Figures" / "system-context.png")

            rows = "\n".join(f"| FR-{i:02d} | Requirement description number {i} for UET thesis verification. | Must |" for i in range(1, 36))
            md_path = work / "thesis.md"
            md_path.write_text(
                "---\n"
                "template: template-uet-thesis\n"
                'title: "Full UET Thesis Parity Test"\n'
                "authors:\n"
                '  - name: "Abdul Rahman"\n'
                '    reg: "2023-CS-725"\n'
                'supervisor: "Waleed Tariq"\n'
                'abstract: "This thesis proves full Markdown parity with uet_thesis.tex."\n'
                "---\n\n"
                "# Architecture {#chap:arch}\n\n"
                'See {{ref id="fig:ctx" kind="Figure"}} and {{ref id="tab:reqs" kind="Table"}}.\n\n'
                ':::diagram src="system-context" caption="System Context" label="fig:ctx"\n:::\n\n'
                ':::table caption="Functional requirements" label="tab:reqs" cols="0.14 X 0.14"\n'
                "| ID | Requirement | Priority |\n"
                "| :--- | :--- | :--- |\n"
                f"{rows}\n"
                ":::\n",
                encoding="utf-8",
            )
            out_pdf = work / "thesis.pdf"
            res = interp.build(md_path, output_path=out_pdf)
            self.assertTrue(out_pdf.is_file())
            self.assertEqual(interp.extract_source(out_pdf).markdown_source, md_path.read_text(encoding="utf-8"))
            if shutil.which("pdftotext"):
                txt = subprocess.run(["pdftotext", str(out_pdf), "-"], capture_output=True, text=True).stdout
                self.assertNotIn("Continued from previous page", txt)
                self.assertNotIn("Continued on next page", txt)
                self.assertIn("FR-01", txt)
                self.assertIn("FR-35", txt)
                self.assertIn("Figure 1.1", txt)
                self.assertIn("Table 1.1", txt)
                self.assertNotIn("??", txt)

    def test_roundtrip_preserves_unicode_crlf_and_detects_tampering(self) -> None:
        interp = Interpreter()
        tricky_md = (
            "---\r\n"
            "template: template-uet-thesis\r\n"
            'title: "Unicode & CRLF Test"\r\n'
            "authors:\r\n  - \"Test Author\"\r\n"
            'supervisor: "Dr. X"\r\n'
            "---\r\n\r\n"
            "# Section\r\n\r\n"
            "Preserves exact CRLF, tabs\there, and symbols: alpha, beta, 100%.\r\n"
        )
        res = interp.build(tricky_md, is_text=True)
        restored = interp.extract_source(res.pdf_bytes)
        self.assertEqual(restored.markdown_source, tricky_md)

        # Tamper with embedded SHA-256 -> must fail verification
        tampered = res.pdf_bytes.replace(
            restored.source_sha256.encode("ascii"),
            b"0" * 64,
        )
        with self.assertRaises(LithoError) as ctx:
            interp.extract_source(tampered)
        self.assertEqual(ctx.exception.diagnostics[0].code, "META_CHECKSUM_MISMATCH")

    def test_extract_rejects_non_litho_pdf(self) -> None:
        fake_pdf = b"%PDF-1.5\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
        with self.assertRaises(LithoError) as ctx:
            MetadataEmbedder().extract(fake_pdf)
        self.assertEqual(ctx.exception.diagnostics[0].code, "META_NOT_FOUND")

    def test_default_assignment_and_notes_templates_end_to_end(self) -> None:
        interp = Interpreter()
        templates_root = LITHO_ROOT.parent / "templates"

        for tpl_id, expected_snippets in [
            (
                "template-default",
                ["Project Overview", "Core Pipeline Stages", "Lexer & Parser"],
            ),
            (
                "template-uni-assignment",
                ["Submitted By", "Submitted To", "CS-301", "Question 1", "Scheduling Comparison Table", "Context Switch"],
            ),
            (
                "template-notes",
                ["Compiler Design", "Litho 3-Tier Markdown", "NOTE", "TIP", "WARNING", "--shell-escape", "all for now"],
            ),
        ]:
            self.assertEqual(interp.validate_template(tpl_id), [])
            sample = templates_root / tpl_id / "examples" / "sample.md"
            original_md = sample.read_text(encoding="utf-8")

            with tempfile.TemporaryDirectory() as td:
                out_pdf = Path(td) / f"{tpl_id}.pdf"
                res = interp.build(sample, output_path=out_pdf)
                self.assertEqual(res.template_id, tpl_id)
                self.assertEqual(interp.extract_source(out_pdf).markdown_source, original_md)
                if shutil.which("qpdf"):
                    chk = subprocess.run(["qpdf", "--check", str(out_pdf)], capture_output=True, text=True)
                    self.assertEqual(chk.returncode, 0, msg=f"qpdf failed for {tpl_id}:\n{chk.stdout}\n{chk.stderr}")
                if shutil.which("pdftotext"):
                    txt = subprocess.run(["pdftotext", str(out_pdf), "-"], capture_output=True, text=True).stdout
                    for snippet in expected_snippets:
                        self.assertIn(snippet, txt, msg=f"Missing {snippet!r} in {tpl_id} PDF")

    def test_remote_image_offline_fallback_and_opt_in_download_e2e(self) -> None:
        from unittest.mock import patch

        from packages.core import PipelineConfig, SandboxPolicy

        url = "https://github.com/abdxdev/markdown-latex-pdf-builder/blob/main/test/image.jpg?raw=true"
        md = (
            "---\n"
            "template: template-notes\n"
            'title: "Remote Image Test"\n'
            "---\n\n"
            f'![Remote Sample]({url} "Fetched From GitHub")\n'
        )

        # 1. Default offline policy: compiles cleanly with link fallback + IMG_REMOTE_DISABLED warning
        offline = Interpreter()
        res_off = offline.build(md, is_text=True)
        self.assertTrue(any(d.code == "IMG_REMOTE_DISABLED" for d in res_off.diagnostics))
        self.assertIn("[Remote Image: Fetched From GitHub]", res_off.tex_source)
        self.assertEqual(offline.extract_source(res_off.pdf_bytes).markdown_source, md)

        # 2. Opt-in network_access=True: downloads image, embeds into PDF, preserves original URL in XMP
        logo_bytes = (
            LITHO_ROOT.parent / "templates" / "template-uet-thesis" / "assets" / "uet_logo.pdf"
        ).read_bytes()
        online = Interpreter(PipelineConfig(sandbox_policy=SandboxPolicy(network_access=True)))
        with patch("packages.core.interpreter.fetch_remote_image", return_value=("_remote/testimg.pdf", logo_bytes)):
            res_on = online.build(md, is_text=True)

        self.assertEqual([d for d in res_on.diagnostics if d.code.startswith("IMG_REMOTE")], [])
        self.assertIn("_remote/testimg.pdf", res_on.tex_source)
        self.assertIn(r"\caption{Fetched From GitHub}", res_on.tex_source)
        self.assertEqual(online.extract_source(res_on.pdf_bytes).markdown_source, md)


if __name__ == "__main__":
    unittest.main()
