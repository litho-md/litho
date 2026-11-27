"""Litho Core — shared 3-tier Markdown interpreter, template binder, and PDF metadata library (INT-01)."""

from .ast import ASTNode, Document, NodeKind, ShortcodeNode
from .binder import BoundDocument, TemplateBinder
from .builtins import BUILTIN_SHORTCODES, resolve_shortcode
from .codegen import LatexGenerator, escape_latex
from .diagnostics import Diagnostic, LithoError
from .interpreter import BuildResult, Interpreter, PipelineConfig, SandboxPolicy
from .loader import Template, TemplateLoader, TemplateManifest, TemplateSchema
from .metadata import MetadataEmbedder, PdfMetadata
from .parser import Parser
from .tokenizer import Token, TokenKind, Tokenizer
from .validator import VETTED_PACKAGES, TemplateValidator, scan_tex_security

__all__ = [
    "ASTNode",
    "BUILTIN_SHORTCODES",
    "BoundDocument",
    "BuildResult",
    "Diagnostic",
    "Document",
    "Interpreter",
    "LatexGenerator",
    "LithoError",
    "MetadataEmbedder",
    "NodeKind",
    "Parser",
    "PdfMetadata",
    "PipelineConfig",
    "SandboxPolicy",
    "ShortcodeNode",
    "Template",
    "TemplateBinder",
    "TemplateLoader",
    "TemplateManifest",
    "TemplateSchema",
    "TemplateValidator",
    "Token",
    "TokenKind",
    "Tokenizer",
    "VETTED_PACKAGES",
    "escape_latex",
    "resolve_shortcode",
    "scan_tex_security",
]
