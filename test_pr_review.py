#!/usr/bin/env python3
"""Tests for pr_review.py.

Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py'
"""
import io
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "pr_review.py")
WORKFLOW = os.path.join(HERE, "..", "workflows", "pr-review.yaml")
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
    def effectful(self, src, added_lines):
        """Run effectful_functions on a single file whose given (1-based) lines are added."""
        adds = {"A.flix": {ln: "" for ln in added_lines}}
        found = pr_review.effectful_functions(adds, {"A.flix": src}, {"A.flix": pr_review.mask_code(src)}, {})
        return [(name, eff) for _, _, name, eff in found]

    def test_unindented_use_expression_does_not_end_function(self):
        # `use ...; expr` is a body expression, not a sibling declaration.
        src = (
            'def main(): Unit \\ IO =\n'
            'use List.length;\n'
            'println(length(1 :: Nil))\n'
        )
        self.assertEqual(self.effectful(src, [3]), [("main", "IO")])

    def test_unindented_body_change_still_reports_enclosing_function(self):
        # Flix 0.79.0 accepts this layout: indentation does not delimit a body.
        # Only the body line changes; the unchanged signature must still be found.
        src = 'def main(): Unit \\ IO =\nprintln("hello")\n'
        self.assertEqual(self.effectful(src, [2]), [("main", "IO")])

    def test_simple_effectful_function(self):
        src = "def f(): Unit \\ IO =\n    println(1)\n"
        self.assertEqual(self.effectful(src, [2]), [("f", "IO")])

    def test_pure_function_is_not_reported(self):
        src = "def f(): Int32 = 1\n"
        self.assertEqual(self.effectful(src, [1]), [])

    def test_bodyless_signature_does_not_take_next_members_effect(self):
        # Trait / eff members have no "= body"; each member's signature scan must stop
        # at the next member, so `size` stays pure instead of taking `show`'s effect
        # (or the trait's closing brace).
        src = (
            "trait Foo[t] {\n"
            "    pub def size(x: t): Int32\n"
            "    pub def show(x: t): Unit \\ IO\n"
            "}\n"
        )
        self.assertEqual(self.effectful(src, [2, 3]), [("show", "IO")])

    def test_explicitly_pure_effect_is_not_reported(self):
        # `\ {}` is the empty effect set, i.e. pure.
        src = "def f(): Int32 \\ {} = 1\n"
        self.assertEqual(self.effectful(src, [1]), [])

    def test_change_after_local_def_is_attributed_to_enclosing_function(self):
        # A local def inside the body must not cut the enclosing function's range
        # short: the changed line 3 belongs to `main`, which is reported.
        src = (
            "def main(): Unit \\ IO =\n"
            "    def helper(x: Int32): Int32 = x + 1;\n"
            "    println(helper(1))\n"
        )
        self.assertEqual(self.effectful(src, [3]), [("main", "IO")])

    def test_local_def_ends_at_its_semicolon(self):
        # Only the continuation `println(2)` changes; the unchanged local `helper`
        # ends at its `;` and must not be reported.
        src = (
            "def main(): Unit \\ IO =\n"
            "    def helper(): Unit \\ IO = println(1);\n"
            "    println(2)\n"
        )
        self.assertEqual(self.effectful(src, [3]), [("main", "IO")])

    def test_multiline_local_def_ends_at_its_semicolon(self):
        # Semicolons inside braces, strings and comments do not end the helper.
        src = (
            "def main(): Unit \\ IO =\n"
            "    def helper(): Unit \\ IO = {\n"
            '        println("a;b"); // c;\n'
            "        println(2)\n"
            "    };\n"
            "    println(3)\n"
        )
        self.assertEqual(self.effectful(src, [6]), [("main", "IO")])
        self.assertEqual(self.effectful(src, [4]), [("main", "IO"), ("helper", "IO")])

    def test_let_and_use_semicolons_do_not_end_local_def(self):
        # `let x = 1;` / `use ...;` bindings end in `;` too; only the helper's own
        # terminating `;` ends it, so a change on its last line still reports it.
        for body in (
            "        let x = 1;\n        println(x);\n",
            "        let x = 1;\n        let y = 2;\n        println(x + y);\n",
            "        use List.length;\n        println(length(Nil));\n",
            "        let x = { let y = 1; y };\n        println(x);\n",
        ):
            with self.subTest(body=body):
                src = "def main(): Unit \\ IO =\n    def helper(): Unit \\ IO =\n" + body + "    helper()\n"
                last = src.count("\n") - 1  # the helper's final statement
                self.assertEqual(self.effectful(src, [last]), [("main", "IO"), ("helper", "IO")])
                self.assertEqual(self.effectful(src, [last + 1]), [("main", "IO")])

    def test_unindented_local_def_does_not_end_enclosing_function(self):
        # Flix does not need indentation: `helper` is local to `main`, so the change
        # on line 3 belongs to `main` only.
        src = (
            "def main(): Unit \\ IO =\n"
            "def helper(): Unit \\ IO = println(1);\n"
            "helper()\n"
        )
        self.assertEqual(self.effectful(src, [3]), [("main", "IO")])
        self.assertEqual(self.effectful(src, [2]), [("main", "IO"), ("helper", "IO")])

    def test_indented_sibling_def_is_not_local_to_complete_def(self):
        # `f`'s body is complete on its line, so the indented `g` cannot be local to it.
        src = (
            "def f(): Unit \\ IO = println(1)\n"
            "    def g(): Unit \\ IO = println(2)\n"
        )
        self.assertEqual(self.effectful(src, [2]), [("g", "IO")])
        self.assertEqual(self.effectful(src, [1]), [("f", "IO")])

    def test_three_level_local_defs_end_at_their_own_semicolons(self):
        # `inner`'s body has its own `let ...;` and `...;`; neither ends `helper`.
        src = (
            "def main(): Unit \\ IO =\n"
            "    def helper(): Unit \\ IO =\n"
            "        def inner(): Int32 =\n"
            "            let x = 1;\n"
            "            x;\n"
            "        println(inner());\n"
            "        println(2);\n"
            "    helper()\n"
        )
        self.assertEqual(self.effectful(src, [6]), [("main", "IO"), ("helper", "IO")])
        self.assertEqual(self.effectful(src, [8]), [("main", "IO")])

    def test_def_after_opening_brace_on_same_line_is_recognized(self):
        src = (
            "mod M { pub def f(): Unit \\ IO = println(1) }\n"
            "instance Foo[Int32] { pub def g(x: Int32): Unit \\ IO = println(x) }\n"
            "def h(): Unit \\ IO = println(2)\n"
        )
        self.assertEqual(self.effectful(src, [1]), [("f", "IO")])
        self.assertEqual(self.effectful(src, [2]), [("g", "IO")])
        self.assertEqual(self.effectful(src, [3]), [("h", "IO")])

    def test_multiline_def_after_opening_brace_on_same_line(self):
        src = (
            "mod M { pub def f(): Unit \\ IO =\n"
            "    println(1)\n"
            "}\n"
            "def h(): Unit \\ IO = println(2)\n"
        )
        self.assertEqual(self.effectful(src, [2]), [("f", "IO")])
        self.assertEqual(self.effectful(src, [4]), [("h", "IO")])

    def test_primed_identifier_keeps_its_primes(self):
        src = "def f'(): Unit \\ IO = println(1)\ndef g''(): Unit \\ IO = println(2)\n"
        self.assertEqual(self.effectful(src, [1, 2]), [("f'", "IO"), ("g''", "IO")])

    def test_line_ending_in_else_continues_into_a_local_def(self):
        src = (
            "def main(): Unit \\ IO = if (true) println(0) else\n"
            "def helper(): Int32 = 1;\n"
            "println(helper())\n"
        )
        self.assertEqual(self.effectful(src, [2]), [("main", "IO")])
        self.assertEqual(self.effectful(src, [3]), [("main", "IO")])

    def test_line_ending_in_an_identifier_with_else_suffix_is_complete(self):
        src = (
            "def f(): Int32 \\ IO = xelse\n"
            "def g(): Int32 \\ IO = 1\n"
        )
        self.assertEqual(self.effectful(src, [2]), [("g", "IO")])

    def test_typed_hole_body_is_complete(self):
        # `???` ends in `?` but is a complete body, so the next def is not local to it.
        src = (
            "def todo(): Int32 \\ IO = ???\n"
            "\n"
            "def g(): Int32 =\n"
            "    1 + 2\n"
        )
        self.assertEqual(self.effectful(src, [4]), [])

    def test_inline_and_unsafe_modifiers_are_recognized(self):
        src = (
            "inline def a(): Unit \\ IO = println(1)\n"
            "@Test pub unsafe def b(): Unit \\ IO = println(2)\n"
        )
        self.assertEqual(self.effectful(src, [1, 2]), [("a", "IO"), ("b", "IO")])

    def test_same_line_annotations_are_recognized(self):
        src = (
            "@Test def a(): Unit \\ Assert = println(1)\n"
            "@Test @Skip pub def b(): Unit \\ IO =\n"
            "    println(2)\n"
        )
        # signature change on line 1, body change on line 3
        self.assertEqual(self.effectful(src, [1]), [("a", "Assert")])
        self.assertEqual(self.effectful(src, [3]), [("b", "IO")])

    def test_same_line_annotation_def_is_not_part_of_previous_def(self):
        src = (
            "def a(): Unit \\ IO = println(1)\n"
            "@Test def b(): Unit \\ Assert = println(2)\n"
            "@Test def c(): Unit \\ Assert = println(3)\n"
        )
        self.assertEqual(self.effectful(src, [3]), [("c", "Assert")])

    def test_multiline_signature_closing_at_def_indent(self):
        # The closing `): Unit \ IO =` sits at the def's own indentation; the function
        # must not end there, so the body change on line 4 still reports `f`.
        src = (
            "def f(\n"
            "    x: Int32\n"
            "): Unit \\ IO =\n"
            "    println(x)\n"
        )
        self.assertEqual(self.effectful(src, [4]), [("f", "IO")])

    def test_signature_longer_than_30_lines_keeps_effect(self):
        # The signature scan gave up after 30 lines and parsed the parameter list
        # alone, so the `\ IO` after it was lost and the function went unreported.
        params = "".join(f"    x{k}: Int32,\n" for k in range(40))
        src = "def f(\n" + params + "): Unit \\ IO =\n    println(1)\n"
        self.assertEqual(self.effectful(src, [43]), [("f", "IO")])

    def test_effect_stops_before_with_constraint(self):
        src = "def f(x: a): Unit \\ IO with Order[a] =\n    println(1)\n"
        self.assertEqual(self.effectful(src, [2]), [("f", "IO")])

    def test_effect_stops_before_where_clause(self):
        src = "def f(x: a): Unit \\ ef where ef ~ IO =\n    println(1)\n"
        self.assertEqual(self.effectful(src, [2]), [("f", "ef")])

    def test_empty_effect_with_inner_whitespace_is_pure(self):
        src = "def f(): Int32 \\ { } = 1\ndef g(): Int32 \\ {   } = 2\n"
        self.assertEqual(self.effectful(src, [1, 2]), [])

    def test_doc_comment_belongs_to_following_def(self):
        # Masked comment lines look blank, so the doc comment of `g` fell inside the
        # range of `f`: editing it reported `f` and never `g`.
        src = (
            "def f(): Unit \\ IO = println(1)\n"
            "\n"
            "/// docs for g\n"
            "def g(): Unit \\ Exec = 1\n"
        )
        self.assertEqual(self.effectful(src, [3]), [("g", "Exec")])

    def test_annotation_and_comments_belong_to_following_def(self):
        src = (
            "def f(): Unit \\ IO =\n"
            "    println(1)\n"
            "/* note */\n"
            "@Deprecated\n"
            "// more\n"
            "def g(): Unit \\ Exec = 1\n"
        )
        self.assertEqual(self.effectful(src, [3]), [("g", "Exec")])
        self.assertEqual(self.effectful(src, [4]), [("g", "Exec")])
        self.assertEqual(self.effectful(src, [2]), [("f", "IO")])

    def test_bodyless_signature_does_not_scan_into_following_law(self):
        # The `=` of `<=` was taken for the body start, so the scan of `size` ran into
        # the law line and picked up the depth-0 `\` before it.
        src = (
            "trait Foo[t] {\n"
            "    pub def size(x: t): Int32\n"
            "    law l: forall(x: t). size(x) \\ 2 <= size(x)\n"
            "}\n"
        )
        self.assertEqual(self.effectful(src, [2]), [])


