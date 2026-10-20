"""`chunk_page` — structure-first, token-bounded chunking with source-context prefixes (chunker-v1).

1. Markdown is parsed into blocks: headings, paragraphs, lists, tables (with footnotes).
   A paragraph that is only a question (e.g. "**Can I park?**") acts as a heading.
2. Leaf sections (content under one heading) are grouped into parent sections by their
   level-1/level-2 heading path; oversized parents are split at section/block boundaries.
3. Each leaf section is packed into child chunks (target CHUNK_TARGET_TOKENS). The bound
   CHUNK_MAX_TOKENS applies to the final serialized text: "<prefix>\n\n<body>".
   Chunks never span headings, so a question always travels with its answer: the question is
   part of the heading path and therefore repeated in every chunk's prefix.
4. Oversized blocks are split at natural boundaries: tables by row groups (header, units and
   footnotes repeated; rows that cannot fit are flagged), lists by items (lead-in repeated),
   prose by sentences with up to CHUNK_OVERLAP_TOKENS of sentence overlap.
Nothing is summarised or generated; the output is deterministic for a given input.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from app.services.tokens import count_tokens, split_by_tokens

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_LIST_RE = re.compile(r"^\s*(?:[*+\-•]|\d+[.)])\s+")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
_FOOTNOTE_RE = re.compile(r"^\s*(?:\*(?!\*)|†|‡|¹|²|³|Note[s]?\b)")
_QUESTION_PARA_RE = re.compile(r"^\s*(?:\*\*|__)?\s*(?:Q[:.]\s*)?(.{3,200}\?)\s*(?:\*\*|__)?\s*$")
_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+(?=[A-ZÀ-ÖØ-Þ0-9\"'(])")
_EMPHASIS_RE = re.compile(r"(\*\*|__)(.+?)\1")

QUESTION_LEVEL = 7  # deeper than any Markdown heading


@dataclass
class Block:
    kind: str  # heading | paragraph | list | table
    lines: list[str]
    level: int = 0  # headings only
    footnotes: list[str] = field(default_factory=list)  # tables only
    lead_in: str | None = None  # lists only

    @property
    def text(self) -> str:
        body = "\n".join(self.lines)
        if self.footnotes:
            body += "\n" + "\n".join(self.footnotes)
        return body


@dataclass
class LeafSection:
    heading_path: list[tuple[int, str]]  # (level, text)
    blocks: list[Block]

    @property
    def path_texts(self) -> list[str]:
        return [text for _, text in self.heading_path]

    def render(self, include_heading: bool = True) -> str:
        parts: list[str] = []
        if include_heading and self.heading_path:
            level, text = self.heading_path[-1]
            parts.append(f"{'#' * min(level, 6)} {text}" if level <= 6 else text)
        parts.extend(block.text for block in self.blocks)
        return "\n".join(part for part in parts if part)


@dataclass
class ChunkDraft:
    ordinal: int
    prefix: str
    raw_text: str
    contextualized_text: str
    token_count: int
    content_hash: str
    heading_path: list[str]
    flags: list[str] = field(default_factory=list)


@dataclass
class ParentDraft:
    ordinal: int
    heading_path: list[str]
    text: str
    token_count: int
    chunks: list[ChunkDraft] = field(default_factory=list)


@dataclass(frozen=True)
class ChunkingParams:
    target_tokens: int = 350
    max_tokens: int = 450
    overlap_tokens: int = 40
    parent_target_tokens: int = 800
    parent_max_tokens: int = 1200


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _plain(text: str) -> str:
    return _EMPHASIS_RE.sub(r"\2", text).strip()


def parse_blocks(markdown: str) -> list[Block]:
    lines = [line.rstrip() for line in markdown.replace("\r\n", "\n").split("\n")]
    blocks: list[Block] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        heading = _HEADING_RE.match(stripped)
        if heading:
            blocks.append(Block("heading", [_plain(heading.group(2))], level=len(heading.group(1))))
            i += 1
            continue
        if "|" in stripped and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            table = [stripped, lines[i + 1].strip()]
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                table.append(lines[i].strip())
                i += 1
            footnotes: list[str] = []
            while i < len(lines) and lines[i].strip() and _FOOTNOTE_RE.match(lines[i]) and len(lines[i]) < 400:
                footnotes.append(lines[i].strip())
                i += 1
            blocks.append(Block("table", table, footnotes=footnotes))
            continue
        if _LIST_RE.match(line):
            items: list[str] = []
            while i < len(lines) and lines[i].strip() and (_LIST_RE.match(lines[i]) or lines[i].startswith("   ")):
                items.append(lines[i].rstrip())
                i += 1
            # Lists separated only by blank lines continue the same list.
            while i < len(lines):
                j = i
                while j < len(lines) and not lines[j].strip():
                    j += 1
                if j < len(lines) and _LIST_RE.match(lines[j]) and j - i <= 1:
                    i = j
                    while i < len(lines) and lines[i].strip() and _LIST_RE.match(lines[i]):
                        items.append(lines[i].rstrip())
                        i += 1
                else:
                    break
            lead_in = None
            if blocks and blocks[-1].kind == "paragraph" and blocks[-1].lines[-1].rstrip().endswith(":"):
                lead_in = blocks[-1].lines[-1].strip()
            blocks.append(Block("list", [item.strip() for item in items], lead_in=lead_in))
            continue
        question = _QUESTION_PARA_RE.match(stripped)
        if question and (stripped.startswith(("**", "__", "Q:", "Q.")) or stripped.endswith(("?**", "?__"))):
            blocks.append(Block("heading", [_plain(question.group(1))], level=QUESTION_LEVEL))
            i += 1
            continue
        blocks.append(Block("paragraph", [stripped]))
        i += 1
    return blocks


def build_sections(blocks: list[Block]) -> list[LeafSection]:
    sections: list[LeafSection] = []
    stack: list[tuple[int, str]] = []
    current = LeafSection([], [])
    for block in blocks:
        if block.kind == "heading":
            if current.blocks:
                sections.append(current)
            while stack and stack[-1][0] >= block.level:
                stack.pop()
            stack.append((block.level, block.lines[0]))
            current = LeafSection(list(stack), [])
        else:
            current.blocks.append(block)
    if current.blocks:
        sections.append(current)
    return sections


# ---------------------------------------------------------------------------
# Chunk packing
# ---------------------------------------------------------------------------


def make_prefix(source_name: str, page_title: str | None, heading_path: list[str]) -> str:
    parts: list[str] = []
    for part in [source_name, *(heading_path or ([page_title] if page_title else []))]:
        cleaned = (part or "").strip()
        if cleaned and (not parts or parts[-1].casefold() != cleaned.casefold()):
            parts.append(cleaned)
    return " > ".join(parts)


def _serialize(prefix: str, body: str) -> str:
    return f"{prefix}\n\n{body}" if prefix else body


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_RE.split(text) if part.strip()]


class _Packer:
    def __init__(self, prefix: str, params: ChunkingParams) -> None:
        self.prefix = prefix
        self.params = params
        self.chunks: list[tuple[str, list[str]]] = []  # (body, flags)
        self.parts: list[str] = []
        self.flags: list[str] = []
        self.last_kind: str | None = None

    def tokens(self, parts: list[str]) -> int:
        return count_tokens(_serialize(self.prefix, "\n".join(parts)))

    def fits(self, parts: list[str], limit: int) -> bool:
        return self.tokens(parts) <= limit

    def flush(self) -> None:
        if self.parts:
            self.chunks.append(("\n".join(self.parts), sorted(set(self.flags))))
        self.parts, self.flags = [], []

    def add_piece(self, text: str, kind: str, flags: list[str] | None = None) -> None:
        """Add a piece that is known to fit within max on its own."""
        candidate = self.parts + [text]
        if self.parts and not self.fits(candidate, self.params.target_tokens):
            previous_kind = self.last_kind
            previous_parts = self.parts
            self.flush()
            if kind == "paragraph" and previous_kind == "paragraph":
                overlap = self._overlap(previous_parts[-1])
                if overlap and self.fits([overlap, text], self.params.max_tokens):
                    self.parts.append(overlap)
                    self.flags.append("overlap")
        self.parts.append(text)
        self.flags.extend(flags or [])
        self.last_kind = kind

    def _overlap(self, previous: str) -> str | None:
        """Trailing sentences of the previous prose piece, up to the overlap budget."""
        if self.params.overlap_tokens <= 0:
            return None
        picked: list[str] = []
        for sentence in reversed(_sentences(previous)):
            if count_tokens(" ".join([sentence, *picked])) > self.params.overlap_tokens:
                break
            picked.insert(0, sentence)
        return " ".join(picked) if picked else None

    def body_budget_ok(self, text: str) -> bool:
        return self.fits([text], self.params.max_tokens)

    # -- oversized blocks -------------------------------------------------------------

    def add_paragraph(self, text: str) -> None:
        if self.body_budget_ok(text):
            self.add_piece(text, "paragraph")
            return
        sentences = _sentences(text)
        piece: list[str] = []
        for sentence in sentences:
            if not self.body_budget_ok(sentence):
                if piece:
                    self.add_piece(" ".join(piece), "paragraph")
                    piece = []
                budget = max(32, self.params.max_tokens - count_tokens(_serialize(self.prefix, "")) - 8)
                for part in split_by_tokens(sentence, budget):
                    self.add_piece(part, "paragraph", ["hard_split"])
                continue
            if piece and not self.fits([" ".join(piece + [sentence])], self.params.target_tokens):
                self.add_piece(" ".join(piece), "paragraph")
                piece = []
            piece.append(sentence)
        if piece:
            self.add_piece(" ".join(piece), "paragraph")

    def add_list(self, block: Block) -> None:
        if self.body_budget_ok(block.text):
            self.add_piece(block.text, "list")
            return
        # Split at item boundaries; every part carries the lead-in ("To book:") as context.
        lead = block.lead_in
        first_header: list[str] = []
        if lead and self.parts and self.parts[-1] == lead:
            self.parts.pop()  # the lead-in travels with the first group instead of standing alone
            first_header = [lead]
        self.flush()
        continued = [f"{lead} (continued)"] if lead else []
        group: list[str] = []
        first = True
        for item in block.lines:
            header = first_header if first else continued
            if group and not self.fits(["\n".join(header + group + [item])], self.params.target_tokens):
                self._emit_list_group(header + group)
                first = False
                group = []
            group.append(item)
        if group:
            self._emit_list_group((first_header if first else continued) + group)

    def _emit_list_group(self, lines: list[str]) -> None:
        text = "\n".join(lines)
        if not self.body_budget_ok(text):
            for line in lines:
                self.add_paragraph(line)
            return
        self.flush()
        self.add_piece(text, "list", ["list_split"])

    def add_table(self, block: Block) -> None:
        if self.body_budget_ok(block.text):
            self.add_piece(block.text, "table")
            return
        header = block.lines[:2]
        rows = block.lines[2:]
        footer = block.footnotes
        group: list[str] = []
        for row in rows:
            candidate = header + group + [row] + footer
            if group and not self.fits(["\n".join(candidate)], self.params.max_tokens):
                self._emit_table(header + group + footer, [])
                group = []
            group.append(row)
            if len(group) == 1 and not self.fits(["\n".join(header + group + footer)], self.params.max_tokens):
                # A single row cannot fit with header and footnotes: keep it, flagged, never drop columns.
                if self.fits(["\n".join(header + group)], self.params.max_tokens):
                    self._emit_table(header + group, ["table_row_oversize"])
                else:
                    self.flush()
                    self.add_paragraph(row)
                    self.flags.append("table_row_oversize")
                group = []
        if group:
            self._emit_table(header + group + footer, [])

    def _emit_table(self, lines: list[str], flags: list[str]) -> None:
        self.flush()
        self.add_piece("\n".join(lines), "table", ["table_split", *flags])
        self.flush()

    def add_block(self, block: Block) -> None:
        if block.kind == "table":
            self.add_table(block)
        elif block.kind == "list":
            self.add_list(block)
        else:
            self.add_paragraph(block.text)


def _chunk_section(section: LeafSection, prefix: str, params: ChunkingParams) -> list[tuple[str, list[str]]]:
    packer = _Packer(prefix, params)
    for block in section.blocks:
        packer.add_block(block)
    packer.flush()
    return packer.chunks


def _group_parents(sections: list[LeafSection]) -> list[list[LeafSection]]:
    """Consecutive leaf sections sharing their level-1/level-2 heading path form one parent."""
    groups: list[list[LeafSection]] = []
    last_key: tuple[str, ...] | None = None
    for section in sections:
        key = tuple(text for level, text in section.heading_path if level <= 2)
        if groups and key == last_key:
            groups[-1].append(section)
        else:
            groups.append([section])
            last_key = key
    return groups


def _split_parent(group: list[LeafSection], params: ChunkingParams) -> list[list[LeafSection]]:
    total = count_tokens("\n\n".join(s.render() for s in group))
    if total <= params.parent_max_tokens:
        return [group]
    parts: list[list[LeafSection]] = []
    current: list[LeafSection] = []
    for section in group:
        candidate = current + [section]
        if current and count_tokens("\n\n".join(s.render() for s in candidate)) > params.parent_target_tokens:
            parts.append(current)
            current = []
        current.append(section)
    if current:
        parts.append(current)
    # A single leaf section can still exceed the parent maximum: split it at block boundaries.
    final: list[list[LeafSection]] = []
    for part in parts:
        if len(part) == 1 and count_tokens(part[0].render()) > params.parent_max_tokens:
            section = part[0]
            current_blocks: list[Block] = []
            for block in section.blocks:
                candidate = LeafSection(section.heading_path, current_blocks + [block])
                if current_blocks and count_tokens(candidate.render()) > params.parent_target_tokens:
                    final.append([LeafSection(section.heading_path, current_blocks)])
                    current_blocks = []
                current_blocks.append(block)
            if current_blocks:
                final.append([LeafSection(section.heading_path, current_blocks)])
        else:
            final.append(part)
    return final


def chunk_page(
    markdown: str,
    *,
    source_name: str,
    page_title: str | None,
    params: ChunkingParams = ChunkingParams(),
) -> list[ParentDraft]:
    sections = build_sections(parse_blocks(markdown))
    parents: list[ParentDraft] = []
    for group in _group_parents(sections):
        for part in _split_parent(group, params):
            group_path = [text for level, text in part[0].heading_path if level <= 2]
            parent_text = "\n\n".join(section.render() for section in part).strip()
            if not parent_text:
                continue
            parent = ParentDraft(
                ordinal=len(parents),
                heading_path=group_path or ([page_title] if page_title else []),
                text=parent_text,
                token_count=count_tokens(parent_text),
            )
            for section in part:
                prefix = make_prefix(source_name, page_title, section.path_texts)
                for body, flags in _chunk_section(section, prefix, params):
                    contextualized = _serialize(prefix, body)
                    parent.chunks.append(
                        ChunkDraft(
                            ordinal=len(parent.chunks),
                            prefix=prefix,
                            raw_text=body,
                            contextualized_text=contextualized,
                            token_count=count_tokens(contextualized),
                            content_hash=hashlib.sha256(contextualized.encode("utf-8")).hexdigest(),
                            heading_path=section.path_texts,
                            flags=flags,
                        )
                    )
            if parent.chunks:
                parents.append(parent)
    return parents
