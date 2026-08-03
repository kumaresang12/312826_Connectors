"""Plain-text and (minimal) Markdown -> block list.

Neither parser is trying to be complete. The intent is:

* :func:`parse_text` treats every double-newline group as a paragraph.
  This is what plain-text KB dumps, log-appendix corpora, and pasted
  email bodies look like in practice.
* :func:`parse_markdown` recognises ATX headings (``#``..``######``)
  and simple bullet lists (``- ``, ``* ``, ``+ ``); everything else
  falls through to paragraphs. Fenced code blocks (```` ``` ````) are
  captured as :class:`Code`.

Anything richer -- inline emphasis, tables, footnotes -- is deferred
to a proper Markdown parser plugged in via extras.
"""

from __future__ import annotations

from cf_parse.blocks import Block, Code, Heading, List, Paragraph


def parse_text(source: str, *, source_url: str | None = None) -> list[Block]:
    """Split plain text into paragraphs on blank lines."""

    blocks: list[Block] = []
    order = 0
    for chunk in source.split("\n\n"):
        text = chunk.strip()
        if not text:
            continue
        blocks.append(
            Paragraph(
                order=order,
                section_path=(),
                source_url=source_url,
                text=text,
            )
        )
        order += 1
    return blocks


def parse_markdown(source: str, *, source_url: str | None = None) -> list[Block]:
    """Minimal Markdown parser -- headings, bullet lists, fenced code, paragraphs."""

    blocks: list[Block] = []
    order = 0
    heading_stack: list[tuple[int, str]] = []

    def section_path() -> tuple[str, ...]:
        return tuple(text for _lvl, text in heading_stack)

    lines = source.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Fenced code block.
        if stripped.startswith("```"):
            language = stripped[3:].strip() or None
            i += 1
            code_lines: list[str] = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            # Skip the closing fence if present.
            if i < len(lines):
                i += 1
            blocks.append(
                Code(
                    order=order,
                    section_path=section_path(),
                    source_url=source_url,
                    language=language,
                    text="\n".join(code_lines),
                )
            )
            order += 1
            continue

        # ATX heading.
        if stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if 1 <= hashes <= 6 and (len(stripped) == hashes or stripped[hashes] == " "):
                text = stripped[hashes:].strip()
                path_before = section_path()
                while heading_stack and heading_stack[-1][0] >= hashes:
                    heading_stack.pop()
                heading_stack.append((hashes, text))
                blocks.append(
                    Heading(
                        order=order,
                        section_path=path_before,
                        source_url=source_url,
                        level=hashes,
                        text=text,
                    )
                )
                order += 1
                i += 1
                continue

        # Bullet list.
        if stripped[:2] in {"- ", "* ", "+ "}:
            items: list[str] = []
            while i < len(lines) and lines[i].strip()[:2] in {"- ", "* ", "+ "}:
                items.append(lines[i].strip()[2:].strip())
                i += 1
            blocks.append(
                List(
                    order=order,
                    section_path=section_path(),
                    source_url=source_url,
                    ordered=False,
                    items=tuple(items),
                )
            )
            order += 1
            continue

        # Blank line -- consume.
        if not stripped:
            i += 1
            continue

        # Paragraph: consume until blank line or list/heading.
        para_lines: list[str] = [stripped]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if not nxt:
                break
            if nxt.startswith("#") or nxt[:2] in {"- ", "* ", "+ "} or nxt.startswith("```"):
                break
            para_lines.append(nxt)
            i += 1
        blocks.append(
            Paragraph(
                order=order,
                section_path=section_path(),
                source_url=source_url,
                text=" ".join(para_lines),
            )
        )
        order += 1

    return blocks


__all__ = ["parse_markdown", "parse_text"]
