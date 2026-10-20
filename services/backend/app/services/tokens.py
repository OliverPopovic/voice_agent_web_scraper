"""Token counting with the embedding model's tokenizer (cl100k_base), cached in the image."""

from __future__ import annotations

from functools import lru_cache

import tiktoken

from app.config import TOKENIZER


@lru_cache
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding(TOKENIZER)


def count_tokens(text: str) -> int:
    return len(_encoding().encode(text, disallowed_special=()))


def split_by_tokens(text: str, max_tokens: int) -> list[str]:
    """Last-resort split of text that has no usable sentence boundaries."""
    tokens = _encoding().encode(text, disallowed_special=())
    return [_encoding().decode(tokens[i : i + max_tokens]) for i in range(0, len(tokens), max_tokens)]
