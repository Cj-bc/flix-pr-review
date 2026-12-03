#!/usr/bin/env python3
"""Tests for pr_review.py.

Run: python3 -m unittest discover -p 'test_*.py'
"""
import io
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "pr_review.py")
ACTION = os.path.join(HERE, "action.yml")
CI = os.path.join(HERE, ".github", "workflows", "test.yaml")
sys.path.insert(0, HERE)

import pr_review  # noqa: E402


class InTempDir(unittest.TestCase):
    def setUp(self):
        self._old_cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()


class EffectfulFunctionsTest(unittest.TestCase):
    """Each added line must report the effectful def whose signature it may have
    changed. Reporting extra defs is acceptable; missing one is not."""

    def effectful(self, src, added_lines):
        """(name, effect) of the reported defs when the given (1-based) lines are added."""
        adds = {"A.flix": {ln: "" for ln in added_lines}}
        return [(name, eff) for _, _, name, eff in pr_review.effectful_functions(adds, {"A.flix": src})]

    def test_signature_change_is_reported(self):
        src = "def f(): Unit \\ IO =\n    println(1)\n"
        self.assertEqual(self.effectful(src, [1]), [("f", "IO")])

    def test_body_change_is_reported(self):
        src = "def f(): Unit \\ IO =\n    println(1)\n"
        self.assertEqual(self.effectful(src, [2]), [("f", "IO")])

    def test_multiline_signature_change_is_reported(self):
        params = "".join(f"    p{n}: Int32,\n" for n in range(40))
        src = "def f(\n" + params + "): Unit \\ IO + Net =\n    println(1)\n"
        self.assertEqual(self.effectful(src, [42]), [("f", "IO + Net")])

    def test_pure_function_is_not_reported(self):
        self.assertEqual(self.effectful("def f(): Int32 = 1\n", [1]), [])

    def test_explicitly_pure_effect_is_not_reported(self):
        self.assertEqual(self.effectful("def f(): Int32 \\ { } = 1\n", [1]), [])

    def test_effect_stops_before_with_and_where(self):
        self.assertEqual(self.effectful("def f(x: a): String \\ ef with ToString[a] = x\n", [1]), [("f", "ef")])
        self.assertEqual(self.effectful("def f(x: a): Unit \\ IO where Foo[a] = x\n", [1]), [("f", "IO")])

    def test_operators_containing_eq_are_not_the_body_start(self):
        src = "def f(g: Int32 -> Bool): Bool \\ IO = g(1) == true\n"
        self.assertEqual(self.effectful(src, [1]), [("f", "IO")])

    def test_unindented_body_is_reported(self):
        src = 'def main(): Unit \\ IO =\nuse List.length;\nprintln(length(1 :: Nil))\n'
        self.assertEqual(self.effectful(src, [3]), [("main", "IO")])

    def test_change_after_indented_local_def_reports_enclosing_function(self):
        src = (
            "def main(): Unit \\ IO =\n"
            "    def helper(x: Int32): Int32 = x + 1;\n"
            "    println(helper(1))\n"
        )
        self.assertEqual(self.effectful(src, [3]), [("main", "IO")])

    def test_effectful_local_def_and_its_enclosing_function_are_both_reported(self):
        src = (
            "    def main(): Unit \\ IO =\n"
            "        def helper(): Unit \\ IO = println(1);\n"
            "        helper()\n"
        )
        self.assertEqual(self.effectful(src, [2]), [("main", "IO"), ("helper", "IO")])

    def test_unindented_local_def_reports_itself(self):
        # The enclosing main is not found without indentation, but its effect can only
        # grow through its own signature line, which is attributed to main.
        src = "def main(): Unit \\ IO =\ndef helper(): Unit \\ IO = println(1);\nhelper()\n"
        self.assertEqual(self.effectful(src, [2]), [("helper", "IO")])
        self.assertEqual(self.effectful(src, [1]), [("main", "IO")])

    def test_all_defs_on_a_shared_line_are_reported(self):
        src = "mod M { def f(): Unit \\ IO = println(1) def g(): Unit \\ Net = get() }\n"
        self.assertEqual(self.effectful(src, [1]), [("f", "IO"), ("g", "Net")])

    def test_name_on_the_line_after_def_is_recognized(self):
        src = "def\n    f(): Unit \\ IO = println(1)\n"
        self.assertEqual(self.effectful(src, [2]), [("f", "IO")])

    def test_modifiers_and_annotations_do_not_hide_the_def(self):
        src = "@Test @Experimental pub inline def f'(): Unit \\ IO = println(1)\n"
        self.assertEqual(self.effectful(src, [1]), [("f'", "IO")])

    def test_bodyless_trait_member_does_not_take_next_members_effect(self):
        src = (
            "trait Foo[t] {\n"
            "    pub def size(x: t): Int32\n"
            "    pub def show(x: t): Unit \\ IO\n"
            "}\n"
        )
        self.assertEqual(self.effectful(src, [2, 3]), [("show", "IO")])

    def test_comment_inside_signature_does_not_hide_the_effect(self):
        src = "def f(): Unit // returns = nothing\n    \\ IO = println(1)\n"
        self.assertEqual(self.effectful(src, [1]), [("f", "IO")])

    def test_def_in_a_comment_does_not_hide_a_signature_change(self):
        src = (
            "def f(): Unit \\ IO =\n"
            "    // def g is gone\n"
            "    println(1)\n"
        )
        self.assertEqual(self.effectful(src, [1]), [("f", "IO")])

    def test_lines_above_the_first_def_report_nothing(self):
        src = "use Foo.bar\n\ndef f(): Unit \\ IO = println(1)\n"
        self.assertEqual(self.effectful(src, [1]), [])

    def test_untouched_neighbours_are_not_reported(self):
        src = (
            "def a(): Unit \\ IO = println(1)\n"
            "def b(): Int32 = 2\n"
            "def c(): Unit \\ IO = println(3)\n"
        )
        self.assertEqual(self.effectful(src, [2]), [])


