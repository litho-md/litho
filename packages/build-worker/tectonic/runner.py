"""Sandboxed Tectonic / XeLaTeX compilation runner (FR-05 / INT-02 / SEC-01)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..sandbox import SandboxPolicy

EngineChoice = Literal["auto", "tectonic", "xelatex", "lualatex", "pdflatex"]

_TEX_ERR_RE = re.compile(r"^!\s+(.+)$", re.MULTILINE)
_TEX_LINE_RE = re.compile(r"^l\.(\d+)\s*(.*)$", re.MULTILINE)
_TEXLIVE_FMT_ENGINE = {
    "xelatex": ("xetex", "xelatex.fmt"),
    "lualatex": ("luahbtex", "lualatex.fmt"),
    "pdflatex": ("pdftex", "pdflatex.fmt"),
}


def _has_texlive_format(engine_name: str) -> bool:
    kpse = shutil.which("kpsewhich")
    if not kpse or engine_name not in _TEXLIVE_FMT_ENGINE:
        return True
    k_eng, fmt = _TEXLIVE_FMT_ENGINE[engine_name]
    res = subprocess.run([kpse, f"-engine={k_eng}", fmt], capture_output=True, text=True, check=False)
    return res.returncode == 0 and bool(res.stdout.strip())


@dataclass(frozen=True)
class CompileResult:
    pdf_bytes: bytes
    engine_used: str
    duration_sec: float
    log: str


class CompileError(Exception):
    """Raised when TeX compilation fails, carrying parsed error details."""

    def __init__(self, message: str, log: str = "", line: int = 1) -> None:
        super().__init__(message)
        self.log = log
        self.line = line


def parse_tex_error(log: str) -> tuple[str, int]:
    """Extract the first structured LaTeX error message and line number from engine output."""
    msg_match = _TEX_ERR_RE.search(log)
    line_match = _TEX_LINE_RE.search(log)
    message = msg_match.group(1).strip() if msg_match else "LaTeX compilation failed."
    line_no = int(line_match.group(1)) if line_match else 1
    return message, line_no


_IMG_EXTENSIONS = ("", ".png", ".pdf", ".jpg", ".jpeg", ".eps")
_DEFAULT_GRAPHICS_DIRS = ("images", "figures", "Figures", "assets", "img")


def _stage_doc_asset(
    doc_root: Path,
    rel: str,
    tmp: Path,
    graphics_paths: list[str] | None = None,
) -> None:
    """Safely copy a referenced relative asset from doc_root or configured graphics directories."""
    if not rel or rel.startswith(("/", "http://", "https://", "mailto:")):
        return
    bases: list[Path] = [doc_root]
    for gdir in [*(graphics_paths or []), *_DEFAULT_GRAPHICS_DIRS]:
        cand = doc_root / gdir
        if cand not in bases:
            bases.append(cand)
    for base in bases:
        for ext in _IMG_EXTENSIONS:
            candidate_rel = f"{rel}{ext}"
            src = (base / candidate_rel).resolve()
            try:
                src.relative_to(doc_root)
            except ValueError:
                continue
            if src.is_file():
                dst_rel = src.relative_to(doc_root)
                dst = tmp / dst_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                return


class SandboxedCompiler:
    """Compiles generated .tex into PDF inside an isolated temporary workspace."""

    def __init__(self, policy: SandboxPolicy | None = None, engine: EngineChoice = "auto") -> None:
        self.policy = policy or SandboxPolicy()
        self.engine = engine

    def resolve_engine(self) -> tuple[str, str]:
        if self.engine != "auto":
            binary = shutil.which(self.engine)
            if not binary:
                raise CompileError(f"Requested TeX engine '{self.engine}' not found on PATH.")
            return self.engine, binary

        if tectonic := shutil.which("tectonic"):
            return "tectonic", tectonic

        for candidate in ("xelatex", "pdflatex", "lualatex"):
            binary = shutil.which(candidate)
            if binary and _has_texlive_format(candidate):
                return candidate, binary

        raise CompileError("No working TeX engine found (install 'tectonic', 'lualatex', 'xelatex', or 'pdflatex').")

    def compile(
        self,
        tex_source: str,
        template_root: Path | None = None,
        assets: list[str] | None = None,
        document_dir: Path | None = None,
        document_assets: list[str] | None = None,
        graphics_paths: list[str] | None = None,
        extra_files: dict[str, bytes] | None = None,
    ) -> CompileResult:
        engine_name, binary = self.resolve_engine()
        t0 = time.monotonic()

        with tempfile.TemporaryDirectory(prefix="litho-build-") as tmp_str:
            tmp = Path(tmp_str)

            # Copy only explicitly declared package assets into the isolated build dir
            if template_root and assets:
                root_resolved = template_root.resolve()
                for rel in assets:
                    src = (root_resolved / rel).resolve()
                    src.relative_to(root_resolved)
                    if src.is_file():
                        dst = tmp / rel
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst)

            # Safely copy document-local referenced images into the isolated build dir
            if document_dir and document_assets:
                doc_root = document_dir.resolve()
                for rel in document_assets:
                    _stage_doc_asset(doc_root, rel, tmp, graphics_paths=graphics_paths)

            # Stage verified in-memory files (e.g. opt-in downloaded HTTPS images) strictly inside tmp
            if extra_files:
                tmp_resolved = tmp.resolve()
                for rel, raw_bytes in extra_files.items():
                    dst = (tmp_resolved / rel).resolve()
                    dst.relative_to(tmp_resolved)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(raw_bytes)

            tex_path = tmp / "document.tex"
            tex_path.write_text(tex_source, encoding="utf-8")

            # Minimal environment: prevent TEXINPUTS/openout_any overrides
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(tmp),
                "TMPDIR": str(tmp),
                "openout_any": "p",
                "openin_any": "p",
            }

            if engine_name == "tectonic":
                cmd = [binary, "--outdir", str(tmp), "--keep-logs"]
                if not self.policy.network_access:
                    cmd.append("--only-cached")
                cmd.append(str(tex_path))
                max_runs = 1  # Tectonic handles multi-pass internally
            else:
                cmd = [
                    binary,
                    "-no-shell-escape",
                    "-interaction=nonstopmode",
                    "-halt-on-error",
                    f"-output-directory={tmp}",
                    str(tex_path),
                ]
                needs_multipass = any(
                    tok in tex_source
                    for tok in ("\\tableofcontents", "\\listoffigures", "\\listoftables", "\\ref{", "xltabular")
                )
                max_runs = 3 if needs_multipass else 1

            combined_log = ""
            for run_idx in range(max_runs):
                try:
                    proc = subprocess.run(
                        cmd,
                        cwd=str(tmp),
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=self.policy.timeout_sec,
                        check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise CompileError(
                        f"Compilation timed out after {self.policy.timeout_sec}s.",
                        log=str(exc),
                    ) from exc

                combined_log = f"{proc.stdout}\n{proc.stderr}".strip()
                if proc.returncode != 0:
                    msg, err_line = parse_tex_error(combined_log)
                    raise CompileError(msg, log=combined_log, line=err_line)

                # Stop early after pass 2 once TeX no longer asks for another pass
                if run_idx >= 1 and "Rerun to get" not in combined_log and "Table widths have changed" not in combined_log:
                    break

            pdf_path = tmp / "document.pdf"
            if not pdf_path.is_file():
                raise CompileError("Engine exited cleanly but did not produce document.pdf.", log=combined_log)

            pdf_bytes = pdf_path.read_bytes()
            if len(pdf_bytes) > self.policy.max_output_bytes:
                raise CompileError(
                    f"Compiled PDF exceeds max output limit ({self.policy.max_output_bytes} bytes)."
                )

            return CompileResult(
                pdf_bytes=pdf_bytes,
                engine_used=engine_name,
                duration_sec=round(time.monotonic() - t0, 3),
                log=combined_log,
            )