class SignatureEffectTest(unittest.TestCase):
    def test_operators_containing_eq_are_not_the_body_start(self):
        for op in ["==", "!=", "<=", ">=", "=>", ":="]:
            with self.subTest(op=op):
                lines = [f"def f(): t {op} u \\ IO = 1"]
                self.assertEqual(pr_review.signature_effect(lines, 0, pr_review.def_end(lines, 0)), "IO")

    def test_body_eq_without_spaces(self):
        lines = ["def f(): Unit \\ IO=", "    1"]
        self.assertEqual(pr_review.signature_effect(lines, 0, pr_review.def_end(lines, 0)), "IO")


class MaskCodeTest(unittest.TestCase):
    def test_multiline_string_contents_are_masked(self):
        # Flix string literals may contain raw newlines; the string state carries over
        # the newline, so its later lines stay masked and the code after it is not.
        src = (
            'def f(): String = "first\n'
            'bug!(x) inside the string"\n'
            'def g(): Int32 = bug!("y")\n'
        )
        lines = pr_review.mask_code(src)
        self.assertNotIn("bug!", lines[1])
        self.assertIn("bug!", lines[2])

    def test_interpolation_spanning_lines_keeps_string_state(self):
        src = (
            'def f(): String = "a ${\n'
            '    1 + 2\n'
            '} bug! in string"\n'
            'def g(): Int32 = bug!("y")\n'
        )
        lines = pr_review.mask_code(src)
        self.assertNotIn("bug!", lines[2])
        self.assertIn("bug!", lines[3])