class CountForbiddenTest(unittest.TestCase):
    def counts(self, src):
        """Hit counts per forbidden name, with every line of `src` added."""
        adds = {"A.flix": dict(enumerate(src.split("\n"), start=1))}
        return {k: len(v) for k, v in pr_review.count_forbidden(adds).items()}

    def test_real_uses_are_counted(self):
        src = (
            "unchecked_cast(x as Int32);\n"
            "Foo.unchecked_cast(x);\n"
            'bug!("x"); unreachable!()\n'
            "unsafe { x }\n"
        )
        self.assertEqual(self.counts(src), {"unchecked_cast": 2, "bug!": 1, "unreachable!": 1, "unsafe": 1})

    def test_uses_in_strings_interpolation_and_comments_are_counted(self):
        # Over-counting is preferred to missing a use hidden by a mis-lexed literal.
        src = (
            '"${(bug!("boom"): String)}"\n'
            "// unreachable!()\n"
            "/* unchecked_cast(x as Int32) */\n"
            '"unsafe"\n'
        )
        self.assertEqual(self.counts(src), {"unchecked_cast": 1, "bug!": 1, "unreachable!": 1, "unsafe": 1})

    def test_identifiers_starting_with_a_forbidden_name_are_not_counted(self):
        src = (
            "let unchecked_cast_count = 0;\n"
            "unchecked_cast_helper(x);\n"
            "unchecked_cast'(x);\n"
            "debug!(x);\n"
            "let unsafe_count = 0;\n"
            "unsafely(x);\n"
            "unsafe'(x);\n"
        )
        self.assertEqual(self.counts(src), {"unchecked_cast": 0, "bug!": 0, "unreachable!": 0, "unsafe": 0})


class GitRepo(InTempDir):
    def setUp(self):
        super().setUp()
        self.init_repo()

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True, encoding="utf-8", errors="replace")

    def init_repo(self):
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "test")
        self.git("config", "commit.gpgsign", "false")

    def run_review(self):
        """Stdout of the script comparing main with feature, as the workflow runs it."""
        return subprocess.run(
            [sys.executable, SCRIPT, "main", "feature"],
            check=True, capture_output=True, text=True,
        ).stdout

    def commit_file(self, content, msg, path="A.flix"):
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        self.git("add", path)
        self.git("commit", "-q", "-m", msg)


