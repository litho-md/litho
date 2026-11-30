<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://lithomd.tech/api/svg/banner.svg?title=litho&amp;tagline=Python%20library%2C%20CLI%2C%20and%20MCP%20server&amp;kicker=PYTHON&amp;theme=dark">
    <source media="(prefers-color-scheme: light)" srcset="https://lithomd.tech/api/svg/banner.svg?title=litho&amp;tagline=Python%20library%2C%20CLI%2C%20and%20MCP%20server&amp;kicker=PYTHON">
    <img src="https://lithomd.tech/api/svg/banner.svg?title=litho&amp;tagline=Python%20library%2C%20CLI%2C%20and%20MCP%20server&amp;kicker=PYTHON" alt="litho — Python library, CLI, and MCP server">
  </picture>
</p>

<p align="center">
  <a href="https://lithomd.tech"><picture><source media="(prefers-color-scheme: dark)" srcset="https://lithomd.tech/api/svg/button.svg?label=Website&amp;num=01&amp;theme=dark"><img src="https://lithomd.tech/api/svg/button.svg?label=Website&amp;num=01" alt="Litho Website"></picture></a>
  <a href="https://docs.lithomd.tech"><picture><source media="(prefers-color-scheme: dark)" srcset="https://lithomd.tech/api/svg/button.svg?label=Docs&amp;num=02&amp;theme=dark"><img src="https://lithomd.tech/api/svg/button.svg?label=Docs&amp;num=02" alt="Litho Docs"></picture></a>
  <a href="https://editor.lithomd.tech"><picture><source media="(prefers-color-scheme: dark)" srcset="https://lithomd.tech/api/svg/button.svg?label=Editor&amp;num=03&amp;theme=dark"><img src="https://lithomd.tech/api/svg/button.svg?label=Editor&amp;num=03" alt="Litho Editor"></picture></a>
  <a href="https://download.lithomd.tech"><picture><source media="(prefers-color-scheme: dark)" srcset="https://lithomd.tech/api/svg/button.svg?label=Download&amp;num=04&amp;theme=dark"><img src="https://lithomd.tech/api/svg/button.svg?label=Download&amp;num=04" alt="Litho Download"></picture></a>
  <a href="https://marketplace.lithomd.tech"><picture><source media="(prefers-color-scheme: dark)" srcset="https://lithomd.tech/api/svg/button.svg?label=Marketplace&amp;num=05&amp;theme=dark"><img src="https://lithomd.tech/api/svg/button.svg?label=Marketplace&amp;num=05" alt="Litho Marketplace"></picture></a>
</p>

`litho` is the Python distribution for the Litho Markdown-to-LaTeX engine. It contains the shared interpreter, template validator and binder, LaTeX code generator, sandboxed build worker, command-line interface, and MCP server.

The hosted HTTP conversion service lives separately in [`Litho-MD/litho-api`](https://github.com/Litho-MD/litho-api).

## What is included

| Package        | Directory               | Purpose                                                                                               |
| :------------- | :---------------------- | :---------------------------------------------------------------------------------------------------- |
| `litho_core`   | `packages/core`         | Tokenizer, parser, AST, binder, validator, codegen, interpreter, diagnostics, and XMP source recovery |
| `litho_worker` | `packages/build-worker` | Sandbox policy, remote asset fetching, and Tectonic compilation                                       |
| `litho_cli`    | `packages/cli`          | `litho` command-line entrypoint                                                                       |
| `litho_mcp`    | `packages/mcp`          | `litho-mcp` entrypoint for MCP clients                                                                |

The same `Interpreter` facade is used by the CLI, MCP server, web editor, and hosted API so all Litho delivery channels produce identical results.

## Install

Python 3.12 or newer is required.

```bash
python -m pip install -e ".[dev,mcp]"
```

PDF compilation uses [Tectonic](https://tectonic-typesetting.github.io/en-US/) by default. Install the `tectonic` binary to build PDFs locally; LaTeX generation and validation do not require it.

Optional environment variables:

- `LITHO_TEMPLATES_DIR` — extra directory to search for templates before the default `templates/` locations.

## Python API

```python
from pathlib import Path

from litho_core import Interpreter

interpreter = Interpreter()

# Validate frontmatter, template schema, and document binding.
diagnostics = interpreter.validate("paper.md")
for diagnostic in diagnostics:
    print(diagnostic.severity, diagnostic.code, diagnostic.message)

# Generate LaTeX without invoking a compiler.
tex, template, source, diagnostics = interpreter.generate_tex("paper.md")
Path("paper.tex").write_text(tex, encoding="utf-8")

# Build a PDF and embed the original Markdown in XMP metadata.
result = interpreter.build("paper.md", output_path=Path("paper.pdf"))
print(result.template_id, result.template_version, result.engine_used)

# Recover the original Markdown byte-for-byte from the PDF.
recovered = interpreter.extract_source("paper.pdf")
assert recovered.markdown_source == Path("paper.md").read_text(encoding="utf-8")
```

## CLI and MCP

After installation, the package exposes two console entrypoints:

```bash
litho --help
litho-mcp --help
```

Use `litho` for local validation, LaTeX generation, PDF builds, and source extraction. Use `litho-mcp` to expose the same interpreter to MCP-compatible tools.

## Language support

The engine implements the Litho three-tier Markdown dialect:

- **Tier 1** — CommonMark-style headings, lists, tables-adjacent prose, code fences, blockquotes, and inline formatting.
- **Tier 2** — technical extensions such as math blocks, Mermaid fences, tables, references, and built-in shortcodes.
- **Tier 3** — template-defined frontmatter fields and shortcodes validated by each template's `schema.json`.

The formal grammar is in [`spec/grammar/litho-dialect.ebnf`](spec/grammar/litho-dialect.ebnf), and the JSON schemas are in [`spec/schemas`](spec/schemas).

## Security

Template and document LaTeX passes through a security scanner before compilation. The sandbox forbids shell escape, unvetted packages, `\write18`, pipe input, and Lua execution. Remote images are fetched under an explicit policy and skipped when network access is disabled.

## Development

```bash
python -m pip install -e ".[dev,mcp]"
python -m pytest -q
```

The test suite includes unit tests for the pipeline and an end-to-end round-trip test that builds a PDF and restores the exact original Markdown from its XMP metadata.

## Related repositories

- [`litho-api`](https://github.com/Litho-MD/litho-api) — hosted FastAPI conversion service
- [`litho-web`](https://github.com/Litho-MD/litho-web) — docs, editor, downloads, and marketplace
- [`litho-registry`](https://github.com/Litho-MD/litho-registry) — public JSON template registry
- [`uet-fyp-docs`](https://github.com/Litho-MD/uet-fyp-docs) — proposal, design document, and academic deliverables
