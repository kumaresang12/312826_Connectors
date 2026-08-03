"""Tests for :mod:`cf_parse.text` -- plain-text and Markdown."""

from __future__ import annotations

from cf_parse import Code, Heading, List, Paragraph, parse_markdown, parse_text


def test_plain_text_splits_on_blank_lines() -> None:
    source = "First para.\n\nSecond para,\nsame para.\n\nThird."
    blocks = parse_text(source, source_url="file:///doc")
    assert [type(b).__name__ for b in blocks] == ["Paragraph"] * 3
    assert [b.text for b in blocks if isinstance(b, Paragraph)] == [
        "First para.",
        "Second para,\nsame para.",
        "Third.",
    ]
    for b in blocks:
        assert b.source_url == "file:///doc"


def test_plain_text_empty_input() -> None:
    assert parse_text("") == []
    assert parse_text("   \n\n   ") == []


def test_markdown_headings_and_lists() -> None:
    source = "# Title\n\n## Sub\n\n- one\n- two\n- three\n\nBody paragraph."
    blocks = parse_markdown(source)
    kinds = [type(b).__name__ for b in blocks]
    assert kinds == ["Heading", "Heading", "List", "Paragraph"]

    assert isinstance(blocks[0], Heading)
    assert blocks[0].level == 1
    assert blocks[0].text == "Title"
    assert blocks[0].section_path == ()

    assert isinstance(blocks[1], Heading)
    assert blocks[1].level == 2
    assert blocks[1].section_path == ("Title",)

    lst = blocks[2]
    assert isinstance(lst, List)
    assert lst.items == ("one", "two", "three")
    assert lst.section_path == ("Title", "Sub")

    body = blocks[3]
    assert isinstance(body, Paragraph)
    assert body.section_path == ("Title", "Sub")


def test_markdown_fenced_code_captures_language() -> None:
    source = "```python\nprint('hi')\n```"
    blocks = parse_markdown(source)
    assert len(blocks) == 1
    code = blocks[0]
    assert isinstance(code, Code)
    assert code.language == "python"
    assert code.text == "print('hi')"


def test_markdown_paragraph_wraps_wrapped_lines() -> None:
    source = "line one\nline two\nline three"
    blocks = parse_markdown(source)
    assert len(blocks) == 1
    para = blocks[0]
    assert isinstance(para, Paragraph)
    assert para.text == "line one line two line three"


def test_markdown_sibling_h2_pops_heading_stack() -> None:
    source = "# A\n\n## B\n\ncontent under B\n\n## C\n\ncontent under C"
    blocks = parse_markdown(source)
    paras = [b for b in blocks if isinstance(b, Paragraph)]
    assert paras[0].section_path == ("A", "B")
    assert paras[1].section_path == ("A", "C")