class DeletionTest(GitRepo):
    def test_deleted_lines_report_nothing(self):
        # A removed effect or statement cannot add an effect.
        self.commit_file('def main(): Unit \\ IO =\n    println("removed");\n    println("kept")\n', "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def main(): Unit \\ IO =\n    println("kept")\n', "delete statement")
        self.assertIn("追加・変更された関数にeffectを持つものはありません。", self.run_review())


class ParseDiffTest(GitRepo):
    def test_added_line_starting_with_concat_operator(self):
        # `++ "x"` added at column 0 shows up as `+++ "x"` in the diff, which must not
        # be taken for a file header (nor dropped as one).
        self.commit_file("def a(): String = \"\"\n", "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(
            'def a(): String = "s"\n'
            '++ "suffix"\n'
            '++"more"\n'
            'def b(): Int32 = bug!("x")\n',
            "feature",
        )
        adds = pr_review.parse_diff("main", "feature")
        self.assertEqual(sorted(adds["A.flix"]), [1, 2, 3, 4])
        self.assertEqual(adds["A.flix"][4], 'def b(): Int32 = bug!("x")')

    def test_line_numbers_follow_git_newlines_only(self):
        # A lone CR, form feed, NEL and LINE SEPARATOR inside a string are not line
        # breaks for git, so they must not shift the numbering of later lines.
        odd = 'def a(): String = "x\ry\x0cz\x85w v"\n'
        self.commit_file(odd, "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(odd + 'def b(): Unit \\ IO = bug!("q")\n', "feature")
        out = self.run_review()
        self.assertIn("| `b` | `IO` | `A.flix:2` |", out)
        self.assertIn("| `bug!` | 1 |", out)
        self.assertIn("`bug!`: `A.flix:2`", out)

    def test_non_ascii_path_is_scanned(self):
        # git quotes such paths in diff headers by default (core.quotePath).
        self.commit_file("def a(): Int32 = 1\n", "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def b(): Int32 = bug!("x")\n', "feature", path="src/日本語.flix")
        adds = pr_review.parse_diff("main", "feature")
        self.assertEqual(adds, {"src/日本語.flix": {1: 'def b(): Int32 = bug!("x")'}})

    def test_path_with_space_is_scanned(self):
        # git ends the header with a tab for such names: `+++ b/a b.flix\t`.
        self.commit_file("def a(): Int32 = 1\n", "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def b(): Int32 = bug!("x")\n', "feature", path="src/a b.flix")
        adds = pr_review.parse_diff("main", "feature")
        self.assertEqual(adds, {"src/a b.flix": {1: 'def b(): Int32 = bug!("x")'}})
        self.assertIsNotNone(pr_review.read_source("src/a b.flix", "feature"))

    def test_paths_git_still_quotes_are_scanned(self):
        # Tabs, quotes and backslashes are C-quoted even with core.quotePath=false:
        # `+++ "b/t\tq\"b\\.flix"`. Written via the index, as Windows cannot create them.
        self.git("config", "core.protectNTFS", "false")  # Git for Windows rejects such names
        self.commit_file("def a(): Int32 = 1\n", "base")
        self.git("checkout", "-q", "-b", "feature")
        paths = ['src/t\tab.flix', 'src/q"uote.flix', 'src/back\\slash.flix', 'src/a"b c.flix']
        blob = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            input='def b(): Int32 = bug!("x")\n', check=True, capture_output=True, text=True,
        ).stdout.strip()
        for p in paths:
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{p}")
        self.git("commit", "-q", "-m", "feature")
        adds = pr_review.parse_diff("main", "feature")
        self.assertEqual(adds, {p: {1: 'def b(): Int32 = bug!("x")'} for p in paths})


class ReadSourceTest(GitRepo):
    def test_utf8_content_is_decoded_regardless_of_locale(self):
        # Decoding git output with the locale encoding (e.g. cp932) raises on these bytes.
        self.commit_file('// 日本語のコメント\ndef b(): Int32 = bug!("x")\n', "base")
        src = pr_review.read_source("A.flix", "main")
        self.assertIn("bug!", src.split("\n")[1])

    def test_invalid_utf8_content_does_not_crash(self):
        with open("A.flix", "wb") as f:
            f.write(b'// caf\xe9\ndef b(): Int32 = bug!("x")\n')
        self.git("add", "A.flix")
        self.git("commit", "-q", "-m", "latin-1")
        src = pr_review.read_source("A.flix", "main")
        self.assertIn("bug!", src.split("\n")[1])


class ReadOnceTest(GitRepo):
    def test_each_changed_file_is_read_from_git_once(self):
        self.commit_file("def a(): Int32 = 1\n", "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file("def a(): Unit \\ IO =\n    println(bug!(1))\n", "feature")

        shows = []
        real_git = pr_review.git

        def counting_git(*args):
            if args and args[0] == "show":
                shows.append(args)
            return real_git(*args)

        old_git, old_argv, old_stdout = pr_review.git, sys.argv, sys.stdout
        pr_review.git, sys.argv, sys.stdout = counting_git, ["pr_review.py", "main", "feature"], io.StringIO()
        try:
            pr_review.main()
            out = sys.stdout.getvalue()
        finally:
            pr_review.git, sys.argv, sys.stdout = old_git, old_argv, old_stdout

        self.assertIn("| `bug!` | 1 |", out)
        self.assertIn("`a`", out)
        self.assertEqual(len(shows), 1, shows)


def read_file(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def read_workflow():
    """The action definition, whose steps run in the caller's workflow."""
    return read_file(ACTION)


def step_block(workflow, name):
    """Text of the step whose `- name:` is `name`, up to the next step."""
    lines = workflow.splitlines()
    start = next(i for i, l in enumerate(lines) if l.strip() == f"- name: {name}")
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for j in range(start + 1, len(lines)):
        l = lines[j]
        if l.strip() and len(l) - len(l.lstrip()) <= indent:
            end = j
            break
    return lines[start:end]


def run_script(step_lines):
    """The `run: |` script of a step, dedented."""
    k = next(i for i, l in enumerate(step_lines) if l.strip() == "run: |")
    body = step_lines[k + 1:]
    indent = min(len(l) - len(l.lstrip()) for l in body if l.strip())
    return "\n".join(l[indent:] for l in body) + "\n"


class WorkflowTest(InTempDir):
    def test_ci_runs_unit_tests(self):
        self.assertIn("unittest", read_file(CI))

    def test_action_default_marker_is_the_script_default(self):
        # The action passes its `marker` input to the script; the defaults must agree.
        self.assertIn(f"default: '{pr_review.DEFAULT_MARKER}'", read_workflow())

    def test_both_steps_use_the_marker_input(self):
        for name in ("Generate review", "Post or update PR comment"):
            step = "\n".join(step_block(read_workflow(), name))
            self.assertIn("PR_REVIEW_MARKER: ${{ inputs.marker }}", step, name)

    def test_fork_prs_do_not_try_to_comment(self):
        # Fork PRs get a read-only token on `pull_request`; posting would 403 every time.
        step = "\n".join(step_block(read_workflow(), "Post or update PR comment"))
        self.assertRegex(step, r"if:.*head\.repo\.full_name\s*==\s*github\.repository")

    # On Windows a bare `bash` may be WSL's, which can't parse a `;`-separated PATH,
    # misses the fake gh and could call the real one against the API.
    @unittest.skipIf(os.name != "posix", "needs a POSIX bash that honors the fake gh on PATH")
    def test_post_step_survives_many_comment_pages(self):
        # Actions runs `bash -eo pipefail`; the step must still succeed and PATCH the
        # found comment when the paginated listing is long (piping it into `head`
        # would kill gh with SIGPIPE and fail the step).
        # The fake gh ignores --jq and prints one matching id per line.
        script = run_script(step_block(read_workflow(), "Post or update PR comment"))
        script = script.replace("${{ github.repository }}", "o/r").replace("${{ inputs.github-token }}", "x")
        bindir = os.path.join(os.getcwd(), "bin")
        os.mkdir(bindir)
        with open(os.path.join(bindir, "gh"), "w", newline="\n") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                'case "$*" in\n'
                '  *--paginate*) i=0; while [ $i -lt 100000 ]; do echo 4242; i=$((i+1)); done ;;\n'
                '  *) echo "$*" >> calls.txt ;;\n'
                "esac\n"
            )
        os.chmod(os.path.join(bindir, "gh"), 0o755)
        with open("step.sh", "w", newline="\n") as f:
            f.write(script)
        with open("review.md", "w") as f:
            f.write("body\n")
        env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"], PR="7", GH_TOKEN="x",
                   PR_REVIEW_MARKER=pr_review.DEFAULT_MARKER, REVIEW_FILE="review.md")
        r = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "step.sh"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        with open("calls.txt") as f:
            calls = f.read()
        self.assertIn("-X PATCH repos/o/r/issues/comments/4242 ", calls)


class WorkflowCheckoutTest(GitRepo):
    """The workflow runs the script in the default `pull_request` checkout, which is the
    merge commit (refs/pull/N/merge), while the line numbers come from `base...head`.
    When the base branch has moved on, the two disagree."""

    def test_lines_are_read_from_head_not_merge_commit(self):
        old = "def pureFn(): Int32 = 1\n\ndef target(): Int32 = 2\n"
        self.commit_file(old, "base")

        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(old.replace("= 2", '= bug!("x")'), "feature")

        self.git("checkout", "-q", "main")
        newer = "def newEff(): Unit \\ IO =\n    println(1);\n    println(2)\n\n" + old
        self.commit_file(newer, "base moves on")

        # Equivalent of actions/checkout on a pull_request event: the merge commit.
        self.git("checkout", "-q", "--detach", "main")
        self.git("merge", "-q", "--no-edit", "feature")

        out = self.run_review()

        self.assertIn("| `bug!` | 1 |", out)  # the added bug! is counted
        self.assertNotIn("newEff", out)  # a function the PR did not touch is not listed


if __name__ == "__main__":
    unittest.main()
