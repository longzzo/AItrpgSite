"""rules/ruleset.md 파서.

사람이 편집하는 마크다운에서 두 가지를 읽는다:
- `- key: value` 불릿 → 스칼라/목록/수식 문자열
- 마크다운 표 → 행 dict 목록 (섹션과 무관하게 헤더 구성으로 식별)

수식은 ast 기반 화이트리스트 평가기(safe_eval)로만 계산한다.
"""

from __future__ import annotations

import ast
import operator
import re
from pathlib import Path
from typing import Any

KV_RE = re.compile(r"^\s*[-*]\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*(.+?)\s*$")
TABLE_ROW_RE = re.compile(r"^\s*\|(.+)\|\s*$")
TABLE_SEP_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}
_UNARY_OPS = {ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expr: str, variables: dict[str, int | float]) -> int | float:
    """+ - * // / % 와 선언된 변수만 허용하는 수식 평가기."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise ValueError(f"수식 문법 오류: {expr!r}") from e

    def ev(node: ast.AST) -> int | float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            return _BIN_OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in variables:
                return variables[node.id]
            raise ValueError(f"수식에 선언되지 않은 변수: {node.id!r} in {expr!r}")
        raise ValueError(f"수식에 허용되지 않는 구문: {expr!r}")

    return ev(tree)


def _coerce(value: str) -> Any:
    """불릿 값 문자열 → int/float/목록/문자열."""
    v = value.strip()
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    if "," in v:
        return [_coerce(part) for part in v.split(",")]
    return v


def parse_ruleset_md(path: str | Path) -> dict[str, Any]:
    """ruleset.md → {'values': {key: value}, 'tables': [ {headers, rows} ]}"""
    text = Path(path).read_text(encoding="utf-8")
    values: dict[str, Any] = {}
    tables: list[dict[str, Any]] = []

    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        kv = KV_RE.match(line)
        if kv:
            values[kv.group(1)] = _coerce(kv.group(2))
            i += 1
            continue
        if TABLE_ROW_RE.match(line) and i + 1 < len(lines) and TABLE_SEP_RE.match(lines[i + 1]):
            headers = [h.strip() for h in TABLE_ROW_RE.match(line).group(1).split("|")]
            rows: list[dict[str, Any]] = []
            i += 2
            while i < len(lines) and TABLE_ROW_RE.match(lines[i]):
                cells = [c.strip() for c in TABLE_ROW_RE.match(lines[i]).group(1).split("|")]
                if len(cells) == len(headers):
                    rows.append({h: _coerce(c) for h, c in zip(headers, cells)})
                i += 1
            tables.append({"headers": headers, "rows": rows})
            continue
        i += 1

    return {"values": values, "tables": tables}


def find_table(parsed: dict[str, Any], required_headers: set[str]) -> list[dict[str, Any]]:
    """헤더 구성이 맞는 첫 표의 행들을 반환. 없으면 ValueError."""
    for t in parsed["tables"]:
        if required_headers.issubset(set(t["headers"])):
            return t["rows"]
    raise ValueError(f"룰셋에 필요한 표가 없음 (헤더: {sorted(required_headers)})")
