"""마크다운 청커: 헤딩 단위로 나누고, 긴 섹션은 문단 경계에서 재분할한다."""

from __future__ import annotations

import re
from dataclasses import dataclass

HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")


@dataclass
class Chunk:
    title: str      # "문서명 > 섹션"
    content: str


def chunk_markdown(text: str, doc_title: str, max_chars: int = 1200) -> list[Chunk]:
    """헤딩(#, ##, ###) 경계로 섹션을 나눈 뒤 max_chars를 넘으면 문단 단위로 쪼갠다."""
    sections: list[tuple[str, list[str]]] = []
    current_title = doc_title
    current_lines: list[str] = []
    for line in text.splitlines():
        m = HEADING_RE.match(line)
        if m:
            if current_lines and any(l.strip() for l in current_lines):
                sections.append((current_title, current_lines))
            current_title = f"{doc_title} > {m.group(2).strip()}"
            current_lines = []
        else:
            current_lines.append(line)
    if current_lines and any(l.strip() for l in current_lines):
        sections.append((current_title, current_lines))

    chunks: list[Chunk] = []
    for title, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        for piece in _split_long(body, max_chars):
            chunks.append(Chunk(title=title, content=piece))
    return chunks


def _split_long(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    out: list[str] = []
    buf: list[str] = []
    size = 0
    for para in text.split("\n\n"):
        p = para.strip()
        if not p:
            continue
        if size + len(p) > max_chars and buf:
            out.append("\n\n".join(buf))
            buf, size = [], 0
        # 문단 하나가 max를 넘으면 강제로 자른다
        while len(p) > max_chars:
            out.append(p[:max_chars])
            p = p[max_chars:]
        if p:
            buf.append(p)
            size += len(p) + 2
    if buf:
        out.append("\n\n".join(buf))
    return out
