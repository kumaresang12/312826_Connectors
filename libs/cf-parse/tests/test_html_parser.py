"""Tests for :mod:`cf_parse.html` -- the layout-aware HTML parser.

Covers the shapes the ingestion service will actually see:

* Nested headings drive ``section_path``.
* ``script`` / ``style`` content is dropped, not inlined.
* Lists, tables, and fenced code blocks round-trip.
* Order is monotonically increasing over the whole document.
"""

from __future__ import annotations

from cf_parse import Code, List, Paragraph, Table, parse_html


def test_headings_drive_section_path_and_ancestor_scope() -> None:
    html = """
    <h1>KB</h1>
    <h2>Getting Started</h2>
    <p>Welcome.</p>
    <h3>Auth</h3>
    <p>Use OAuth.</p>
    <h2>FAQ</h2>
    <p>Common questions.</p>
    """
    blocks = parse_html(html, source_url="https://kb/example")
    kinds = [type(b).__name__ for b in blocks]
    assert kinds == [
        "Heading",  # KB
        "Heading",  # Getting Started
        "Paragraph",  # Welcome.
        "Heading",  # Auth
        "Paragraph",  # Use OAuth.
        "Heading",  # FAQ
        "Paragraph",  # Common questions.
    ]

    # ``section_path`` is the *ancestor* path -- a heading itself does
    # not appear inside its own path, but children do inherit it.
    assert blocks[0].section_path == ()
    assert blocks[1].section_path == ("KB",)
    assert blocks[2].section_path == ("KB", "Getting Started")
    assert blocks[3].section_path == ("KB", "Getting Started")
    assert blocks[4].section_path == ("KB", "Getting Started", "Auth")
    # An H2 sibling pops the H3.
    assert blocks[5].section_path == ("KB",)
    assert blocks[6].section_path == ("KB", "FAQ")

    for b in blocks:
        assert b.source_url == "https://kb/example"


def test_script_and_style_are_dropped() -> None:
    html = """
    <p>Before.</p>
    <script>alert('bad')</script>
    <style>.x { color: red; }</style>
    <p>After.</p>
    """
    blocks = parse_html(html)
    paragraphs = [b for b in blocks if isinstance(b, Paragraph)]
    texts = [p.text for p in paragraphs]
    assert texts == ["Before.", "After."]
    # No block should carry the JS/CSS source anywhere.
    joined = " ".join(getattr(b, "text", "") for b in blocks)
    assert "alert" not in joined
    assert "color: red" not in joined


def test_unordered_list_round_trip() -> None:
    html = "<ul><li>alpha</li><li>beta</li><li>gamma</li></ul>"
    blocks = parse_html(html)
    assert len(blocks) == 1
    lst = blocks[0]
    assert isinstance(lst, List)
    assert not lst.ordered
    assert lst.items == ("alpha", "beta", "gamma")


def test_ordered_list_round_trip() -> None:
    html = "<ol><li>one</li><li>two</li></ol>"
    blocks = parse_html(html)
    lst = blocks[0]
    assert isinstance(lst, List)
    assert lst.ordered is True
    assert lst.items == ("one", "two")


def test_table_captures_header_and_rows() -> None:
    html = """
    <table>
      <tr><th>Name</th><th>Role</th></tr>
      <tr><td>Alice</td><td>Admin</td></tr>
      <tr><td>Bob</td><td>User</td></tr>
    </table>
    """
    blocks = parse_html(html)
    tables = [b for b in blocks if isinstance(b, Table)]
    assert len(tables) == 1
    tbl = tables[0]
    assert tbl.header == ("Name", "Role")
    assert tbl.rows == (("Alice", "Admin"), ("Bob", "User"))


def test_code_block_captures_language() -> None:
    html = '<pre><code class="language-python">print("hi")</code></pre>'
    blocks = parse_html(html)
    codes = [b for b in blocks if isinstance(b, Code)]
    assert len(codes) == 1
    assert codes[0].language == "python"
    assert codes[0].text == 'print("hi")'


def test_order_is_monotonic() -> None:
    html = "<h1>A</h1><p>one</p><h2>B</h2><p>two</p><p>three</p>"
    blocks = parse_html(html)
    orders = [b.order for b in blocks]
    assert orders == sorted(orders)
    assert orders == list(range(len(blocks)))


def test_inline_formatting_flows_into_paragraph_text() -> None:
    html = "<p>Hello <strong>world</strong> and <em>friends</em>.</p>"
    blocks = parse_html(html)
    assert isinstance(blocks[0], Paragraph)
    assert blocks[0].text == "Hello world and friends."


def test_unknown_tags_do_not_raise() -> None:
    html = "<custom-widget><p>ok</p></custom-widget>"
    blocks = parse_html(html)
    assert any(isinstance(b, Paragraph) and b.text == "ok" for b in blocks)


def test_empty_document_yields_no_blocks() -> None:
    assert parse_html("") == []
    assert parse_html("   \n\n   ") == []
