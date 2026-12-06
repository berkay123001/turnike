"""Neutralise tokenizer control strings in untrusted prompt text (security review 2026-10-15, H1).

Karar tokenises the templated prompt with special-token parsing on, so a literal `<|im_end|>` or
`<|im_start|>assistant` inside MR text (or inside a pointer candidate line) would become a real chat
control token and could close the user turn or forge an assistant turn. Before a text or a schema
reaches the backend, every added/special token string of the backend's tokenizer (plus a generic
`<|...|>` / `<think>`-style fallback, used as well when the backend has no tokenizer) gets a WORD
JOINER (U+2060) after its first character: the text still reads the same, but it no longer matches
any token string, so it is tokenised as ordinary characters. Text without such strings is unchanged,
so the prompt for normal input is byte-identical to the training format.

server/karar.py is a pinned published file (tests/test_karar_keys.py), so the guard lives here and is
applied in server/model.py before every backend call.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Iterable, Mapping

WORD_JOINER = "\u2060"
FALLBACK = r"<\|[A-Za-z0-9_]{1,40}\|>|</?(?:think|tool_call|tool_response|tts_[a-z_]{1,30})>"
MAX_PASSES = 4


def control_strings(tok: Any) -> frozenset[str]:
    """Every added and special token string of a Hugging Face tokenizer (empty for None)."""
    if tok is None:
        return frozenset()
    added = getattr(tok, "added_tokens_decoder", None) or {}
    names = {str(getattr(token, "content", token)) for token in added.values()}
    names |= {str(name) for name in (getattr(tok, "all_special_tokens", None) or ())}
    return frozenset(name for name in names if len(name) >= 2)


@lru_cache(maxsize=8)
def _pattern(strings: frozenset[str]) -> re.Pattern[str]:
    exact = [re.escape(s) for s in sorted(strings, key=lambda s: (-len(s), s))]
    return re.compile("|".join([*exact, FALLBACK]))


def _break(match: re.Match[str]) -> str:
    token = match.group(0)
    return token[0] + WORD_JOINER + token[1:]


def neutralise(text: str, strings: Iterable[str] = frozenset()) -> str:
    """`text` with every control-token string broken by a WORD JOINER (repeated to a fixed point)."""
    pattern = _pattern(frozenset(strings))
    out = str(text)
    for _ in range(MAX_PASSES):
        new = pattern.sub(_break, out)
        if new == out:
            return new
        out = new
    return out


def _question(spec: Any, strings: frozenset[str]) -> Any:
    if not isinstance(spec, Mapping):
        return spec
    criteria = spec.get("criteria")
    clean_criteria = ({k: neutralise(str(v), strings) for k, v in criteria.items()}
                      if isinstance(criteria, Mapping) else criteria)
    instructions = spec.get("instructions")
    return {**spec,
            **({"instructions": neutralise(instructions, strings)} if isinstance(instructions, str) else {}),
            **({"criteria": clean_criteria} if "criteria" in spec else {})}


def neutralise_schema(schema: Mapping[str, Any], strings: Iterable[str] = frozenset()) -> dict[str, Any]:
    """A copy of a Karar schema whose question texts and option descriptions are neutralised."""
    frozen = frozenset(strings)
    return {key: _question(spec, frozen) for key, spec in schema.items()}
