#!/usr/bin/env python3
"""Routine PR review of the added diff of .flix files.

Usage: pr_review.py <base-ref> <head-ref>   (prints a markdown comment body)

The comment starts with a hidden marker, used to find and update the previous
comment. It is `DEFAULT_MARKER` unless the PR_REVIEW_MARKER environment variable
is set (the action sets it from its `marker` input).

The output is checked by a human, so the script prefers reporting too much over
missing something: it does not parse Flix, it only looks at `def` keywords and at
the added lines as they are.

1. Effectful functions. The aim is to spot effects that were added without need.
   A top-level def must declare its effect, so adding one always changes the
   signature, which lies between the def's `def` keyword and the next `def`. Each
   added line is therefore attributed to the nearest `def` before it (several, if
   they share that line), plus every less indented `def` above it (the likely
   enclosing functions, reported as a superset). Deleted lines are ignored: a
   removed effect is not a concern.
2. Unsafe constructs. `unchecked_cast`, `bug!` and `unreachable!` are counted on the
   added lines as written, including in comments and strings.
"""
import bisect
import os
import re
import subprocess
import sys

DEFAULT_MARKER = "<!-- flix-pr-review -->"
MARKER = os.environ.get("PR_REVIEW_MARKER") or DEFAULT_MARKER
FORBIDDEN = ["unchecked_cast", "bug!", "unreachable!", "unsafe"]
# names ending in "!" end there; others must not continue as a longer identifier
FORBIDDEN_RES = {
    k: re.compile(r"(?<![\w$])" + re.escape(k) + ("" if k.endswith("!") else r"(?![\w$'])"))
    for k in FORBIDDEN
}
# Every `def` keyword, wherever it is (also several per line, or with the name on
# the next line). One inside a comment or string only adds a spurious entry.
DEF_RE = re.compile(r"(?<![\w$'])def\s+([A-Za-z_][\w$']*)")


def git(*args):
    # Not the locale encoding (cp932 on Japanese Windows). "replace" keeps a stray
    # non-UTF-8 file reviewable instead of crashing; its ASCII tokens survive intact.
    # Decoded from bytes, not via text mode: that would turn a lone CR into a line break.
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout.decode("utf-8", errors="replace")


C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def header_path(name):
    """Path of a `+++ ` header's file name, or None for /dev/null.

    git appends a tab to names containing a space, and C-quotes names with tabs,
    quotes, backslashes or control characters even with core.quotePath=false.
    """
    if name.startswith('"'):
        raw, i = bytearray(), 1
        while name[i] != '"':
            if name[i] != "\\":
                raw += name[i].encode()
                i += 1
            elif name[i + 1] in "01234567":
                raw.append(int(name[i + 1:i + 4], 8))
                i += 4
            else:
                raw.append(C_ESCAPES[name[i + 1]])
                i += 2
        name = raw.decode()
    else:
        name = name.removesuffix("\t")
    return name[2:] if name.startswith("b/") else None


def parse_diff(base, head):
    """Return {path: {line_no: text}} for lines added to .flix files in the head."""
    out = git("-c", "core.quotePath=false", "diff", "-U0", "--no-color", f"{base}...{head}", "--", "*.flix")
    result, path, new_ln = {}, None, 0
    in_header = False  # "+++"/"---" are file headers only between "diff --git" and the first "@@"
    for line in out.split("\n"):  # not splitlines(): git numbers lines by LF only
        line = line.removesuffix("\r")
        if line.startswith("diff --git "):
            in_header, path = True, None
        elif in_header and line.startswith("+++ "):
            path = header_path(line[4:])
            if path:
                result.setdefault(path, {})
        elif line.startswith("@@"):
            in_header = False
            new_ln = int(re.search(r"\+(\d+)", line).group(1))
        elif path and not in_header and line.startswith("+"):
            result[path][new_ln] = line[1:]
            new_ln += 1
    return result


def read_source(path, ref):
    """Text of `path` at `ref` (a commit), or None if it does not exist there.

    The Actions checkout of a pull_request event is the merge commit, while the added
    line numbers come from the PR head, so the head's content must be read explicitly.
    """
    try:
        return git("show", f"{ref}:{path}")
    except subprocess.CalledProcessError:
        return None


OP_CHARS = "=!<>:+-*/&|^~?%"
COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
KW_RE = re.compile(r"(?<![\w$'])(?:with|where)(?![\w$'])")


