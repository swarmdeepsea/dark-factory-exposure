"""Stage-2 ecosystem version grammars, comparison and equality (verifier-owned).

Ordered strictly by stage-2.md "Versions". Used by the verifier's tests and quarter model;
no product code is imported.
"""
from __future__ import annotations

import functools
import re

NUMBER = r"(?:0|[1-9][0-9]{0,8})"
PLAIN_RE = re.compile(rf"^({NUMBER})\.({NUMBER})\.({NUMBER})$")
WREN_RE = re.compile(
    rf"^({NUMBER})\.({NUMBER})\.({NUMBER})"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$")
HERON_RE = re.compile(
    rf"^(?:({NUMBER})!)?({NUMBER}(?:\.{NUMBER})*)"
    rf"(\.post{NUMBER}|\.dev{NUMBER}|rc{NUMBER}|a{NUMBER}|b{NUMBER})?$")
CRANE_RE = re.compile(
    rf"^(?:({NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?$")
DIGIT_RUN = re.compile(r"[0-9]+")

ECOSYSTEMS = ("plain", "wren", "heron", "crane")


class BadVersion(ValueError):
    pass


def _number(text: str) -> bool:
    return bool(re.fullmatch(NUMBER, text))


def _split_runs(part: str) -> tuple[tuple[str, int], ...]:
    """Alternating (non-digit run, numeric digit run) pairs from the left."""
    out: list[tuple[str, int]] = []
    i, n = 0, len(part)
    while i < n:
        j = i
        while j < n and not part[j].isdigit():
            j += 1
        nd = part[i:j]
        k = j
        while k < n and part[k].isdigit():
            k += 1
        d = part[j:k]
        out.append((nd, int(d) if d else 0))
        i = k
    return tuple(out)


def _parse(ecosystem: str, text: str):
    if ecosystem not in ECOSYSTEMS:
        raise BadVersion(f"unknown ecosystem {ecosystem!r}")
    if not isinstance(text, str) or len(text) > 64:
        raise BadVersion(f"invalid version text {text!r}")
    if ecosystem == "plain":
        m = PLAIN_RE.fullmatch(text)
        if not m:
            raise BadVersion(text)
        return ("plain", (int(m.group(1)), int(m.group(2)), int(m.group(3))))
    if ecosystem == "wren":
        m = WREN_RE.fullmatch(text)
        if not m:
            raise BadVersion(text)
        main = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        pre_raw, _build = m.group(4), m.group(5)
        pre = None
        if pre_raw is not None:
            ids = []
            for ident in pre_raw.split("."):
                if ident.isdigit():
                    if not _number(ident):
                        raise BadVersion(text)
                    ids.append((True, int(ident)))
                else:
                    ids.append((False, ident))
            pre = tuple(ids)
        return ("wren", main, pre)
    if ecosystem == "heron":
        m = HERON_RE.fullmatch(text)
        if not m:
            raise BadVersion(text)
        epoch = int(m.group(1)) if m.group(1) is not None else 0
        rel = tuple(int(x) for x in m.group(2).split("."))
        if not 1 <= len(rel) <= 5:
            raise BadVersion(text)
        suf = m.group(3)
        if suf is None:
            kind, num = "none", 0
        elif suf.startswith(".dev"):
            kind, num = "dev", int(suf[4:])
        elif suf.startswith(".post"):
            kind, num = "post", int(suf[5:])
        elif suf.startswith("rc"):
            kind, num = "rc", int(suf[2:])
        elif suf.startswith("a"):
            kind, num = "a", int(suf[1:])
        elif suf.startswith("b"):
            kind, num = "b", int(suf[1:])
        else:  # pragma: no cover
            raise BadVersion(text)
        return ("heron", epoch, rel, kind, num)
    m = CRANE_RE.fullmatch(text)
    if not m:
        raise BadVersion(text)
    epoch = int(m.group(1)) if m.group(1) is not None else 0
    upstream, rev_raw = m.group(2), m.group(3)
    revision = rev_raw if rev_raw is not None else "0"
    for part in (upstream, revision):
        for run in DIGIT_RUN.findall(part):
            if len(run) > 9:
                raise BadVersion(text)
    return ("crane", epoch, _split_runs(upstream), _split_runs(revision))


def valid(ecosystem: str, text: str) -> bool:
    try:
        _parse(ecosystem, text)
        return True
    except BadVersion:
        return False


def _cmp(a, b) -> int:
    return -1 if a < b else (1 if a > b else 0)


def _cmp_wren_pre(pa, pb) -> int:
    if pa is None and pb is None:
        return 0
    if pa is None:
        return 1            # no pre-release is newer
    if pb is None:
        return -1
    for ia, ib in zip(pa, pb):
        na, va = ia
        nb, vb = ib
        if na and nb:
            c = _cmp(va, vb)
        elif not na and not nb:
            c = _cmp(va, vb)
        else:
            c = 1 if na else -1   # numeric identifier newer than alphanumeric
        if c:
            return c
    return _cmp(len(pa), len(pb))


HERON_SUFFIX_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, "none": 4, "post": 5}


