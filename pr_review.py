#!/usr/bin/env python3
"""Routine PR review: report effectful functions and unsafe constructs in the added diff.

Usage: pr_review.py <base-ref> <head-ref>   (prints a markdown comment body)
"""
import bisect
import re
import subprocess
import sys

MARKER = "<!-- flix-agent-routine-review -->"
FORBIDDEN = ["unchecked_cast", "bug!", "unreachable!"]
# names ending in "!" end there; others must not continue as a longer identifier
FORBIDDEN_RES = {
    k: re.compile(r"(?<![\w$])" + re.escape(k) + ("" if k.endswith("!") else r"(?![\w$'])"))
    for k in FORBIDDEN
}
MODIFIERS = r"(?:(?:pub|override|sealed|lawful|inline|unsafe)\s+)*"
# `mod M { ` etc. before a def on the same line: the def is reported, but only the
# text after the head belongs to its signature and bracket depth (see def_text).
# Known limitation of this line-based heuristic: only the first def on a line is
# recognised, so `mod M { def f() ... def g() ... }` reports only f. The `def` keyword
# and the name must also share a line (`def` / newline / `f(): ...` is not recognised).
# Expressions are not parsed, so an unbraced `if`/`else` branch holding a local def or
# a `let`/`use` binding (a line ending in `if (c)`, or `if (c) let x = 1; e else e2`)
# can end the enclosing def early. Brace such branches to keep the attribution exact.
DECL_HEAD = r"(?:" + MODIFIERS + r"(?:mod|instance|trait|eff|struct)(?![\w$'])[^{};]*\{\s*)?"
DEF_RE = re.compile(r"\s*" + DECL_HEAD + r"(?:@[\w.$]+(?:\([^)]*\))?\s+)*" + MODIFIERS + r"def\s+([A-Za-z_][\w$']*)")
DECL_HEAD_RE = re.compile(r"^\s*" + DECL_HEAD)


def def_text(line):
    """The def's line without a leading `mod M {`-style declaration head."""
    return line[DECL_HEAD_RE.match(line).end():]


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
    """Return (added, deleted_at) for .flix files.

    added:      {path: {line_no: text}} for lines added in the head.
    deleted_at: {path: {c: [removed lines]}} for deletion-only hunks: lines were
                removed between head lines c and c+1 (c may be 0), so a function
                whose body only lost lines still counts as changed.
    """
    out = git("-c", "core.quotePath=false", "diff", "-U0", "--no-color", f"{base}...{head}", "--", "*.flix")
    result, deleted, path, new_ln = {}, {}, None, 0
    removed = None  # removed lines of the current deletion-only hunk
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
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            new_ln = int(m.group(1))
            removed = None
            if path and m.group(2) == "0":  # deletion only: "+c,0" means after line c
                removed = deleted.setdefault(path, {}).setdefault(new_ln, [])
        elif removed is not None and not in_header and line.startswith("-"):
            removed.append(line[1:])
        elif path and not in_header and line.startswith("+"):
            result[path][new_ln] = line[1:]
            new_ln += 1
    return result, deleted


CHAR_RE = re.compile(r"'(?:\\.[^']*|[^\\'])'")