def signature_effect(sig):
    """Effect written in a def's signature text (after its name), or None if pure.

    The signature ends at the first bare `=` outside brackets (the body), or where
    an enclosing bracket closes (a body-less trait member). The effect follows a
    backslash outside brackets and runs up to a `with` / `where` clause.
    """
    sig = COMMENT_RE.sub(" ", sig)
    depth = 0
    for k, ch in enumerate(sig):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                sig = sig[:k]
                break
        elif depth == 0 and ch == "=" and not any(c in OP_CHARS for c in sig[k - 1:k] + sig[k + 1:k + 2]):
            sig = sig[:k]
            break
    depth = 0
    for k, ch in enumerate(sig):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "\\" and depth == 0:
            tail = sig[k + 1:]
            m = KW_RE.search(tail)
            eff = " ".join((tail[:m.start()] if m else tail).split())
            return None if re.fullmatch(r"\{\s*\}|", eff) else eff  # `\ {}` is pure
    return None


def indent_of(line):
    return len(line) - len(line.lstrip())


def effectful_functions(adds, sources):
    """[(path, line, name, effect)] for the effectful defs the added lines touch."""
    found = []
    for path, added in sorted(adds.items()):
        src = sources[path]
        if src is None:
            continue
        lines = src.split("\n")
        starts = [0]  # offset of each line
        for l in lines[:-1]:
            starts.append(starts[-1] + len(l) + 1)
        ms = list(DEF_RE.finditer(src))
        defs = [(bisect.bisect_right(starts, m.start()), m) for m in ms]  # (1-based line, match)
        def_lines = [ln for ln, _ in defs]
        touched = set()
        for ln in added:
            # the defs on the nearest line at or above ln that has any
            k = bisect.bisect_right(def_lines, ln)
            if k == 0:
                continue  # above the first def: no signature there
            nearest = def_lines[k - 1]
            j = k - 1
            while j >= 0 and def_lines[j] == nearest:
                touched.add(j)
                j -= 1
            # less indented defs above it: the possibly enclosing functions
            indent = indent_of(lines[nearest - 1])
            while j >= 0 and indent > 0:
                if indent_of(lines[def_lines[j] - 1]) < indent:
                    touched.add(j)
                    indent = indent_of(lines[def_lines[j] - 1])
                j -= 1
        for k in sorted(touched):
            ln, m = defs[k]
            end = ms[k + 1].start() if k + 1 < len(ms) else len(src)
            eff = signature_effect(src[m.end():end])
            if eff:
                found.append((path, ln, m.group(1), eff))
    return found


def count_forbidden(adds):
    hits = {k: [] for k in FORBIDDEN}
    for path, added in sorted(adds.items()):
        for ln, code in sorted(added.items()):
            for k, pattern in FORBIDDEN_RES.items():
                for _ in pattern.finditer(code):
                    hits[k].append((path, ln))
    return hits


def main():
    base, head = sys.argv[1], sys.argv[2]
    adds = parse_diff(base, head)
    sources = {path: read_source(path, head) for path in adds}
    funcs = effectful_functions(adds, sources)
    hits = count_forbidden(adds)

    out = [MARKER, "## 🤖 定型レビュー (追加差分)", ""]
    out.append(f"対象コミット: `{git('rev-parse', '--short', head).strip()}`")
    out += ["", "### 1. effectを持つ関数", ""]
    if funcs:
        out += ["| 関数 | effect | 場所 |", "|---|---|---|"]
        for path, ln, name, eff in funcs:
            out.append(f"| `{name}` | `{eff}` | `{path}:{ln}` |")
    else:
        out.append("追加・変更された関数にeffectを持つものはありません。")
    out += ["", "### 2. 注意が必要な構文の使用数", "", "| 構文 | 件数 |", "|---|---|"]
    for k in FORBIDDEN:
        out.append(f"| `{k}` | {len(hits[k])} |")
    total = sum(len(v) for v in hits.values())
    if total:
        out += ["", "<details><summary>該当箇所</summary>", ""]
        for k, v in hits.items():
            for path, ln in v:
                out.append(f"- `{k}`: `{path}:{ln}`")
        out += ["", "</details>"]
    print("\n".join(out))


if __name__ == "__main__":
    main()
