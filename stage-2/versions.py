"""Stage-2 ecosystem version grammars and total orders (plain, wren, heron, crane).

`order_key(ecosystem, text)` returns an opaque, comparable key; two versions are the
same version exactly when their keys are equal. Raises ValueError for invalid text.
"""
from __future__ import annotations

import functools
import re

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
ECOSYSTEM_SET = frozenset(ECOSYSTEMS)
LONGEST = 64

_N = r"(?:0|[1-9][0-9]{0,8})"
_PLAIN = re.compile(rf"({_N})\.({_N})\.({_N})")
_WREN = re.compile(rf"({_N})\.({_N})\.({_N})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
                   r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_HERON = re.compile(rf"(?:({_N})!)?({_N}(?:\.{_N}){{0,4}})"
                    rf"(?:(a|b|rc)({_N})|\.(post|dev)({_N}))?")
_CRANE = re.compile(rf"(?:({_N}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_HERON_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
_CRANE_END = ((0,), 0)


def _plain(text: str):
    found = _PLAIN.fullmatch(text)
    if not found:
        raise ValueError(f"not a plain version: {text!r}")
    return tuple(int(part) for part in found.groups())


def _wren(text: str):
    found = _WREN.fullmatch(text)
    if not found:
        raise ValueError(f"not a wren version: {text!r}")
    core = tuple(int(n) for n in found.groups()[:3])
    pre_text = found[4]
    if pre_text is None:
        return core, 1, ()
    identifiers = []
    for identifier in pre_text.split("."):
        if identifier.isdigit():
            if not re.fullmatch(_N, identifier):
                raise ValueError(f"not a wren version: {text!r}")
            identifiers.append((1, int(identifier)))
        else:
            identifiers.append((0, identifier))
    return core, 0, tuple(identifiers)


def _heron(text: str):
    found = _HERON.fullmatch(text)
    if not found:
        raise ValueError(f"not a heron version: {text!r}")
    epoch, release, pre, pre_n, other, other_n = found.groups()
    numbers = [int(n) for n in release.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    kind, number = (pre, pre_n) if pre else (other, other_n)
    return int(epoch or 0), tuple(numbers), _HERON_RANK[kind], int(number or 0)


def _crane_weight(char: str) -> int:
    return {"~": -1, ".": 300, "+": 301}.get(char, ord(char))


def _crane_part(text: str):
    runs = [((*map(_crane_weight, letters), 0), int(digits or 0))
            for letters, digits in re.findall(r"([^0-9]*)([0-9]*)", text)
            if letters or digits]
    return (*runs, _CRANE_END)


def _crane(text: str):
    found = _CRANE.fullmatch(text)
    if not found or re.search(r"[0-9]{10}", text):
        raise ValueError(f"not a crane version: {text!r}")
    epoch, upstream, revision = found.groups()
    return int(epoch or 0), _crane_part(upstream), _crane_part(revision or "0")


_PARSERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


@functools.lru_cache(maxsize=None)
def order_key(ecosystem: str, text: str):
    if ecosystem not in _PARSERS or not isinstance(text, str) or not text.isascii() \
            or len(text) > LONGEST:
        raise ValueError(f"not a {ecosystem} version: {text!r}")
    return _PARSERS[ecosystem](text)


def same_version(ecosystem: str, a: str, b: str) -> bool:
    return order_key(ecosystem, a) == order_key(ecosystem, b)