def mask_code(text):
    """Blank out comments and string/char literal contents, keeping line structure.

    Tracks string, escape and (multi-line) block-comment state so that only real
    code remains searchable. Returns a list of lines the same length as the input.
    """
    i, n = 0, len(text)
    buf = []
    state = "code"  # code | string | block
    block_depth = 0  # Flix block comments nest
    # One brace-depth counter per open "${...}" interpolation. While it is non-empty,
    # `state == "code"` means we are inside an interpolated expression, whose closing
    # "}" (depth 0) returns to the enclosing string.
    interp = []
    while i < n:
        ch = text[i]
        if ch == "\n":
            buf.append("\n")  # strings may span lines, so state carries over
            i += 1
            continue
        if state == "code":
            two = text[i:i + 2]
            if two == "//":
                while i < n and text[i] != "\n":
                    buf.append(" ")
                    i += 1
                continue
            if two == "/*":
                state, block_depth = "block", 1
                buf.append("  ")
                i += 2
                continue
            if ch == '"':
                state = "string"
                buf.append('"')
                i += 1
                continue
            if interp and ch == "{":
                interp[-1] += 1
            elif interp and ch == "}":
                if interp[-1] == 0:
                    interp.pop()
                    state = "string"
                    buf.append(" ")  # the closing brace is not searchable code
                    i += 1
                    continue
                interp[-1] -= 1
            if ch == "'":
                m = CHAR_RE.match(text, i)
                if m:
                    buf.append("'" + " " * (m.end() - i - 2) + "'")
                    i = m.end()
                    continue
            buf.append(ch)
            i += 1
        elif state == "string":
            if ch == "\\" and i + 1 < n and text[i + 1] != "\n":
                buf.append("  ")
                i += 2
                continue
            if text[i:i + 2] == "${":
                interp.append(0)
                state = "code"
                buf.append("  ")
                i += 2
                continue
            if ch == '"':
                state = "code"
                buf.append('"')
            else:
                buf.append(" ")
            i += 1
        else:  # block comment
            if text[i:i + 2] == "/*":
                block_depth += 1
                buf.append("  ")
                i += 2
            elif text[i:i + 2] == "*/":
                block_depth -= 1
                if block_depth == 0:
                    state = "code"
                buf.append("  ")
                i += 2
            else:
                buf.append(" ")
                i += 1
    return "".join(buf).split("\n")


def read_source(path, ref):
    """Text of `path` at `ref` (a commit).

    The Actions checkout of a pull_request event is the merge commit, while the added
    line numbers come from the PR head, so the head's content must be read explicitly.
    """
    try:
        return git("show", f"{ref}:{path}")
    except subprocess.CalledProcessError:
        return None  # deleted file


OP_CHARS = "=!<>:+-*/&|^~?%"


def is_body_eq(text, k):
    """True if text[k] is a bare `=`, not part of ==, <=, =>, := ..."""
    return text[k] == "=" and not any(c in OP_CHARS for c in text[k - 1:k] + text[k + 1:k + 2])


def signature_effect(lines, start, end):
    """Extract the effect annotation of the def spanning lines[start:end].

    The scan is bounded by the def's end (see def_end), not a fixed line count, so a
    long multi-line parameter list does not lose the effect that follows it. This also
    stops a body-less signature (trait/eff member) where the next member (def, law,
    type, ...) starts."""
    text, depth = "", 0
    for n, l in enumerate(lines[start:end]):
        if n == 0:
            l = def_text(l)
        for i, ch in enumerate(l):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth < 0:
                    return parse_effect(text + l[:i])  # closing brace of the enclosing block
            elif depth == 0 and is_body_eq(l, i):
                text += l[:i]
                return parse_effect(text)
        text += l + " "
    return parse_effect(text)  # signature without body (e.g. trait member)


KW_RE = re.compile(r"(?<![\w$'])(?:with|where)(?![\w$'])")


def parse_effect(sig):
    # the effect follows a backslash at bracket depth 0, after the return type
    depth = 0
    for i, ch in enumerate(sig):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "\\" and depth == 0:
            tail = sig[i + 1:]
            # the effect ends at a depth-0 `with` / `where` (constraints, not effect)
            d = 0
            for j, c in enumerate(tail):
                if c in "([{":
                    d += 1
                elif c in ")]}":
                    d -= 1
                elif d == 0 and KW_RE.match(tail, j):
                    tail = tail[:j]
                    break
            eff = " ".join(tail.split())
            if re.fullmatch(r"\{\s*\}", eff):
                eff = ""  # `\ {}` is the empty (pure) effect
            return eff or None
    return None


def indent_of(line):
    return len(line) - len(line.lstrip())


def bracket_delta(line):
    return sum(ch in "([{" for ch in line) - sum(ch in ")]}" for ch in line)


# A line that starts the next declaration, or closes the enclosing block. Flix does
# not delimit a body by indentation, so only these lines can end a def. `use` and
# `import` are not listed: `use X; expr` is also a body expression, and imports
# normally precede the defs anyway.
DECL_RE = re.compile(
    r"^\s*(?:[})\]]|@|" + MODIFIERS +
    r"(?:def|law|enum|restrictable|type|trait|instance|eff|mod|struct)(?![\w$']))"
)


