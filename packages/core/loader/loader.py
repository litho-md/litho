"""Template package domain models and safe filesystem loader."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..diagnostics import Diagnostic, LithoError

_USEPACKAGE_RE = re.compile(r"\\usepackage(?:\[[^\]]*\])?\{([^}]+)\}")
_GRAPHICSPATH_RE = re.compile(r"\\graphicspath\{((?:\{[^{}]+\})+)\}")
_BRACE_DIR_RE = re.compile(r"\{([^{}]+)\}")
_GH_ORIGIN_RE = re.compile(
    r'\[remote\s+"origin"\][^\[]*?url\s*=\s*'
    r"(?:https?://github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?\s*$",
    re.MULTILINE,
)


def derive_template_id(root: Path) -> str:
    """Derive reverse-DNS template ID (`io.github.<owner>.<repo>`) from .git/config or folder name."""
    git_cfg = root / ".git" / "config"
    if git_cfg.is_file():
        try:
            text = git_cfg.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        if m := _GH_ORIGIN_RE.search(text):
            return f"io.github.{m.group(1).lower()}.{m.group(2).lower()}"
    name = root.name
    if name.startswith("io.github."):
        return name.lower()
    return name.removeprefix("template-")


@dataclass(frozen=True)
class FieldDef:
    name: str
    type: str = "string"
    required: bool = False
    default: Any = None
    enum: list[Any] | None = None
    pattern: str | None = None
    description: str = ""
    item_template: str | None = None
    separator: str | None = None


@dataclass(frozen=True)
class ShortcodeDef:
    name: str
    kind: Literal["block", "inline"]
    latex_template: str
    params: dict[str, FieldDef] = field(default_factory=dict)
    description: str = ""


@dataclass(frozen=True)
class TemplateSchema:
    fields: dict[str, FieldDef] = field(default_factory=dict)
    shortcodes: dict[str, ShortcodeDef] = field(default_factory=dict)
    packages: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TemplateManifest:
    name: str
    version: str
    description: str = ""
    schema_path: str = "schema.json"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Template:
    root: Path
    manifest: TemplateManifest
    schema: TemplateSchema
    entrypoint_source: str
    id: str = ""
    entrypoint: str = "template/main.tex"
    assets: list[str] = field(default_factory=list)
    preview_path: Path | None = None
    graphics_paths: list[str] = field(default_factory=list)

    @property
    def version(self) -> str:
        return self.manifest.version


def _resolve_inside(root: Path, rel_path: str, label: str) -> Path:
    root_resolved = root.resolve()
    target = (root_resolved / rel_path).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise LithoError(
            f"Path traversal blocked for {label}: {rel_path!r}",
            [Diagnostic("error", "LOAD_PATH_TRAVERSAL", f"{label} escapes template root: {rel_path}")],
        ) from exc
    return target


def _infer_type(cfg: dict[str, Any]) -> str:
    if "type" in cfg:
        return cfg["type"]
    default = cfg.get("default")
    if isinstance(default, bool):
        return "boolean"
    if isinstance(default, (int, float)):
        return "number"
    if isinstance(default, list):
        return "array"
    if isinstance(default, dict):
        return "object"
    return "string"


def _parse_field_defs(raw_fields: dict[str, Any]) -> dict[str, FieldDef]:
    out: dict[str, FieldDef] = {}
    for name, cfg in raw_fields.items():
        out[name] = FieldDef(
            name=name,
            type=_infer_type(cfg),
            required=bool(cfg.get("required", False)),
            default=cfg.get("default"),
            enum=cfg.get("enum"),
            pattern=cfg.get("pattern"),
            description=cfg.get("description", ""),
            item_template=cfg.get("item_template"),
            separator=cfg.get("separator"),
        )
    return out


def _extract_tex_packages(tex_source: str) -> list[str]:
    """Extract unique \\usepackage{...} names from a LaTeX source (ignoring comments)."""
    pkgs: list[str] = []
    seen: set[str] = set()
    for line in tex_source.splitlines():
        code_part = re.split(r"(?<!\\)%", line, maxsplit=1)[0]
        for m in _USEPACKAGE_RE.finditer(code_part):
            for pkg in (p.strip() for p in m.group(1).split(",") if p.strip()):
                if pkg not in seen:
                    seen.add(pkg)
                    pkgs.append(pkg)
    return pkgs


def _extract_graphics_paths(tex_source: str) -> list[str]:
    """Extract directory names declared in \\graphicspath{{dir1/}{dir2/}}."""
    dirs: list[str] = []
    seen: set[str] = set()
    for line in tex_source.splitlines():
        code_part = re.split(r"(?<!\\)%", line, maxsplit=1)[0]
        for m in _GRAPHICSPATH_RE.finditer(code_part):
            for dm in _BRACE_DIR_RE.finditer(m.group(1)):
                d = dm.group(1).strip().strip("/")
                if d and d not in seen and ".." not in d and not d.startswith("/"):
                    seen.add(d)
                    dirs.append(d)
    return dirs


_META_FILES = {"manifest.json", "preview.png"}
_META_PREFIXES = ("readme", "license", "copying", "changelog", "contributing")


def _discover_template_assets(root: Path, entrypoint: str, schema_rel: str) -> list[str]:
    """Auto-discover bundled template files from any directory without hardcoding folder names."""
    skip = {entrypoint, schema_rel, *_META_FILES}
    out: list[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        parts = rel.parts
        if any(part.startswith(".") for part in parts):
            continue
        if parts[0].lower() == "examples":
            continue
        rel_posix = rel.as_posix()
        if rel_posix in skip or p.suffix.lower() == ".md":
            continue
        if len(parts) == 1 and p.name.lower().startswith(_META_PREFIXES):
            continue
        out.append(rel_posix)
    return out


class TemplateLoader:
    """Loads declarative template packages from a path or search directories."""

    def __init__(self, search_paths: list[Path] | None = None) -> None:
        self.search_paths = [Path(p) for p in (search_paths or [])]

    def resolve_root(self, template_ref: str | Path) -> Path:
        direct = Path(template_ref)
        if direct.is_dir() and (direct / "manifest.json").is_file():
            return direct.resolve()

        ref_str = str(template_ref)
        ref_low = ref_str.lower()
        repo_hint = ref_low.split(".", 3)[3] if ref_low.startswith("io.github.") and ref_low.count(".") >= 3 else ""
        for base in self.search_paths:
            if not base.is_dir():
                continue
            candidates = [base / ref_str, base / f"template-{ref_str}"]
            if repo_hint:
                candidates.extend([base / repo_hint, base / f"template-{repo_hint}"])
            for candidate in candidates:
                if candidate.is_dir() and (candidate / "manifest.json").is_file():
                    return candidate.resolve()
            for manifest_file in base.glob("*/manifest.json"):
                tpl_dir = manifest_file.parent.resolve()
                derived = derive_template_id(tpl_dir).lower()
                if ref_low in {derived, tpl_dir.name.lower(), tpl_dir.name.lower().removeprefix("template-")}:
                    return tpl_dir

        raise LithoError(
            f"Template not found: {template_ref}",
            [Diagnostic("error", "LOAD_NOT_FOUND", f"Could not resolve template '{template_ref}'.")],
        )

    def load(self, template_ref: str | Path) -> Template:
        root = self.resolve_root(template_ref)
        manifest_path = root / "manifest.json"
        try:
            m_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LithoError(
                f"Failed to read manifest.json: {exc}",
                [Diagnostic("error", "LOAD_MANIFEST", str(exc), source=str(manifest_path))],
            ) from exc

        preview_candidate = root / "preview.png"
        preview_path = (
            _resolve_inside(root, "preview.png", "preview")
            if preview_candidate.exists() and preview_candidate.is_file()
            else None
        )

        if (root / "template" / "main.tex").is_file():
            entrypoint = "template/main.tex"
        elif (root / "main.tex").is_file():
            entrypoint = "main.tex"
        else:
            entrypoint = "template/main.tex"

        explicit_schema = "schema" in m_raw
        schema_rel = m_raw.get("schema", "schema.json")
        assets = _discover_template_assets(root, entrypoint, schema_rel)

        manifest = TemplateManifest(
            name=m_raw.get("name", ""),
            version=m_raw.get("version", ""),
            description=m_raw.get("description", ""),
            schema_path=schema_rel,
            raw=m_raw,
        )

        entry_file = _resolve_inside(root, entrypoint, "entrypoint")
        if not entry_file.is_file():
            raise LithoError(
                f"Missing template entrypoint: {entrypoint}",
                [Diagnostic("error", "LOAD_ENTRYPOINT_MISSING", f"Missing entrypoint: {entrypoint}")],
            )
        entrypoint_source = entry_file.read_text(encoding="utf-8")

        schema_file = _resolve_inside(root, manifest.schema_path, "schema")
        if schema_file.is_file():
            try:
                s_raw = json.loads(schema_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise LithoError(
                    f"Invalid schema JSON: {exc}",
                    [Diagnostic("error", "LOAD_SCHEMA_JSON", str(exc), source=str(schema_file))],
                ) from exc
        elif explicit_schema:
            raise LithoError(
                f"Missing template schema file: {manifest.schema_path}",
                [Diagnostic("error", "LOAD_SCHEMA_MISSING", f"Missing schema file: {manifest.schema_path}")],
            )
        else:
            s_raw = {}

        fields = _parse_field_defs(s_raw.get("fields", {}))
        shortcodes: dict[str, ShortcodeDef] = {}
        for sc_name, sc_cfg in s_raw.get("shortcodes", {}).items():
            if not isinstance(sc_cfg, dict):
                continue
            shortcodes[sc_name] = ShortcodeDef(
                name=sc_name,
                kind=sc_cfg.get("kind", "block"),
                latex_template=str(sc_cfg.get("latex_template", "")),
                params=_parse_field_defs(sc_cfg.get("params", {})),
                description=sc_cfg.get("description", ""),
            )

        # Auto-extract packages & graphics paths from entrypoint .tex
        packages = _extract_tex_packages(entrypoint_source)
        for pkg in s_raw.get("packages", []):
            if pkg not in packages:
                packages.append(pkg)

        schema = TemplateSchema(
            fields=fields,
            shortcodes=shortcodes,
            packages=packages,
            raw=s_raw,
        )

        return Template(
            root=root,
            manifest=manifest,
            schema=schema,
            entrypoint_source=entrypoint_source,
            id=derive_template_id(root),
            entrypoint=entrypoint,
            assets=assets,
            preview_path=preview_path,
            graphics_paths=_extract_graphics_paths(entrypoint_source),
        )