def _cmp_nondigit_run(a: str, b: str) -> int:
    # order: '~' < end of run < letters (string order) < '.' < '+'
    def rank(ch: str) -> int:
        if ch == "~":
            return 0
        if ch == ".":
            return 3
        if ch == "+":
            return 4
        return 2  # letter

    for i in range(max(len(a), len(b))):
        if i >= len(a):
            ra, ca = 1, None
        else:
            ca = a[i]
            ra = rank(ca)
        if i >= len(b):
            rb, cb = 1, None
        else:
            cb = b[i]
            rb = rank(cb)
        if ra != rb:
            return _cmp(ra, rb)
        if ca is not None and cb is not None and ca != cb:
            if ra == 2:  # two letters compare as strings
                return _cmp(ca, cb)
            # special chars of same rank are identical
        if (ca is None) != (cb is None):
            return _cmp(ra, rb)
        if ca is None and cb is None:
            continue
    return 0


def _cmp_parts(a, b) -> int:
    for i in range(max(len(a), len(b))):
        nd_a, d_a = a[i] if i < len(a) else ("", 0)
        nd_b, d_b = b[i] if i < len(b) else ("", 0)
        c = _cmp_nondigit_run(nd_a, nd_b)
        if c:
            return c
        c = _cmp(d_a, d_b)
        if c:
            return c
    return 0


def compare(ecosystem: str, a: str, b: str) -> int:
    pa, pb = _parse(ecosystem, a), _parse(ecosystem, b)
    if ecosystem == "plain":
        return _cmp(pa[1], pb[1])
    if ecosystem == "wren":
        c = _cmp(pa[1], pb[1])
        return c if c else _cmp_wren_pre(pa[2], pb[2])
    if ecosystem == "heron":
        if pa[1] != pb[1]:
            return _cmp(pa[1], pb[1])
        ra = pa[2] + (0,) * (5 - len(pa[2]))
        rb = pb[2] + (0,) * (5 - len(pb[2]))
        if ra != rb:
            return _cmp(ra, rb)
        sa = (HERON_SUFFIX_RANK[pa[3]], pa[4])
        sb = (HERON_SUFFIX_RANK[pb[3]], pb[4])
        return _cmp(sa, sb)
    # crane
    if pa[1] != pb[1]:
        return _cmp(pa[1], pb[1])
    c = _cmp_parts(pa[2], pb[2])
    return c if c else _cmp_parts(pa[3], pb[3])


def same(ecosystem: str, a: str, b: str) -> bool:
    return compare(ecosystem, a, b) == 0


def key(ecosystem: str, text: str):
    """Hashable key equal exactly for versions that are the same version."""
    p = _parse(ecosystem, text)
    if ecosystem == "plain":
        return ("plain", p[1])
    if ecosystem == "wren":
        return ("wren", p[1], p[2])
    if ecosystem == "heron":
        rel = p[2] + (0,) * (5 - len(p[2]))
        return ("heron", p[1], rel, HERON_SUFFIX_RANK[p[3]], p[4])
    return ("crane", p[1], p[2], p[3])


def sort_key(ecosystem: str):
    return functools.cmp_to_key(lambda a, b: compare(ecosystem, a, b))


def inside(ecosystem: str, version: str, ranges: list[dict]) -> bool:
    for r in ranges:
        intro = None if r["introduced"] is None else _parse(ecosystem, r["introduced"])
        fixed = None if r["fixed"] is None else _parse(ecosystem, r["fixed"])
        # compare parsed values directly by re-using compare on original strings
        if r["introduced"] is not None and compare(ecosystem, version, r["introduced"]) < 0:
            continue
        if r["fixed"] is not None and compare(ecosystem, version, r["fixed"]) >= 0:
            continue
        del intro, fixed
        return True
    return False
