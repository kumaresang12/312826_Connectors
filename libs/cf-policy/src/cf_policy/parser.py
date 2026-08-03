"""A tiny, safe Rego subset parser.

Supported grammar (one bundle = one package):

    package <dotted>

    default allow = false

    allow {
        <condition>
        <condition>
        ...
    }

    deny[msg] {
        msg := "<literal>"
        <condition>
        ...
    }

Condition grammar:

    input.<dotted> == <literal>
    input.<dotted> != <literal>
    input.<dotted> == input.<dotted2>
    input.<dotted> != input.<dotted2>
    input.<dotted> in {<literal>, <literal>, ...}
    startswith(input.<dotted>, "<literal>")
    endswith(input.<dotted>, "<literal>")
    <bool-literal>

Literals are quoted strings, integers, `true`, `false`. Comments start
with `#` and run to end of line. Anything outside this grammar raises
`PolicyCompileError`.

The parser produces the in-memory AST consumed by `engine.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from cf_policy.errors import PolicyCompileError

# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InputRef:
    path: tuple[str, ...]  # ("user", "role") for input.user.role


Literal = str | int | bool
Value = InputRef | Literal


@dataclass(frozen=True, slots=True)
class Eq:
    left: Value
    right: Value
    negate: bool = False  # `!=` desugars to Eq(negate=True)


@dataclass(frozen=True, slots=True)
class In:
    left: InputRef
    options: tuple[Literal, ...]


@dataclass(frozen=True, slots=True)
class StringOp:
    op: str  # "startswith" | "endswith"
    ref: InputRef
    literal: str


@dataclass(frozen=True, slots=True)
class BoolLit:
    value: bool


@dataclass(frozen=True, slots=True)
class Cmp:
    """Numeric comparison against an integer literal."""

    op: str  # "<" | "<=" | ">" | ">="
    left: InputRef
    right: int


Condition = Eq | In | StringOp | Cmp | BoolLit


@dataclass(frozen=True, slots=True)
class AllowRule:
    conditions: tuple[Condition, ...]


@dataclass(frozen=True, slots=True)
class DenyRule:
    message: str
    conditions: tuple[Condition, ...]


@dataclass(frozen=True, slots=True)
class Program:
    package: str
    allow_rules: tuple[AllowRule, ...]
    deny_rules: tuple[DenyRule, ...]


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------


_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>\#[^\n]*)
  | (?P<string>"(?:\\.|[^"\\])*")
  | (?P<number>-?\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>==|!=|:=|=|<=|>=|<|>|\{|\}|\[|\]|\(|\)|,|\.)
    """,
    re.VERBOSE,
)


@dataclass(frozen=True, slots=True)
class Token:
    kind: str  # "string" | "number" | "ident" | "op"
    value: str
    line: int