class CountForbiddenTest(unittest.TestCase):
    def test_nested_block_comment_contents_are_not_counted(self):
        # Flix supports nested block comments. The inner terminator must not end
        # the outer comment, and real code after the outer terminator still counts.
        src = (
            '/* outer\n'
            '/* inner */\n'
            'bug!("comment"); unreachable!(); unchecked_cast(x as Int32)\n'
            '*/\n'
            'def f(): Int32 = bug!("real")\n'
        )
        self.assertEqual(self.counts(src), {"unchecked_cast": 0, "bug!": 1, "unreachable!": 0})

    def counts(self, src):
        """Hit counts per forbidden name, with every line of `src` added."""
        lines = pr_review.mask_code(src)
        adds = {"A.flix": {ln: "" for ln in range(1, len(lines) + 1)}}
        hits = pr_review.count_forbidden(adds, masked={"A.flix": lines})
        return {k: len(v) for k, v in hits.items()}

    def test_identifiers_starting_with_a_forbidden_name_are_not_counted(self):
        src = (
            "let unchecked_cast_count = 0;\n"
            "unchecked_cast_helper(x);\n"
            "unchecked_cast'(x);\n"
            "debug!(x);\n"
        )
        self.assertEqual(self.counts(src), {"unchecked_cast": 0, "bug!": 0, "unreachable!": 0})

    def test_real_uses_are_counted(self):
        src = (
            "unchecked_cast(x as Int32);\n"
            "Foo.unchecked_cast(x);\n"
            'bug!("x"); unreachable!()\n'
        )
        self.assertEqual(self.counts(src), {"unchecked_cast": 2, "bug!": 1, "unreachable!": 1})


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


