"""Recursive-descent AST parser for IEC 61131-3 Structured Text (PROGRAM / FUNCTION_BLOCK)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from plc_verify_studio.st_compiler.lexer import Token, parse_iec_time_ms, tokenize_st


class ParseError(SyntaxError):
    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"Line {line}: {message}")
        self.line = line


# --- AST Node Definitions ---
@dataclass
class VarDeclaration:
    name: str
    section: str  # VAR_INPUT, VAR_OUTPUT, VAR_IN_OUT, VAR
    data_type: str
    initial_expr: Expr | None
    line: int


@dataclass
class ProgramUnit:
    unit_kind: str  # PROGRAM | FUNCTION_BLOCK
    name: str
    declarations: list[VarDeclaration] = field(default_factory=list)
    body: list[Stmt] = field(default_factory=list)
    line: int = 1


class Expr:
    line: int


@dataclass
class LiteralExpr(Expr):
    value: Any
    literal_type: str  # BOOL, INT, REAL, TIME
    line: int


@dataclass
class VarRefExpr(Expr):
    name: str
    member: str | None
    line: int


@dataclass
class UnaryExpr(Expr):
    op: str  # NOT, -
    operand: Expr
    line: int


@dataclass
class BinaryExpr(Expr):
    op: str
    left: Expr
    right: Expr
    line: int


class Stmt:
    line: int


@dataclass
class AssignStmt(Stmt):
    target: str
    expr: Expr
    line: int


@dataclass
class FbCallStmt(Stmt):
    instance_name: str
    inputs: dict[str, Expr]
    outputs: dict[str, str]
    line: int


@dataclass
class IfBranch:
    condition: Expr
    body: list[Stmt]
    line: int


@dataclass
class IfStmt(Stmt):
    branches: list[IfBranch]
    else_body: list[Stmt]
    line: int


@dataclass
class CaseBranch:
    labels: list[int]
    body: list[Stmt]
    line: int


@dataclass
class CaseStmt(Stmt):
    selector: Expr
    branches: list[CaseBranch]
    else_body: list[Stmt] | None
    line: int


# --- Parser Implementation ---
class _StParser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    @property
    def cur(self) -> Token:
        return self.tokens[self.pos]

    def peek(self, offset: int = 1) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def consume(self, kind: str | None = None, value: str | None = None) -> Token:
        tok = self.cur
        if kind is not None and tok.kind != kind:
            raise ParseError(f"Expected {kind} ({value or 'any'}), found {tok.kind} '{tok.value}'", tok.line)
        if value is not None and tok.value != value:
            raise ParseError(f"Expected '{value}', found '{tok.value}'", tok.line)
        self.pos += 1
        return tok

    def match(self, kind: str, value: str | None = None) -> bool:
        tok = self.cur
        return tok.kind == kind and (value is None or tok.value == value)

    def parse_program(self) -> ProgramUnit:
        if self.match("KEYWORD", "PROGRAM"):
            u_tok = self.consume("KEYWORD", "PROGRAM")
            end_kw = "END_PROGRAM"
        elif self.match("KEYWORD", "FUNCTION_BLOCK"):
            u_tok = self.consume("KEYWORD", "FUNCTION_BLOCK")
            end_kw = "END_FUNCTION_BLOCK"
        else:
            raise ParseError(f"Expected PROGRAM or FUNCTION_BLOCK, found '{self.cur.value}'", self.cur.line)

        name_tok = self.consume("IDENT")
        decls: list[VarDeclaration] = []

        while self.cur.kind == "KEYWORD" and self.cur.value in ("VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR"):
            sec = self.consume("KEYWORD").value
            while not self.match("KEYWORD", "END_VAR"):
                if self.cur.kind == "EOF":
                    raise ParseError(f"Missing END_VAR for {sec} block", self.cur.line)
                v_tok = self.consume("IDENT")
                self.consume("PUNCT", ":")
                type_tok = self.consume("IDENT")
                init_expr: Expr | None = None
                if self.match("OP", ":="):
                    self.consume("OP", ":=")
                    init_expr = self.parse_expr()
                self.consume("PUNCT", ";")
                decls.append(
                    VarDeclaration(
                        name=v_tok.value,
                        section=sec,
                        data_type=type_tok.value.upper(),
                        initial_expr=init_expr,
                        line=v_tok.line,
                    )
                )
            self.consume("KEYWORD", "END_VAR")

        body = self.parse_stmt_list(stop_keywords={end_kw})
        self.consume("KEYWORD", end_kw)
        if not self.match("EOF"):
            raise ParseError(f"Unexpected trailing token '{self.cur.value}' after {end_kw}", self.cur.line)

        return ProgramUnit(
            unit_kind=u_tok.value,
            name=name_tok.value,
            declarations=decls,
            body=body,
            line=u_tok.line,
        )

    def parse_stmt_list(self, stop_keywords: set[str]) -> list[Stmt]:
        stmts: list[Stmt] = []
        while self.cur.kind != "EOF":
            if self.cur.kind == "KEYWORD" and self.cur.value in stop_keywords:
                break
            # Stop inside CASE branch if next tokens look like a new integer case label `10:` or `-1:`
            if "__CASE_LABEL__" in stop_keywords and self._looks_like_case_label():
                break
            stmts.append(self.parse_stmt())
        return stmts

    def _looks_like_case_label(self) -> bool:
        idx = self.pos
        if self.tokens[idx].kind == "OP" and self.tokens[idx].value == "-":
            idx += 1
        if idx >= len(self.tokens) or self.tokens[idx].kind != "INT":
            return False
        idx += 1
        while idx < len(self.tokens) and self.tokens[idx].kind == "PUNCT" and self.tokens[idx].value == ",":
            idx += 1
            if idx < len(self.tokens) and self.tokens[idx].kind == "OP" and self.tokens[idx].value == "-":
                idx += 1
            if idx >= len(self.tokens) or self.tokens[idx].kind != "INT":
                return False
            idx += 1
        return idx < len(self.tokens) and self.tokens[idx].kind == "PUNCT" and self.tokens[idx].value == ":"

    def parse_stmt(self) -> Stmt:
        if self.match("KEYWORD", "IF"):
            return self.parse_if()
        if self.match("KEYWORD", "CASE"):
            return self.parse_case()
        if self.match("KEYWORD", "FOR") or self.match("KEYWORD", "WHILE"):
            raise ParseError(
                f"Loop statement '{self.cur.value}' is not supported in the loop-free deterministic scan-cycle ST subset",
                self.cur.line,
            )
        if self.match("IDENT"):
            id_tok = self.consume("IDENT")
            if self.match("OP", ":="):
                self.consume("OP", ":=")
                expr = self.parse_expr()
                self.consume("PUNCT", ";")
                return AssignStmt(target=id_tok.value, expr=expr, line=id_tok.line)
            if self.match("PUNCT", "("):
                return self.parse_fb_call(id_tok)
            raise ParseError(f"Expected ':=' or '(' after identifier '{id_tok.value}'", self.cur.line)
        raise ParseError(f"Unexpected token '{self.cur.value}' in statement", self.cur.line)

    def parse_fb_call(self, id_tok: Token) -> FbCallStmt:
        self.consume("PUNCT", "(")
        inputs: dict[str, Expr] = {}
        outputs: dict[str, str] = {}
        while not self.match("PUNCT", ")"):
            p_tok = self.consume("IDENT")
            if self.match("OP", ":="):
                self.consume("OP", ":=")
                inputs[p_tok.value.upper()] = self.parse_expr()
            elif self.match("OP", "=>"):
                self.consume("OP", "=>")
                t_tok = self.consume("IDENT")
                outputs[p_tok.value.upper()] = t_tok.value
            else:
                raise ParseError(f"Expected ':=' or '=>' in FB call parameter '{p_tok.value}'", self.cur.line)
            if self.match("PUNCT", ","):
                self.consume("PUNCT", ",")
            else:
                break
        self.consume("PUNCT", ")")
        self.consume("PUNCT", ";")
        return FbCallStmt(instance_name=id_tok.value, inputs=inputs, outputs=outputs, line=id_tok.line)

    def parse_if(self) -> IfStmt:
        if_tok = self.consume("KEYWORD", "IF")
        branches: list[IfBranch] = []
        cond = self.parse_expr()
        self.consume("KEYWORD", "THEN")
        body = self.parse_stmt_list({"ELSIF", "ELSE", "END_IF"})
        branches.append(IfBranch(condition=cond, body=body, line=if_tok.line))

        while self.match("KEYWORD", "ELSIF"):
            el_tok = self.consume("KEYWORD", "ELSIF")
            e_cond = self.parse_expr()
            self.consume("KEYWORD", "THEN")
            e_body = self.parse_stmt_list({"ELSIF", "ELSE", "END_IF"})
            branches.append(IfBranch(condition=e_cond, body=e_body, line=el_tok.line))

        else_body: list[Stmt] = []
        if self.match("KEYWORD", "ELSE"):
            self.consume("KEYWORD", "ELSE")
            else_body = self.parse_stmt_list({"END_IF"})
        self.consume("KEYWORD", "END_IF")
        self.consume("PUNCT", ";")
        return IfStmt(branches=branches, else_body=else_body, line=if_tok.line)

    def parse_case(self) -> CaseStmt:
        c_tok = self.consume("KEYWORD", "CASE")
        selector = self.parse_expr()
        self.consume("KEYWORD", "OF")
        branches: list[CaseBranch] = []
        else_body: list[Stmt] | None = None

        while not self.match("KEYWORD", "ELSE") and not self.match("KEYWORD", "END_CASE"):
            if self.cur.kind == "EOF":
                raise ParseError("Missing END_CASE", self.cur.line)
            b_line = self.cur.line
            labels: list[int] = []
            while True:
                sign = 1
                if self.match("OP", "-"):
                    self.consume("OP", "-")
                    sign = -1
                lbl_tok = self.consume("INT")
                labels.append(sign * int(lbl_tok.value))
                if self.match("PUNCT", ","):
                    self.consume("PUNCT", ",")
                else:
                    break
            self.consume("PUNCT", ":")
            b_stmts = self.parse_stmt_list({"ELSE", "END_CASE", "__CASE_LABEL__"})
            branches.append(CaseBranch(labels=labels, body=b_stmts, line=b_line))

        if self.match("KEYWORD", "ELSE"):
            self.consume("KEYWORD", "ELSE")
            else_body = self.parse_stmt_list({"END_CASE"})
        self.consume("KEYWORD", "END_CASE")
        self.consume("PUNCT", ";")
        return CaseStmt(selector=selector, branches=branches, else_body=else_body, line=c_tok.line)

    # --- Expression Precedence: OR -> XOR -> AND -> CMP -> ADD -> MUL -> UNARY -> PRIMARY ---
    def parse_expr(self) -> Expr:
        return self.parse_or()

    def parse_or(self) -> Expr:
        left = self.parse_xor()
        while self.match("KEYWORD", "OR"):
            op = self.consume("KEYWORD", "OR")
            left = BinaryExpr("OR", left, self.parse_xor(), op.line)
        return left

    def parse_xor(self) -> Expr:
        left = self.parse_and()
        while self.match("KEYWORD", "XOR"):
            op = self.consume("KEYWORD", "XOR")
            left = BinaryExpr("XOR", left, self.parse_and(), op.line)
        return left

    def parse_and(self) -> Expr:
        left = self.parse_cmp()
        while self.match("KEYWORD", "AND"):
            op = self.consume("KEYWORD", "AND")
            left = BinaryExpr("AND", left, self.parse_cmp(), op.line)
        return left

    def parse_cmp(self) -> Expr:
        left = self.parse_add()
        if self.cur.kind == "OP" and self.cur.value in ("=", "<>", "<", "<=", ">", ">="):
            op = self.consume("OP")
            left = BinaryExpr(op.value, left, self.parse_add(), op.line)
        return left

    def parse_add(self) -> Expr:
        left = self.parse_mul()
        while self.cur.kind == "OP" and self.cur.value in ("+", "-"):
            op = self.consume("OP")
            left = BinaryExpr(op.value, left, self.parse_mul(), op.line)
        return left

    def parse_mul(self) -> Expr:
        left = self.parse_unary()
        while (self.cur.kind == "OP" and self.cur.value in ("*", "/")) or self.match("KEYWORD", "MOD"):
            op = self.consume()
            left = BinaryExpr(op.value, left, self.parse_unary(), op.line)
        return left

    def parse_unary(self) -> Expr:
        if self.match("KEYWORD", "NOT"):
            op = self.consume("KEYWORD", "NOT")
            return UnaryExpr("NOT", self.parse_unary(), op.line)
        if self.match("OP", "-"):
            op = self.consume("OP", "-")
            return UnaryExpr("-", self.parse_unary(), op.line)
        return self.parse_primary()

    def parse_primary(self) -> Expr:
        tok = self.cur
        if self.match("KEYWORD", "TRUE"):
            self.consume()
            return LiteralExpr(True, "BOOL", tok.line)
        if self.match("KEYWORD", "FALSE"):
            self.consume()
            return LiteralExpr(False, "BOOL", tok.line)
        if self.match("INT"):
            self.consume()
            return LiteralExpr(int(tok.value), "INT", tok.line)
        if self.match("REAL"):
            self.consume()
            return LiteralExpr(float(tok.value), "REAL", tok.line)
        if self.match("TIME"):
            self.consume()
            return LiteralExpr(parse_iec_time_ms(tok.value), "TIME", tok.line)
        if self.match("IDENT"):
            id_tok = self.consume("IDENT")
            member: str | None = None
            if self.match("PUNCT", "."):
                self.consume("PUNCT", ".")
                member = self.consume("IDENT").value.upper()
            return VarRefExpr(name=id_tok.value, member=member, line=id_tok.line)
        if self.match("PUNCT", "("):
            self.consume("PUNCT", "(")
            inner = self.parse_expr()
            self.consume("PUNCT", ")")
            return inner
        raise ParseError(f"Unexpected token '{tok.value}' in expression", tok.line)


def parse_st(source: str) -> ProgramUnit:
    """Lex and parse an IEC 61131-3 ST program into a typed AST."""
    tokens = tokenize_st(source)
    return _StParser(tokens).parse_program()
