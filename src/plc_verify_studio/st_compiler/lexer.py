"""IEC 61131-3 Structured Text (ST) Lexer with line/column tracking and IEC TIME literal parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass

KEYWORDS: frozenset[str] = frozenset(
    {
        "PROGRAM",
        "END_PROGRAM",
        "FUNCTION_BLOCK",
        "END_FUNCTION_BLOCK",
        "VAR_INPUT",
        "VAR_OUTPUT",
        "VAR_IN_OUT",
        "VAR",
        "END_VAR",
        "IF",
        "THEN",
        "ELSIF",
        "ELSE",
        "END_IF",
        "CASE",
        "OF",
        "END_CASE",
        "FOR",
        "TO",
        "BY",
        "DO",
        "END_FOR",
        "WHILE",
        "END_WHILE",
        "AND",
        "OR",
        "XOR",
        "NOT",
        "MOD",
        "TRUE",
        "FALSE",
    }
)

TIME_LITERAL_RE = re.compile(
    r"^(?:T|TIME)#(?:(\d+(?:\.\d+)?)d)?(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Token:
    kind: str  # KEYWORD, IDENT, INT, REAL, TIME, OP, PUNCT, EOF
    value: str
    line: int
    col: int
    start: int = 0
    end: int = 0


class LexerError(SyntaxError):
    def __init__(self, message: str, line: int, col: int) -> None:
        super().__init__(f"Line {line}, col {col}: {message}")
        self.line = line
        self.col = col


def parse_iec_time_ms(text: str) -> int:
    """Convert an IEC 61131-3 TIME literal (e.g. T#50ms, T#2s, T#1m30s) to integer milliseconds."""
    m = TIME_LITERAL_RE.match(text.strip())
    if not m or not any(m.groups()):
        raise ValueError(f"Invalid IEC TIME literal: {text}")
    days, hours, mins, secs, msecs = (float(g) if g else 0.0 for g in m.groups())
    total_ms = (((days * 24.0 + hours) * 60.0 + mins) * 60.0 + secs) * 1000.0 + msecs
    return int(round(total_ms))


def tokenize_st(source: str) -> list[Token]:
    """Tokenize IEC 61131-3 Structured Text source code into a flat token stream."""
    tokens: list[Token] = []
    n = len(source)
    i = 0
    line = 1
    col = 1

    def advance(k: int = 1) -> None:
        nonlocal i, line, col
        for _ in range(k):
            if i < n:
                if source[i] == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                i += 1

    while i < n:
        ch = source[i]

        # Whitespace
        if ch in " \t\r\n":
            advance()
            continue

        # Single-line comment // ...
        if source.startswith("//", i):
            while i < n and source[i] != "\n":
                advance()
            continue

        # Multi-line block comment (* ... *)
        if source.startswith("(*", i):
            start_line, start_col = line, col
            advance(2)
            closed = False
            while i < n:
                if source.startswith("*)", i):
                    advance(2)
                    closed = True
                    break
                advance()
            if not closed:
                raise LexerError("Unterminated block comment '(*'", start_line, start_col)
            continue

        start_line, start_col, start_idx = line, col, i

        # Two-character operators
        two = source[i : i + 2]
        if two in (":=", "=>", "<=", ">=", "<>", ".."):
            tokens.append(Token("OP", two, start_line, start_col, start_idx, start_idx + 2))
            advance(2)
            continue

        # Single-character operators & punctuation
        if ch in "+-*/=<>":
            tokens.append(Token("OP", ch, start_line, start_col, start_idx, start_idx + 1))
            advance()
            continue
        if ch in "():;,.":
            tokens.append(Token("PUNCT", ch, start_line, start_col, start_idx, start_idx + 1))
            advance()
            continue

        # IEC TIME literal (T#... or TIME#...)
        if (ch in "tT") and (source[i : i + 2].upper() == "T#" or source[i : i + 5].upper() == "TIME#"):
            j = i
            while j < n and (source[j].isalnum() or source[j] in "#._"):
                j += 1
            lit = source[i:j]
            m_time = TIME_LITERAL_RE.match(lit)
            if not m_time or not any(m_time.groups()):
                raise LexerError(f"Malformed IEC TIME literal '{lit}'", start_line, start_col)
            tokens.append(Token("TIME", lit, start_line, start_col, start_idx, j))
            advance(j - i)
            continue

        # Numeric literal (INT or REAL)
        if ch.isdigit():
            j = i
            has_dot = False
            while j < n and (source[j].isdigit() or (source[j] == "." and not has_dot and not source.startswith("..", j))):
                if source[j] == ".":
                    has_dot = True
                j += 1
            num_str = source[i:j]
            tokens.append(Token("REAL" if has_dot else "INT", num_str, start_line, start_col, start_idx, j))
            advance(j - i)
            continue

        # Identifier or Keyword
        if ch.isalpha() or ch == "_":
            j = i
            while j < n and (source[j].isalnum() or source[j] == "_"):
                j += 1
            word = source[i:j]
            upper = word.upper()
            if upper in KEYWORDS:
                tokens.append(Token("KEYWORD", upper, start_line, start_col, start_idx, j))
            else:
                tokens.append(Token("IDENT", word, start_line, start_col, start_idx, j))
            advance(j - i)
            continue

        raise LexerError(f"Unexpected character '{ch}'", start_line, start_col)

    tokens.append(Token("EOF", "", line, col, n, n))
    return tokens