def _tokenize(src: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    line = 1
    n = len(src)
    while i < n:
        m = _TOKEN_RE.match(src, i)
        if not m:
            raise PolicyCompileError(f"line {line}: unexpected character {src[i]!r}")
        kind = m.lastgroup or ""
        value = m.group()
        if kind == "ws" or kind == "comment":
            line += value.count("\n")
            i = m.end()
            continue
        tokens.append(Token(kind=kind, value=value, line=line))
        line += value.count("\n")
        i = m.end()
    return tokens


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class _Cursor:
    def __init__(self, tokens: list[Token]) -> None:
        self._tokens = tokens
        self._pos = 0

    def peek(self, offset: int = 0) -> Token | None:
        idx = self._pos + offset
        return self._tokens[idx] if idx < len(self._tokens) else None

    def eat(self) -> Token:
        tok = self.peek()
        if tok is None:
            raise PolicyCompileError("unexpected end of input")
        self._pos += 1
        return tok

    def expect(self, kind: str, value: str | None = None) -> Token:
        tok = self.eat()
        if tok.kind != kind or (value is not None and tok.value != value):
            expected = f"{kind}({value!r})" if value else kind
            raise PolicyCompileError(
                f"line {tok.line}: expected {expected}, got {tok.kind}({tok.value!r})"
            )
        return tok

    def eof(self) -> bool:
        return self._pos >= len(self._tokens)


def _parse_string(tok: Token) -> str:
    # Strip surrounding quotes; support \" and \\ escapes only.
    raw = tok.value[1:-1]
    out: list[str] = []
    i = 0
    while i < len(raw):
        c = raw[i]
        if c == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt in ('"', "\\"):
                out.append(nxt)
                i += 2
                continue
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _parse_literal(cur: _Cursor) -> Literal:
    tok = cur.eat()
    if tok.kind == "string":
        return _parse_string(tok)
    if tok.kind == "number":
        return int(tok.value)
    if tok.kind == "ident" and tok.value in ("true", "false"):
        return tok.value == "true"
    raise PolicyCompileError(
        f"line {tok.line}: expected literal, got {tok.kind}({tok.value!r})"
    )


def _parse_input_ref(cur: _Cursor) -> InputRef:
    head = cur.expect("ident", "input")
    path: list[str] = []
    while True:
        nxt = cur.peek()
        if nxt is None or nxt.kind != "op" or nxt.value != ".":
            break
        cur.eat()  # consume "."
        seg = cur.expect("ident")
        path.append(seg.value)
    if not path:
        raise PolicyCompileError(f"line {head.line}: bare `input` reference is not allowed")
    return InputRef(path=tuple(path))


def _parse_value(cur: _Cursor) -> Value:
    """Either an `input.<...>` ref or a literal."""

    tok = cur.peek()
    if tok is None:
        raise PolicyCompileError("unexpected end of input while parsing value")
    if tok.kind == "ident" and tok.value == "input":
        return _parse_input_ref(cur)
    return _parse_literal(cur)


def _parse_condition(cur: _Cursor) -> Condition:
    tok = cur.peek()
    if tok is None:
        raise PolicyCompileError("unexpected end of input while parsing condition")

    # Bool literal.
    if tok.kind == "ident" and tok.value in ("true", "false"):
        cur.eat()
        return BoolLit(value=tok.value == "true")

    # Function-call style: startswith(...), endswith(...).
    if tok.kind == "ident" and tok.value in ("startswith", "endswith"):
        op_tok = cur.eat()
        cur.expect("op", "(")
        ref = _parse_input_ref(cur)
        cur.expect("op", ",")
        lit = _parse_literal(cur)
        cur.expect("op", ")")
        if not isinstance(lit, str):
            raise PolicyCompileError(
                f"line {op_tok.line}: {op_tok.value} expects a string literal"
            )
        return StringOp(op=op_tok.value, ref=ref, literal=lit)

    # Otherwise it must start with `input.<...>`.
    left = _parse_input_ref(cur)
    op_tok = cur.eat()
    if op_tok.kind != "op":
        raise PolicyCompileError(
            f"line {op_tok.line}: expected operator, got {op_tok.kind}({op_tok.value!r})"
        )

    if op_tok.value in ("==", "!="):
        right = _parse_value(cur)
        return Eq(left=left, right=right, negate=op_tok.value == "!=")

    if op_tok.value == "in" or (op_tok.kind == "ident" and op_tok.value == "in"):
        # We consumed an op; but `in` is an ident. Rewind and re-read.
        raise PolicyCompileError(
            f"line {op_tok.line}: expected `==`, `!=`, or `in`"
        )

    raise PolicyCompileError(
        f"line {op_tok.line}: expected `==`, `!=`, or `in`, got {op_tok.value!r}"
    )


def _parse_condition_or_in(cur: _Cursor) -> Condition:
    """Wrap `_parse_condition` to also handle `input.x in { ... }`.

    `in` arrives as an `ident` token from the lexer, not an operator,
    so it needs special handling on the "operator" spot.
    """

    tok = cur.peek()
    if tok is None:
        raise PolicyCompileError("unexpected end of input while parsing condition")

    # Non-input-starting forms delegate to the main parser.
    if not (tok.kind == "ident" and tok.value == "input"):
        return _parse_condition(cur)

    left = _parse_input_ref(cur)
    op_tok = cur.eat()

    if op_tok.kind == "ident" and op_tok.value == "in":
        cur.expect("op", "{")
        options: list[Literal] = [_parse_literal(cur)]
        while True:
            nxt = cur.peek()
            if nxt is None:
                raise PolicyCompileError("unexpected end of input in `in` set")
            if nxt.kind == "op" and nxt.value == "}":
                cur.eat()
                break
            cur.expect("op", ",")
            options.append(_parse_literal(cur))
        return In(left=left, options=tuple(options))

    if op_tok.kind == "op" and op_tok.value in ("==", "!="):
        right = _parse_value(cur)
        return Eq(left=left, right=right, negate=op_tok.value == "!=")

    if op_tok.kind == "op" and op_tok.value in ("<", "<=", ">", ">="):
        lit = _parse_literal(cur)
        if not isinstance(lit, int) or isinstance(lit, bool):
            raise PolicyCompileError(
                f"line {op_tok.line}: {op_tok.value} requires an integer literal"
            )
        return Cmp(op=op_tok.value, left=left, right=lit)

    raise PolicyCompileError(
        f"line {op_tok.line}: expected `==`/`!=`/`<`/`<=`/`>`/`>=`/`in`, got {op_tok.value!r}"
    )


def _skip_blank_terminators(cur: _Cursor) -> None:
    """No-op today; kept as an extension point if we add statement terminators."""


def _parse_body(cur: _Cursor) -> list[Condition]:
    cur.expect("op", "{")
    conditions: list[Condition] = []
    while True:
        nxt = cur.peek()
        if nxt is None:
            raise PolicyCompileError("unexpected end of input in rule body")
        if nxt.kind == "op" and nxt.value == "}":
            cur.eat()
            return conditions
        conditions.append(_parse_condition_or_in(cur))


def _parse_rule(cur: _Cursor) -> tuple[str, Any]:
    """Return `("allow", AllowRule)` or `("deny", DenyRule)`."""

    head = cur.eat()
    if head.kind != "ident":
        raise PolicyCompileError(
            f"line {head.line}: expected rule name, got {head.kind}({head.value!r})"
        )

    # `default allow = false`
    if head.value == "default":
        name_tok = cur.expect("ident")
        cur.expect("op", "=")
        _ = _parse_literal(cur)
        # We ignore the value: default-deny is the only supported default.
        if name_tok.value != "allow":
            raise PolicyCompileError(
                f"line {name_tok.line}: only `default allow = false` is supported"
            )
        return ("default", None)

    if head.value == "allow":
        body = _parse_body(cur)
        return ("allow", AllowRule(conditions=tuple(body)))

    if head.value == "deny":
        cur.expect("op", "[")
        msg_ident = cur.expect("ident")
        cur.expect("op", "]")
        body_ast = _parse_body(cur)
        # Convention: the first condition must be `msg := "<literal>"`.
        if not body_ast:
            raise PolicyCompileError(
                f"line {head.line}: deny rule body must bind `{msg_ident.value}`"
            )
        # The current condition parser doesn't handle `:=`, so we look
        # for a synthetic marker inserted by `_extract_deny_message`.
        # In practice we require callers to write the message inline
        # via a leading comment `# msg: "..."`. Simpler: require the
        # message be a string literal after `msg :=` — handled in a
        # pre-pass below (see `_extract_deny_message`).
        raise PolicyCompileError(  # pragma: no cover - defensive
            f"line {head.line}: deny message handling requires the pre-pass"
        )

    raise PolicyCompileError(
        f"line {head.line}: expected `allow`, `deny`, or `default`, got {head.value!r}"
    )


_DENY_HEADER_RE = re.compile(
    r"""^\s*deny\s*\[\s*(?P<var>[A-Za-z_][A-Za-z0-9_]*)\s*\]\s*\{\s*(?P=var)\s*:=\s*"(?P<msg>(?:\\.|[^"\\])*)"\s*""",
    re.MULTILINE,
)


def _extract_deny_messages(src: str) -> tuple[str, list[str]]:
    """Rewrite `deny[m] { m := "reason" ... }` into `deny[m] { ... }` and
    return the extracted messages in source order.

    This keeps the main parser tiny — deny messages become out-of-band
    metadata on the rule, not tokens to reason about.
    """

    messages: list[str] = []

    def _sub(match: re.Match[str]) -> str:
        raw_msg = match.group("msg")
        # Decode escape sequences the same way as `_parse_string`.
        decoded: list[str] = []
        i = 0
        while i < len(raw_msg):
            c = raw_msg[i]
            if c == "\\" and i + 1 < len(raw_msg):
                nxt = raw_msg[i + 1]
                if nxt in ('"', "\\"):
                    decoded.append(nxt)
                    i += 2
                    continue
                if nxt == "n":
                    decoded.append("\n")
                    i += 2
                    continue
            decoded.append(c)
            i += 1
        messages.append("".join(decoded))
        return f"deny[{match.group('var')}] {{ "

    rewritten = _DENY_HEADER_RE.sub(_sub, src)
    return rewritten, messages


def parse(source: str) -> Program:
    """Compile Rego source into a `Program`, or raise `PolicyCompileError`."""

    # Pre-pass: pull deny messages out so the token parser doesn't have
    # to know about `:=`.
    rewritten, deny_messages = _extract_deny_messages(source)
    tokens = _tokenize(rewritten)
    cur = _Cursor(tokens)

    # `package <dotted>`
    cur.expect("ident", "package")
    pkg_parts = [cur.expect("ident").value]
    while True:
        nxt = cur.peek()
        if nxt is None or nxt.kind != "op" or nxt.value != ".":
            break
        cur.eat()
        pkg_parts.append(cur.expect("ident").value)
    package = ".".join(pkg_parts)

    allow_rules: list[AllowRule] = []
    deny_rules: list[DenyRule] = []
    deny_idx = 0

    while not cur.eof():
        tok = cur.peek()
        assert tok is not None
        if tok.kind != "ident":
            raise PolicyCompileError(
                f"line {tok.line}: expected top-level rule, got {tok.kind}({tok.value!r})"
            )

        if tok.value == "default":
            cur.eat()  # `default`
            name_tok = cur.expect("ident")
            cur.expect("op", "=")
            _parse_literal(cur)
            if name_tok.value != "allow":
                raise PolicyCompileError(
                    f"line {name_tok.line}: only `default allow = false` is supported"
                )
            continue

        if tok.value == "allow":
            cur.eat()
            body = _parse_body(cur)
            allow_rules.append(AllowRule(conditions=tuple(body)))
            continue

        if tok.value == "deny":
            cur.eat()
            cur.expect("op", "[")
            cur.expect("ident")  # message var (already extracted)
            cur.expect("op", "]")
            body = _parse_body(cur)
            if deny_idx >= len(deny_messages):
                raise PolicyCompileError(
                    f"line {tok.line}: deny rule missing `msg := \"...\"` binding"
                )
            deny_rules.append(
                DenyRule(message=deny_messages[deny_idx], conditions=tuple(body))
            )
            deny_idx += 1
            continue

        raise PolicyCompileError(
            f"line {tok.line}: expected `allow`, `deny`, or `default`, got {tok.value!r}"
        )

    return Program(
        package=package,
        allow_rules=tuple(allow_rules),
        deny_rules=tuple(deny_rules),
    )