def is_annotation(line):
    return line.lstrip().startswith("@") and not DEF_RE.match(line)


def is_comment_line(lines, raw, i):
    """True if line i holds only a comment. Comments are blank once masked, so the
    unmasked `raw` line tells it apart from an empty line."""
    return bool(raw[i].strip() and not lines[i].strip())


def def_start(lines, raw, i):
    """Index of the first line of the comment / annotation block directly above
    line i (i itself if there is none)."""
    while i > 0 and (is_annotation(lines[i - 1]) or is_comment_line(lines, raw, i - 1)):
        i -= 1
    return i


def is_closer(line):
    return line.lstrip()[:1] in ("}", ")", "]")


# Keywords that must be followed by an expression: `if (c) a else b`, `forM (..) yield e`.
CONTINUING_KW_RE = re.compile(r"(?<![\w$'])(?:else|yield)$")


def continues(lines, i, j):
    """True if the code before line j (a declaration start at depth 0) leaves the def
    starting at line i open: its last line ends in `=`, `;`, `,`, an operator or `else`/`yield`, so
    a following def is local to the body. A body that is complete on its line cannot
    contain the next def, however deeply that is indented."""
    k = j - 1
    while k > i and (not lines[k].strip() or is_annotation(lines[k])):
        k -= 1
    last = lines[k].rstrip()
    if CONTINUING_KW_RE.search(last):
        return True
    return last.endswith(tuple(OP_CHARS + ";,\\")) and not last.endswith("???")  # typed hole


def def_end(lines, i, raw=None):
    """Index (exclusive) where the def starting at line i ends: the first later
    line, outside open brackets, that starts another declaration or closes the
    enclosing block. Indentation does not decide this (Flix accepts an unindented
    body and an unindented local def): a declaration inside the body follows a line
    that leaves the def open (see continues), so it does not cut the enclosing
    function short; a closing bracket must also be indented no deeper than the def.
    When that line starts the next def, its leading doc comment and annotations
    belong to it, not to this def."""
    base = indent_of(lines[i])
    depth = bracket_delta(def_text(lines[i]))
    for j in range(i + 1, len(lines)):
        if depth <= 0 and DECL_RE.match(lines[j]) and (
                not continues(lines, i, j) or (is_closer(lines[j]) and indent_of(lines[j]) <= base)):
            if raw is not None and (DEF_RE.match(lines[j]) or is_annotation(lines[j])):
                return max(def_start(lines, raw, j), i + 1)
            return j
        depth += bracket_delta(lines[j])
    return len(lines)


BINDING_RE = re.compile(r"\s*(?:let|use)(?![\w$'])")


def local_def_end(text, offsets, i, limit):
    """Index (exclusive) where the local def starting at line i ends: just after the
    `;` that terminates its body, i.e. the first one outside open brackets. The `;`
    of a `let` / `use` binding or of a nested local def belongs to that statement,
    not to this def. `text` is the masked file (comments and strings blanked) and
    offsets[j] the offset of its line j. Without such a `;` before line `limit`,
    the def runs to `limit`."""
    end = body_end(text, offsets[i], offsets[limit] if limit < len(offsets) else len(text))
    return limit if end is None else bisect.bisect_right(offsets, end)


def body_end(text, k, stop):
    """Offset just past the `;` that terminates the local def whose text starts at k,
    or None if there is none before offset `stop`. A nested def at the start of a body
    statement is skipped by recursion, so the `;`s of its own body are not mistaken
    for this def's."""
    depth, stmt = 0, None  # stmt: start of the current body statement, once the body began
    while k < stop:
        ch = text[k]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                return None  # the enclosing block closes before the def is terminated
        elif (stmt is None and depth == 0 and is_body_eq(text, k)) or (
                ch == ";" and depth <= 0 and stmt is not None and BINDING_RE.match(text, stmt, k)):
            stmt = k + 1
            while DEF_RE.match(text, stmt):  # the next statement is a nested def
                stmt = body_end(text, stmt, stop)
                if stmt is None:
                    return None
            k = stmt - 1
        elif ch == ";" and depth <= 0 and stmt is not None:
            return k + 1
        k += 1
    return None


