"""Tests for :mod:`cf_parse.chunker` -- token-budget layout-aware chunking."""

from __future__ import annotations

import itertools

import pytest
from cf_parse import Heading, Paragraph, chunk_blocks
from cf_parse.chunker import ChunkerConfig


def _paras(*texts: str, section: tuple[str, ...] = ()) -> list[Paragraph]:
    return [
        Paragraph(order=i, section_path=section, source_url="u", text=t)
        for i, t in enumerate(texts)
    ]


def test_default_config_matches_manifest_default() -> None:
    cfg = ChunkerConfig()
    assert cfg.chunk_tokens == 384
    assert cfg.chunk_overlap == 64


def test_overlap_must_be_less_than_budget() -> None:
    with pytest.raises(ValueError):
        ChunkerConfig(chunk_tokens=64, chunk_overlap=64)
    with pytest.raises(ValueError):
        ChunkerConfig(chunk_tokens=32, chunk_overlap=64)


def test_short_document_fits_in_one_chunk() -> None:
    blocks = _paras("hello world", "goodbye world")
    chunks = chunk_blocks(blocks)
    assert len(chunks) == 1
    assert chunks[0].tokens == 4
    assert "hello world" in chunks[0].text
    assert "goodbye world" in chunks[0].text
    assert chunks[0].order == 0


def test_budget_forces_multiple_chunks_with_overlap() -> None:
    # 20 tokens; budget 5, overlap 2 => chunks slide 3 tokens forward each step.
    text = " ".join(f"w{i}" for i in range(20))
    blocks = _paras(text)
    cfg = ChunkerConfig(chunk_tokens=5, chunk_overlap=2)
    chunks = chunk_blocks(blocks, config=cfg)
    # Each chunk carries <= budget real tokens.
    assert all(c.tokens <= 5 for c in chunks)
    # Chunks share at least one token with their neighbour.
    for a, b in itertools.pairwise(chunks):
        a_words = set(a.text.split())
        b_words = set(b.text.split())
        assert a_words & b_words, f"no overlap between {a.text!r} and {b.text!r}"
    # Order is monotonic.
    assert [c.order for c in chunks] == list(range(len(chunks)))


def test_heading_boundary_splits_chunks_even_when_under_budget() -> None:
    blocks = [
        Heading(order=0, section_path=(), source_url="u", level=1, text="Alpha"),
        Paragraph(order=1, section_path=("Alpha",), source_url="u", text="a1"),
        Heading(order=2, section_path=(), source_url="u", level=1, text="Beta"),
        Paragraph(order=3, section_path=("Beta",), source_url="u", text="b1"),
    ]
    chunks = chunk_blocks(blocks, config=ChunkerConfig(chunk_tokens=100, chunk_overlap=0))
    # Two sections -> at least two chunks, each pinned to its section.
    assert len(chunks) >= 2
    section_paths = {c.section_path for c in chunks}
    assert ("Alpha",) in section_paths
    assert ("Beta",) in section_paths
    # No chunk mixes the two heading texts.
    for c in chunks:
        assert not ("Alpha" in c.text and "Beta" in c.text)


def test_zero_overlap_progresses_and_covers_all_tokens() -> None:
    text = " ".join(f"t{i}" for i in range(9))
    blocks = _paras(text)
    cfg = ChunkerConfig(chunk_tokens=4, chunk_overlap=0)
    chunks = chunk_blocks(blocks, config=cfg)
    covered: list[str] = []
    for c in chunks:
        covered.extend(c.text.split())
    assert covered == text.split()


def test_section_path_and_source_url_propagate_to_chunks() -> None:
    blocks = _paras("some content", section=("KB", "Auth"))
    chunks = chunk_blocks(blocks)
    assert chunks
    for c in chunks:
        assert c.section_path == ("KB", "Auth")
        assert c.source_url == "u"


def test_custom_tokenizer_is_respected() -> None:
    # Character tokenizer: every non-space char is one token.
    def char_tokens(s: str) -> list[str]:
        return [ch for ch in s if not ch.isspace()]

    blocks = _paras("abcdefghij")  # 10 chars.
    cfg = ChunkerConfig(chunk_tokens=4, chunk_overlap=1)
    chunks = chunk_blocks(blocks, config=cfg, tokenizer=char_tokens)
    assert chunks
    assert all(c.tokens <= 4 for c in chunks)
    # Total real chars covered is >= original length (overlap allowed).
    covered_chars = sum(c.tokens for c in chunks)
    assert covered_chars >= 10


def test_empty_input_yields_empty_output() -> None:
    assert chunk_blocks([]) == []
