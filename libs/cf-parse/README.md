# cf-parse

Phase 13 ingestion primitives.

`cf-parse` provides the layout-aware block model, HTML/Markdown/text
parsers, and the token-budget chunker (default **384 tokens / 64
overlap**) shared by the ingestion service (`services/ingestion`) and
connector-side ingestion helpers. Non-Python parsers (docx, pdf) plug
in as sidecars via the same `Block` protocol.

## Module map

- `cf_parse.blocks` -- the `Block` union (`Heading`, `Paragraph`,
  `List`, `Table`, `Code`) with layout metadata (`section_path`,
  `order`, `source_url`).
- `cf_parse.html` -- HTML -> `list[Block]` using the stdlib
  `html.parser` (no wire deps).
- `cf_parse.text` -- Markdown / plain-text passthrough. Markdown gets
  minimal heading + list awareness; plain text becomes a single
  paragraph block per double-newline group.
- `cf_parse.chunker` -- `chunk_blocks(blocks, chunk_tokens=384,
  chunk_overlap=64)` -> `list[Chunk]`. Tokens are approximated as
  whitespace-split words; the callsite can override the tokenizer.

## Non-goals

- Owning embedding or vector storage -- that is routed via LiteLLM and
  Enterprise Memory (see `docs/planning/phased_implementation.md`).
- Owning sensitivity classification -- see `cf_parse.classify` for
  source-label-first heuristics; regex fallback delegates to `cf-dlp`.
