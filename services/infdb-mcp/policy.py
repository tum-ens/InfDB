"""Conservative SELECT policy, independent of MCP and the database driver."""

import re
from dataclasses import dataclass

MAX_SQL_BYTES = 16_384
SAFE_FUNCTIONS = frozenset(
    {
        "abs",
        "avg",
        "ceil",
        "ceiling",
        "count",
        "date_part",
        "date_trunc",
        "floor",
        "length",
        "lower",
        "max",
        "min",
        "round",
        "sum",
        "upper",
    }
)
FORBIDDEN_WORDS = frozenset(
    {
        "alter",
        "analyze",
        "begin",
        "call",
        "cast",
        "comment",
        "commit",
        "copy",
        "create",
        "delete",
        "discard",
        "do",
        "drop",
        "execute",
        "explain",
        "fetch",
        "for",
        "grant",
        "insert",
        "into",
        "listen",
        "load",
        "lock",
        "merge",
        "notify",
        "prepare",
        "reindex",
        "reset",
        "revoke",
        "rollback",
        "savepoint",
        "set",
        "show",
        "truncate",
        "unlisten",
        "update",
        "vacuum",
        "with",
    }
)
# These SQL constructs can precede a parenthesized expression, not a function.
EXPRESSION_WORDS = frozenset(
    {
        "all",
        "and",
        "any",
        "as",
        "by",
        "case",
        "distinct",
        "else",
        "except",
        "exists",
        "filter",
        "from",
        "having",
        "in",
        "intersect",
        "join",
        "not",
        "on",
        "or",
        "over",
        "select",
        "some",
        "then",
        "union",
        "when",
        "where",
    }
)
# Unlike type/function names, these keywords can introduce a plain string expression.
STRING_EXPRESSION_WORDS = frozenset(
    {
        "all",
        "and",
        "between",
        "case",
        "distinct",
        "else",
        "from",
        "having",
        "in",
        "limit",
        "not",
        "offset",
        "on",
        "or",
        "select",
        "then",
        "when",
        "where",
    }
)
TOKEN = re.compile(
    r"(?P<space>\s+)|(?P<line>--[^\r\n]*)|(?P<block>/\*)"
    r"|(?P<string>'(?:[^']|'')*')|(?P<identifier>\"(?:[^\"]|\"\")*\")"
    r"|(?P<word>[A-Za-z_][A-Za-z_0-9$]*)"
    r"|(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"|(?P<symbol>::|<=|>=|<>|!=|\|\||[(),.;+*/%<>=!\-])"
)


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    start: int
    end: int


def _tokens(query):
    tokens = []
    position = 0
    while position < len(query):
        match = TOKEN.match(query, position)
        if match is None:
            raise ValueError("Unsupported SQL syntax; use a plain SELECT without casts or dollar quoting.")
        kind = match.lastgroup
        start, position = match.span()
        if kind == "block":
            depth = 1
            while depth:
                nested = query.find("/*", position)
                closing = query.find("*/", position)
                if closing < 0:
                    raise ValueError("Unclosed SQL comment.")
                if 0 <= nested < closing:
                    depth += 1
                    position = nested + 2
                else:
                    depth -= 1
                    position = closing + 2
            continue
        if kind in {"space", "line"}:
            continue
        value = match.group()
        if kind == "identifier":
            value = value[1:-1].replace('""', '"')
        elif kind == "word":
            value = value.lower()
        tokens.append(Token(kind, value, start, position))
    return tokens


def validate_select(query):
    """Return one SELECT without its optional terminator/trailing comments.

    This deliberately accepts a subset of PostgreSQL SQL, not arbitrary SQL.
    Database privileges and a READ ONLY transaction remain mandatory.
    """
    if not isinstance(query, str) or not query.strip():
        raise ValueError("SQL must be a non-empty string.")
    if len(query.encode("utf-8")) > MAX_SQL_BYTES:
        raise ValueError(f"SQL must not exceed {MAX_SQL_BYTES} bytes.")
    tokens = _tokens(query)
    if tokens and tokens[-1].kind == "symbol" and tokens[-1].value == ";":
        tokens.pop()
    if not tokens or tokens[0].kind != "word" or tokens[0].value != "select":
        raise ValueError("Only a single SELECT is supported; WITH and other statements are disabled.")
    for index, token in enumerate(tokens):
        if token.kind == "symbol" and token.value in {";", "::"}:
            raise ValueError("Multiple statements and type casts are disabled.")
        if token.kind == "word" and token.value in FORBIDDEN_WORDS:
            raise ValueError(f"SQL construct '{token.value}' is disabled.")
        if token.kind == "string" and index:
            previous = tokens[index - 1]
            before = tokens[index - 2] if index > 1 else None
            # LIKE/ILIKE can also be type names: only accept them after an expression.
            pattern_operator = (
                previous.kind == "word"
                and previous.value in {"like", "ilike"}
                and before is not None
                and (
                    before.kind in {"identifier", "number", "string"}
                    or (before.kind == "symbol" and before.value == ")")
                    or (
                        before.kind == "word"
                        and before.value not in EXPRESSION_WORDS | STRING_EXPRESSION_WORDS | {"like", "ilike"}
                    )
                )
            )
            if (
                previous.kind == "identifier"
                or (previous.kind == "word" and previous.value not in STRING_EXPRESSION_WORDS and not pattern_operator)
                or (previous.kind == "symbol" and previous.value in {")", "."})
                or (previous.kind == "word" and before is not None and before.kind == "symbol" and before.value == ".")
            ):
                raise ValueError("Typed and prefixed SQL string literals are disabled.")
        if token.value != "(" or token.kind != "symbol" or not index:
            continue
        previous = tokens[index - 1]
        if previous.kind not in {"word", "identifier"}:
            continue
        names = [previous.value]
        cursor = index - 2
        while cursor >= 1 and tokens[cursor].kind == "symbol" and tokens[cursor].value == ".":
            names.insert(0, tokens[cursor - 1].value)
            cursor -= 2
        if len(names) == 1 and previous.kind == "word" and names[0] in EXPRESSION_WORDS:
            continue
        if names[-1] not in SAFE_FUNCTIONS or (len(names) > 1 and names[:-1] != ["pg_catalog"]):
            raise ValueError("Only allowlisted pg_catalog functions are supported.")
    return query[: tokens[-1].end].strip()


def row_limit(requested, maximum):
    limit = maximum if requested is None else requested
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(f"limit must be an integer between 1 and {maximum}.")
    return limit
