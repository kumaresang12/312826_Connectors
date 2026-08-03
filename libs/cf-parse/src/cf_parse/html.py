"""HTML -> block list, using only the stdlib ``html.parser``.

The parser is deliberately minimal:

* Recognises ``h1..h6``, ``p``, ``ul``/``ol``/``li``, ``table``/``tr``
  /``th``/``td``, ``pre``/``code``. Everything else contributes to the
  surrounding paragraph as flowing text.
* Maintains a heading stack so every emitted block gets a
  ``section_path`` breadcrumb.
* Ignores ``<script>``/``<style>`` content entirely -- crucial for
  real-world KB dumps that inline analytics tags.

For richer parsing (e.g. class-based selectors, MathML, embedded SVG)
a caller can swap in ``selectolax`` or ``lxml`` behind the same block
protocol; that lives outside this module so ``import cf_parse`` stays
wire- and native-dep-free.
"""

from __future__ import annotations

from html.parser import HTMLParser

from cf_parse.blocks import Block, Code, Heading, List, Paragraph, Table

_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_IGNORED_CONTENT_TAGS = {"script", "style"}


class _HtmlToBlocks(HTMLParser):
    """State machine collecting :class:`Block` objects.

    We keep the state explicit rather than reaching for BeautifulSoup
    so this file has zero non-stdlib deps.
    """

    def __init__(self, *, source_url: str | None) -> None:
        super().__init__(convert_charrefs=True)
        self._source_url = source_url
        self._blocks: list[Block] = []
        self._order = 0
        # Heading breadcrumb: ordered list of (level, text). We rebuild
        # ``section_path`` from this on every emit so blocks inherit the
        # correct scope even across sibling headings.
        self._heading_stack: list[tuple[int, str]] = []

        # Buffers for the current open element.
        self._current_tag: str | None = None
        self._text_buffer: list[str] = []
        # For lists.
        self._list_items: list[str] = []
        self._list_ordered: bool = False
        self._in_list_item: bool = False
        # For tables.
        self._table_header: list[str] = []
        self._table_rows: list[list[str]] = []
        self._current_row: list[str] | None = None
        self._current_cell: list[str] | None = None
        self._cell_is_header: bool = False
        # For code blocks.
        self._code_language: str | None = None
        # Content suppression (script/style).
        self._suppress_depth: int = 0

    # -- helpers --------------------------------------------------------

    def _section_path(self) -> tuple[str, ...]:
        return tuple(text for _lvl, text in self._heading_stack)

    def _next_order(self) -> int:
        n = self._order
        self._order += 1
        return n

    def _flush_paragraph(self) -> None:
        text = "".join(self._text_buffer).strip()
        self._text_buffer.clear()
        if not text:
            return
        self._blocks.append(
            Paragraph(
                order=self._next_order(),
                section_path=self._section_path(),
                source_url=self._source_url,
                text=text,
            )
        )

    # -- HTMLParser hooks ----------------------------------------------

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if self._suppress_depth:
            if tag in _IGNORED_CONTENT_TAGS:
                self._suppress_depth += 1
            return
        if tag in _IGNORED_CONTENT_TAGS:
            self._suppress_depth = 1
            return

        if tag in _HEADING_TAGS:
            # Flush any pending paragraph text before the heading.
            self._flush_paragraph()
            self._current_tag = tag
            self._text_buffer.clear()
            return

        if tag == "p":
            self._flush_paragraph()
            self._current_tag = "p"
            self._text_buffer.clear()
            return

        if tag in {"ul", "ol"}:
            self._flush_paragraph()
            self._current_tag = tag
            self._list_ordered = tag == "ol"
            self._list_items = []
            return

        if tag == "li":
            self._in_list_item = True
            self._text_buffer.clear()
            return

        if tag == "table":
            self._flush_paragraph()
            self._current_tag = "table"
            self._table_header = []
            self._table_rows = []
            return

        if tag == "tr":
            self._current_row = []
            return

        if tag in {"td", "th"}:
            self._current_cell = []
            self._cell_is_header = tag == "th"
            return

        if tag == "pre":
            self._flush_paragraph()
            self._current_tag = "pre"
            self._text_buffer.clear()
            self._code_language = None
            return

        if tag == "code" and self._current_tag == "pre":
            # Extract language from class="language-python" if present.
            for name, value in attrs:
                if name == "class" and value:
                    for token in value.split():
                        if token.startswith("language-"):
                            self._code_language = token[len("language-") :]
                            break
            return

        # Everything else (span, a, strong, em, br, div, ...) contributes
        # its text content to whatever container is currently open. ``br``
        # gets an explicit newline.
        if tag == "br":
            self._text_buffer.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._suppress_depth:
            if tag in _IGNORED_CONTENT_TAGS:
                self._suppress_depth -= 1
            return

        if tag in _HEADING_TAGS:
            text = "".join(self._text_buffer).strip()
            self._text_buffer.clear()
            level = _HEADING_TAGS[tag]
            # Pop the stack down to a strictly-shallower heading.
            while self._heading_stack and self._heading_stack[-1][0] >= level:
                self._heading_stack.pop()
            # ``section_path`` is the ancestor breadcrumb -- exclude the
            # heading itself so a heading and the paragraphs beneath it
            # share the same ancestor path but the heading's own text
            # is not doubled into its own path.
            section_path = self._section_path()
            self._heading_stack.append((level, text))
            self._blocks.append(
                Heading(
                    order=self._next_order(),
                    section_path=section_path,
                    source_url=self._source_url,
                    level=level,
                    text=text,
                )
            )
            self._current_tag = None
            return

        if tag == "p":
            self._flush_paragraph()
            self._current_tag = None
            return

        if tag == "li":
            item = "".join(self._text_buffer).strip()
            self._text_buffer.clear()
            self._in_list_item = False
            if item:
                self._list_items.append(item)
            return

        if tag in {"ul", "ol"}:
            if self._list_items:
                self._blocks.append(
                    List(
                        order=self._next_order(),
                        section_path=self._section_path(),
                        source_url=self._source_url,
                        ordered=self._list_ordered,
                        items=tuple(self._list_items),
                    )
                )
            self._list_items = []
            self._current_tag = None
            return

        if tag in {"td", "th"}:
            cell_text = "".join(self._current_cell or []).strip()
            self._current_cell = None
            if self._current_row is None:
                # ``<td>`` outside ``<tr>`` -- ignore.
                return
            if self._cell_is_header:
                # Header cells outside a header row still count toward the
                # header list; keeps the parser tolerant.
                self._table_header.append(cell_text)
            else:
                self._current_row.append(cell_text)
            return

        if tag == "tr":
            if self._current_row:
                self._table_rows.append(self._current_row)
            self._current_row = None
            return

        if tag == "table":
            self._blocks.append(
                Table(
                    order=self._next_order(),
                    section_path=self._section_path(),
                    source_url=self._source_url,
                    header=tuple(self._table_header),
                    rows=tuple(tuple(row) for row in self._table_rows),
                )
            )
            self._table_header = []
            self._table_rows = []
            self._current_tag = None
            return

        if tag == "pre":
            text = "".join(self._text_buffer).rstrip("\n")
            self._text_buffer.clear()
            if text:
                self._blocks.append(
                    Code(
                        order=self._next_order(),
                        section_path=self._section_path(),
                        source_url=self._source_url,
                        language=self._code_language,
                        text=text,
                    )
                )
            self._code_language = None
            self._current_tag = None
            return

    def handle_data(self, data: str) -> None:
        if self._suppress_depth:
            return
        if self._current_cell is not None:
            self._current_cell.append(data)
            return
        self._text_buffer.append(data)

    def close(self) -> None:
        super().close()
        # Any tail text becomes a final paragraph so we don't silently
        # drop content from documents without a wrapping ``<p>``.
        self._flush_paragraph()

    @property
    def blocks(self) -> list[Block]:
        return list(self._blocks)


def parse_html(source: str, *, source_url: str | None = None) -> list[Block]:
    """Parse *source* HTML into a flat list of :class:`Block` values.

    The parser is tolerant of malformed input and never raises on
    unknown tags -- unknown tags contribute their text content to the
    surrounding paragraph. Callers who need strict validation should
    lift that check outside ``cf_parse``.
    """

    parser = _HtmlToBlocks(source_url=source_url)
    parser.feed(source)
    parser.close()
    return parser.blocks


__all__ = ["parse_html"]