def removes_declaration(code):
    """True if the first real code line of the removed lines (`code`: masked, so
    comments are blank) starts a declaration, i.e. a whole neighbouring def (after
    its doc comment, if any) was deleted. A removed trailing comment belongs to the
    body."""
    first = next((l.strip() for l in code if l.strip()), "")
    return bool(DECL_RE.match(first)) and not is_closer(first)


def removes_only_header(removed, code):
    """True if the removed lines held only comments, annotations and blank lines, with
    at least one of the former: removing blank lines alone is no change to any def.
    `code` is `removed` masked."""
    return any(l.strip() for l in removed) and all(not l.strip() or is_annotation(l) for l in code)


def starts_header(lines, raw, c):
    """True if the line after a cut at c starts the next def's header: the def itself,
    an annotation or a doc comment."""
    return bool(DEF_RE.match(lines[c]) or is_annotation(lines[c]) or is_comment_line(lines, raw, c))


def has_between(positions, lo, hi):
    """True if the sorted list `positions` has a value in lo..hi."""
    k = bisect.bisect_left(positions, lo)
    return k < len(positions) and positions[k] <= hi


def effectful_functions(adds, sources, masked, deleted):
    found = []
    for path, added in sorted(adds.items()):
        cuts = deleted.get(path, {})
        src = sources[path]
        if src is None:
            continue
        lines = masked[path]
        raw = src.split("\n")
        text = "\n".join(lines)
        offsets = [0]  # offset in `text` of each line
        for l in lines[:-1]:
            offsets.append(offsets[-1] + len(l) + 1)
        defs = [(i, m.group(1)) for i, l in enumerate(lines) if (m := DEF_RE.match(l))]
        removed_code = {c: mask_code("\n".join(removed)) for c, removed in cuts.items()}
        # removed comments / annotations right before a def are its header, not the previous body
        header_cuts = {c for c, removed in cuts.items()
                       if c < len(lines) and removes_only_header(removed, removed_code[c])
                       and starts_header(lines, raw, c)}
        added_at, header_at = sorted(added), sorted(header_cuts)
        body_cuts = {c: code for c, code in removed_code.items() if c not in header_cuts}
        cut_at = sorted(body_cuts)
        outer_end = 0  # furthest end of the defs before this one
        for i, name in defs:
            start = def_start(lines, raw, i)
            if i < outer_end:
                end = local_def_end(text, offsets, i, outer_end)  # nested in another def's body
            else:
                end = outer_end = def_end(lines, i, raw)
            # a deletion between lines c and c+1 changes the def only if line c is real
            # content of it: blank lines trailing the def are only a separator that a
            # deleted next def may leave behind. A cut right after the def's last line
            # is also a deleted trailing body line, unless what was removed is a whole
            # neighbouring declaration.
            last = end
            while last > start + 1 and not raw[last - 1].strip():
                last -= 1
            if not (has_between(added_at, start + 1, end)
                    or has_between(cut_at, start + 1, last - 1)
                    or (last in body_cuts and last > start and not removes_declaration(body_cuts[last]))
                    or has_between(header_at, start, i)):
                continue  # function not touched by this PR
            eff = signature_effect(lines, i, end)
            if eff:
                found.append((path, i + 1, name, eff))
    return found


def count_forbidden(adds, masked):
    hits = {k: [] for k in FORBIDDEN}
    for path, added in sorted(adds.items()):
        lines = masked[path]
        if lines is None:
            continue
        for ln in sorted(added):
            code = lines[ln - 1] if ln - 1 < len(lines) else ""
            for k, pattern in FORBIDDEN_RES.items():
                for _ in pattern.finditer(code):
                    hits[k].append((path, ln))
    return hits


def main():
    base, head = sys.argv[1], sys.argv[2]
    adds, deleted = parse_diff(base, head)
    sources = {path: read_source(path, head) for path in adds}
    masked = {path: None if src is None else mask_code(src) for path, src in sources.items()}
    funcs = effectful_functions(adds, sources, masked, deleted)
    hits = count_forbidden(adds, masked)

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
