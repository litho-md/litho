"""Shared Litho Interpreter pipeline facade (INT-01) used by CLI, API, MCP, Web App, and Editor."""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .ast import ASTNode, DefItem, Document, Image, ShortcodeNode, Table
from .binder import BoundDocument, TemplateBinder
from .builtins import resolve_shortcode
from .codegen import LatexGenerator
from .diagnostics import Diagnostic, LithoError
from .loader import Template, TemplateLoader
from .metadata import MetadataEmbedder, PdfMetadata
from .parser import Parser
from .validator import TemplateValidator


def _import_worker():
    """Import litho_worker whether installed via pip/uv or run directly from repo checkout."""
    try:
        import litho_worker

        return litho_worker
    except ImportError:
        worker_root = Path(__file__).resolve().parents[1] / "build-worker"
        spec = importlib.util.spec_from_file_location(
            "litho_worker",
            worker_root / "__init__.py",
            submodule_search_locations=[str(worker_root)],
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load build-worker from {worker_root}")
        module = importlib.util.module_from_spec(spec)
        sys.modules["litho_worker"] = module
        spec.loader.exec_module(module)
        return module


_worker = _import_worker()
CompileError = _worker.CompileError
RemoteImageError = _worker.RemoteImageError
SandboxPolicy = _worker.SandboxPolicy
SandboxedCompiler = _worker.SandboxedCompiler
fetch_remote_image = _worker.fetch_remote_image


def _default_template_search_paths() -> list[Path]:
    paths: list[Path] = []
    if env_dir := os.environ.get("LITHO_TEMPLATES_DIR"):
        paths.append(Path(env_dir).expanduser())
    repo_root = Path(__file__).resolve().parents[3]
    for candidate in (
        Path.cwd() / "templates",
        Path.home() / ".litho" / "templates",
        repo_root.parent / "templates",
        repo_root / "templates",
    ):
        if candidate not in paths:
            paths.append(candidate)
    return paths


@dataclass
class PipelineConfig:
    template_search_paths: list[Path] = field(default_factory=_default_template_search_paths)
    sandbox_policy: SandboxPolicy = field(default_factory=SandboxPolicy)
    engine: Literal["auto", "tectonic", "xelatex", "lualatex", "pdflatex"] = "auto"
    schema_dir: Path | None = None


@dataclass(frozen=True)
class BuildResult:
    pdf_bytes: bytes
    tex_source: str
    template_id: str
    template_version: str
    engine_used: str
    duration_sec: float
    diagnostics: list[Diagnostic] = field(default_factory=list)


def _collect_doc_assets(bound: BoundDocument) -> list[str]:
    """Collect every document-referenced image/asset from frontmatter, Images, and asset-typed shortcodes."""
    out: list[str] = []
    template = bound.template

    for fname, fdef in template.schema.fields.items():
        if fdef.type == "asset":
            val = bound.resolved_fields.get(fname)
            if isinstance(val, str) and val:
                out.append(val)

    def walk(node: ASTNode) -> None:
        if isinstance(node, Image) and node.url:
            out.append(node.url)
        elif isinstance(node, ShortcodeNode):
            sc_def = resolve_shortcode(template, node.name)
            if sc_def is not None:
                for pname, pdef in sc_def.params.items():
                    if pdef.type == "asset":
                        val = node.args.get(pname)
                        if isinstance(val, str) and val:
                            out.append(val)
            elif isinstance(node.args.get("src"), str) and node.args["src"]:
                out.append(node.args["src"])
        for child in node.children:
            walk(child)
        if isinstance(node, DefItem):
            for inline in node.term:
                walk(inline)
            for def_inlines in node.definitions:
                for inline in def_inlines:
                    walk(inline)
        if isinstance(node, Table):
            for cell in node.headers:
                for inline in cell:
                    walk(inline)
            for row in node.rows:
                for cell in row:
                    for inline in cell:
                        walk(inline)

    walk(bound.document)
    for fn_inlines in bound.document.footnotes.values():
        for inline in fn_inlines:
            walk(inline)
    return out


class Interpreter:
    """Single conversion entrypoint shared across all 5 Litho delivery channels (FR-51, FR-52)."""

    def __init__(self, config: PipelineConfig | None = None) -> None:
        self.config = config or PipelineConfig()
        self.loader = TemplateLoader(self.config.template_search_paths)
        self.validator = TemplateValidator(self.config.schema_dir)
        self.codegen = LatexGenerator()
        self.compiler = SandboxedCompiler(policy=self.config.sandbox_policy, engine=self.config.engine)
        self.metadata = MetadataEmbedder()

    def parse(self, source_text: str) -> tuple[Document, list[Diagnostic]]:
        return Parser.parse_text(source_text)

    def validate_template(self, template_ref: str | Path) -> list[Diagnostic]:
        template = self.loader.load(template_ref)
        return self.validator.validate(template)

    def _read_source(self, md_input: Path | str, is_text: bool) -> str:
        if is_text:
            return str(md_input)
        path = Path(md_input)
        if not path.is_file():
            raise LithoError(
                f"Markdown file not found: {path}",
                [Diagnostic("error", "IO_NOT_FOUND", f"File not found: {path}", source=str(path))],
            )
        return path.read_text(encoding="utf-8")

    def _resolve_template(self, doc: Document, template_ref: str | Path | None) -> Template:
        ref = template_ref or doc.frontmatter.get("template")
        if not ref:
            raise LithoError(
                "No template specified (pass template_ref or set 'template:' in frontmatter).",
                [Diagnostic("error", "BIND_NO_TEMPLATE", "Missing template identifier.")],
            )
        return self.loader.load(ref)

    def validate(
        self,
        md_input: Path | str,
        template_ref: str | Path | None = None,
        *,
        is_text: bool = False,
    ) -> list[Diagnostic]:
        source_text = self._read_source(md_input, is_text)
        doc, diags = self.parse(source_text)
        if any(d.severity == "error" for d in diags):
            return diags

        template = self._resolve_template(doc, template_ref)
        tpl_diags = self.validator.validate(template)
        diags.extend(tpl_diags)
        if any(d.severity == "error" for d in tpl_diags):
            return diags

        _, bind_diags = TemplateBinder(template).bind(doc)
        diags.extend(bind_diags)
        return diags

    def _prepare_bound(
        self,
        md_input: Path | str,
        template_ref: str | Path | None = None,
        *,
        is_text: bool = False,
    ):
        source_text = self._read_source(md_input, is_text)
        doc, diags = self.parse(source_text)
        if any(d.severity == "error" for d in diags):
            raise LithoError("Markdown parsing failed.", diags)

        template = self._resolve_template(doc, template_ref)
        tpl_diags = self.validator.validate(template)
        diags.extend(tpl_diags)
        if any(d.severity == "error" for d in tpl_diags):
            raise LithoError(f"Template '{template.id}' failed validation.", diags)

        bound, bind_diags = TemplateBinder(template).bind(doc)
        diags.extend(bind_diags)
        if any(d.severity == "error" for d in bind_diags):
            raise LithoError(f"Document failed schema binding for template '{template.id}'.", diags)

        return bound, template, source_text, diags

    def generate_tex(
        self,
        md_input: Path | str,
        template_ref: str | Path | None = None,
        *,
        is_text: bool = False,
        asset_map: dict[str, str] | None = None,
    ) -> tuple[str, Template, str, list[Diagnostic]]:
        bound, template, source_text, diags = self._prepare_bound(
            md_input, template_ref, is_text=is_text
        )
        tex_source = self.codegen.generate(bound, asset_map=asset_map)
        return tex_source, template, source_text, diags

    def build(
        self,
        md_input: Path | str,
        template_ref: str | Path | None = None,
        *,
        output_path: Path | None = None,
        is_text: bool = False,
    ) -> BuildResult:
        bound, template, source_text, diags = self._prepare_bound(
            md_input, template_ref, is_text=is_text
        )

        doc_dir = None if is_text else Path(md_input).resolve().parent
        all_assets = _collect_doc_assets(bound)

        local_assets: list[str] = []
        asset_map: dict[str, str] = {}
        extra_files: dict[str, bytes] = {}
        seen_remote: set[str] = set()

        for ref in all_assets:
            if ref.startswith(("http://", "https://")):
                if ref in seen_remote:
                    continue
                seen_remote.add(ref)
                if not self.config.sandbox_policy.network_access:
                    diags.append(
                        Diagnostic(
                            severity="warning",
                            code="IMG_REMOTE_DISABLED",
                            message=f"Skipped remote image (sandbox network_access=False): {ref}",
                        )
                    )
                    continue
                try:
                    rel_path, img_bytes = fetch_remote_image(ref, self.config.sandbox_policy)
                    asset_map[ref] = rel_path
                    extra_files[rel_path] = img_bytes
                except RemoteImageError as exc:
                    diags.append(
                        Diagnostic(
                            severity="warning",
                            code="IMG_REMOTE_FAILED",
                            message=f"Could not download remote image '{ref}': {exc}",
                        )
                    )
            else:
                local_assets.append(ref)

        tex_source = self.codegen.generate(bound, asset_map=asset_map)

        try:
            compiled = self.compiler.compile(
                tex_source,
                template_root=template.root,
                assets=template.manifest.assets,
                document_dir=doc_dir,
                document_assets=local_assets,
                graphics_paths=template.graphics_paths,
                extra_files=extra_files or None,
            )
        except CompileError as exc:
            diags.append(
                Diagnostic(
                    severity="error",
                    code="COMPILE_TEX_ERROR",
                    message=str(exc),
                    line=exc.line,
                    source="document.tex",
                )
            )
            raise LithoError(f"TeX compilation failed: {exc}", diags) from exc

        pdf_with_meta = self.metadata.embed(
            compiled.pdf_bytes,
            PdfMetadata(
                markdown_source=source_text,
                template_id=template.id,
                template_version=template.version,
            ),
        )

        if output_path is not None:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp_out = out.with_suffix(out.suffix + ".tmp")
            tmp_out.write_bytes(pdf_with_meta)
            tmp_out.replace(out)

        return BuildResult(
            pdf_bytes=pdf_with_meta,
            tex_source=tex_source,
            template_id=template.id,
            template_version=template.version,
            engine_used=compiled.engine_used,
            duration_sec=compiled.duration_sec,
            diagnostics=diags,
        )

    def extract_source(self, pdf_input: Path | bytes) -> PdfMetadata:
        if isinstance(pdf_input, (bytes, bytearray)):
            raw = bytes(pdf_input)
        else:
            path = Path(pdf_input)
            if not path.is_file():
                raise LithoError(
                    f"PDF file not found: {path}",
                    [Diagnostic("error", "IO_NOT_FOUND", f"File not found: {path}", source=str(path))],
                )
            raw = path.read_bytes()
        return self.metadata.extract(raw)