class DeletionReportTest(GitRepo):
    def test_deleting_whole_function_does_not_report_untouched_neighbor(self):
        kept = 'def kept(): Unit \\ IO = println("kept")\n'
        self.commit_file('def removed(): Unit \\ IO = println("removed")\n' + kept, "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(kept, "delete whole function")
        out = self.run_review()
        self.assertNotIn("| `kept` |", out)

    def test_deleting_final_function_after_blank_line_does_not_report_neighbor(self):
        kept = 'def kept(): Unit \\ IO = println("kept")\n\n'
        self.commit_file(kept + 'def removed(): Unit \\ IO = println("removed")\n', "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(kept, "delete final function")
        out = self.run_review()
        self.assertNotIn("| `kept` |", out)

    def test_deleting_last_statement_before_blank_line_reports_function(self):
        self.commit_file('def main(): Unit \\ IO =\n    println(1);\n    println(2)\n\n', "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def main(): Unit \\ IO =\n    println(1)\n\n', "delete statement")
        out = self.run_review()
        self.assertIn("| `main` |", out)

    def test_deleting_last_body_line_before_next_def_reports_function(self):
        self.commit_file(
            'def f(): Unit \\ IO =\n    a()\n    |> g\n    |> h\ndef k(): Int32 = 1\n', "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def f(): Unit \\ IO =\n    a()\n    |> g\ndef k(): Int32 = 1\n', "drop pipe")
        out = self.run_review()
        self.assertIn("| `f` |", out)

    def test_deleting_last_body_line_before_closing_brace_reports_function(self):
        self.commit_file(
            'mod M {\n    pub def f(): Unit \\ IO =\n        a()\n        |> g\n        |> h\n}\n', "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('mod M {\n    pub def f(): Unit \\ IO =\n        a()\n        |> g\n}\n', "drop pipe")
        out = self.run_review()
        self.assertIn("| `f` |", out)

    def test_deleting_trailing_comment_and_body_line_reports_function(self):
        self.commit_file(
            'def f(): Unit \\ IO =\n    println(1)\n    // trailing note\n    |> identity\n'
            'def k(): Int32 = 1\n', "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def f(): Unit \\ IO =\n    println(1)\ndef k(): Int32 = 1\n', "drop note")
        self.assertIn("| `f` |", self.run_review())

    def test_deleting_doc_comment_between_functions_reports_the_following_one(self):
        a = 'def a(): Unit \\ IO = println("a")\n'
        b = 'def b(): Unit \\ IO = println("b")\n'
        self.commit_file(a + '/// doc\n' + b, "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(a + b, "delete doc comment")
        out = self.run_review()
        self.assertNotIn("| `a` |", out)
        self.assertIn("| `b` |", out)

    def check_header_deletion(self, between, head_between):
        """Remove `between` (annotations / doc comments of b) from between a and b."""
        a = 'def a(): Unit \\ IO = println("a")\n'
        b = 'def b(): Unit \\ IO = println("b")\n'
        self.commit_file(a + between + b, "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(a + head_between + b, "delete header lines")
        out = self.run_review()
        self.assertNotIn("| `a` |", out)
        self.assertIn("| `b` |", out)

    def test_deleting_a_lone_annotation_reports_the_following_function(self):
        self.check_header_deletion('\n@Deprecated\n', '\n')

    def test_deleting_doc_comment_and_annotation_reports_the_following_function(self):
        self.check_header_deletion('\n/// doc\n@Deprecated\n', '\n')

    def test_deleting_an_annotation_without_blank_line_reports_the_following_function(self):
        self.check_header_deletion('@Deprecated\n', '')

    def test_deleting_one_of_two_annotations_reports_the_following_function(self):
        self.check_header_deletion('@Deprecated\n@Test\n', '@Test\n')

    def test_deleting_a_blank_line_between_functions_reports_nothing(self):
        f = 'def f(): Int32 = 1\n'
        g = 'def g(): Unit \\ IO = println(1)\n'
        self.commit_file(f + '\n\n' + g, "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(f + '\n' + g, "delete a blank line")
        self.assertNotIn("| `g` |", self.run_review())

    def test_deleting_function_with_doc_comment_does_not_report_neighbor(self):
        a = 'def a(): Unit \\ IO = println("a")\n'
        self.commit_file(a + '/// doc\ndef removed(): Unit \\ IO = println("r")\n', "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(a, "delete documented function")
        self.assertNotIn("| `a` |", self.run_review())

    def test_deleting_middle_function_does_not_report_either_neighbor(self):
        a = 'def a(): Unit \\ IO = println("a")\n'
        b = 'def b(): Unit \\ IO = println("b")\n'
        self.commit_file(a + 'def removed(): Unit \\ IO = println("r")\n' + b, "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file(a + b, "delete middle function")
        out = self.run_review()
        self.assertNotIn("| `a` |", out)
        self.assertNotIn("| `b` |", out)

    def test_deletion_only_body_change_reports_effectful_function(self):
        # Use real commits and the public CLI: deleted lines are absent from
        # the added lines, but the surviving function has still changed.
        self.commit_file(
            'def main(): Unit \\ IO =\n    println("removed");\n    println("kept")\n',
            "base",
        )
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def main(): Unit \\ IO =\n    println("kept")\n', "delete statement")
        out = self.run_review()
        self.assertIn("| `main` | `IO` | `A.flix:1` |", out)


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
        adds = pr_review.parse_diff("main", "feature")[0]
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
        adds = pr_review.parse_diff("main", "feature")[0]
        self.assertEqual(adds, {"src/日本語.flix": {1: 'def b(): Int32 = bug!("x")'}})

    def test_path_with_space_is_scanned(self):
        # git ends the header with a tab for such names: `+++ b/a b.flix\t`.
        self.commit_file("def a(): Int32 = 1\n", "base")
        self.git("checkout", "-q", "-b", "feature")
        self.commit_file('def b(): Int32 = bug!("x")\n', "feature", path="src/a b.flix")
        adds = pr_review.parse_diff("main", "feature")[0]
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
        adds = pr_review.parse_diff("main", "feature")[0]
        self.assertEqual(adds, {p: {1: 'def b(): Int32 = bug!("x")'} for p in paths})


class ReadSourceTest(GitRepo):
    def test_utf8_content_is_decoded_regardless_of_locale(self):
        # Decoding git output with the locale encoding (e.g. cp932) raises on these bytes.
        self.commit_file('// 日本語のコメント\ndef b(): Int32 = bug!("x")\n', "base")
        lines = pr_review.mask_code(pr_review.read_source("A.flix", "main"))
        self.assertIn("bug!", lines[1])

    def test_invalid_utf8_content_does_not_crash(self):
        with open("A.flix", "wb") as f:
            f.write(b'// caf\xe9\ndef b(): Int32 = bug!("x")\n')
        self.git("add", "A.flix")
        self.git("commit", "-q", "-m", "latin-1")
        lines = pr_review.mask_code(pr_review.read_source("A.flix", "main"))
        self.assertIn("bug!", lines[1])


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


def read_workflow():
    with open(WORKFLOW, encoding="utf-8") as f:
        return f.read()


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
    def test_unit_tests_run_before_review(self):
        wf = read_workflow()
        self.assertIn("unittest", wf)
        self.assertLess(wf.index("unittest"), wf.index("- name: Generate review"))

    def test_workflow_looks_up_comments_by_the_script_marker(self):
        # The workflow finds its previous comment by this marker, duplicated from the script.
        self.assertIn(pr_review.MARKER, read_workflow())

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
        script = script.replace("${{ github.repository }}", "o/r")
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
        env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"], PR="7", GH_TOKEN="x")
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
