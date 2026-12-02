"""paperless/version-hint.py: which older documents are candidates, reading the model's answer, marking only on a yes;
and paperless/vision-ocr.py calling it after a new document is stored."""
import datetime as dt
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


H = load("version_hint", "paperless/version-hint.py")
V = load("vision_ocr", "paperless/vision-ocr.py")


class Doc:
    def __init__(self, pk, created, owner_id=1, root=None, content="text", title="t"):
        self.pk, self.created, self.owner_id, self.root_document_id = pk, dt.date(*created), owner_id, root
        self.content, self.title = content, title

    def refresh_from_db(self):
        pass


NEW = Doc(50, (2026, 11, 26))


class Pick(unittest.TestCase):
    def test_older_same_owner_root_documents_above_the_score_best_first(self):
        docs = {1: Doc(1, (2025, 1, 1)), 2: Doc(2, (2024, 1, 1)), 3: Doc(3, (2026, 1, 1))}
        got = H.pick({1: 0.85, 2: 0.95, 3: 0.79}, docs, NEW)
        self.assertEqual([d.pk for d in got], [2, 1])

    def test_never_newer_another_owners_a_version_row_or_itself(self):
        docs = {1: Doc(1, (2027, 1, 1)), 2: Doc(2, (2025, 1, 1), owner_id=2), 3: Doc(3, (2025, 1, 1), root=9),
                50: NEW, 4: None}
        self.assertEqual(H.pick({1: 0.99, 2: 0.99, 3: 0.99, 50: 1.0, 4: 0.99}, docs, NEW), [])

    def test_same_day_the_earlier_added_counts_as_older(self):
        docs = {10: Doc(10, (2026, 11, 26)), 60: Doc(60, (2026, 11, 26))}
        self.assertEqual([d.pk for d in H.pick({10: 0.9, 60: 0.9}, docs, NEW)], [10])

    def test_at_most_three(self):
        docs = {i: Doc(i, (2020, 1, i)) for i in range(1, 7)}
        self.assertEqual(len(H.pick({i: 0.9 for i in docs}, docs, NEW)), H.MAX_CANDIDATES)


class Parse(unittest.TestCase):
    def test_yes_only_on_an_explicit_true(self):
        self.assertEqual(H.parse('{"newer_version": true, "reason": "renewed permit"}'), (True, "renewed permit"))
        self.assertFalse(H.parse('{"newer_version": "true"}')[0])
        self.assertFalse(H.parse('{"newer_version": false}')[0])
        self.assertFalse(H.parse("I think yes")[0])
        self.assertFalse(H.parse("")[0])
        self.assertTrue(H.parse('```json\n{"newer_version": true}\n```')[0])


class Hint(unittest.TestCase):
    def run_hint(self, answers, dry_run=False, doc=NEW):
        old = {1: Doc(1, (2024, 1, 1)), 2: Doc(2, (2023, 1, 1))}
        docs_mod = mock.MagicMock()
        docs_mod.Document.objects.in_bulk.return_value = old
        with mock.patch.dict("sys.modules", {"documents": mock.MagicMock(), "documents.models": docs_mod}), \
                mock.patch.object(H, "similar", return_value={1: 0.9, 2: 0.88}), \
                mock.patch.object(H, "ask", side_effect=answers), mock.patch.object(H, "mark") as mark:
            found = H.hint(doc, dry_run=dry_run, log=lambda m: None)
        return found, mark

    def test_marks_only_what_the_model_calls_a_newer_version(self):
        found, mark = self.run_hint([(False, "another person"), (True, "renewed")])
        self.assertEqual(found, [2])
        self.assertEqual([c.args[1].pk for c in mark.call_args_list], [2])

    def test_dry_run_marks_nothing(self):
        found, mark = self.run_hint([(True, "x"), (True, "y")], dry_run=True)
        self.assertEqual(found, [1, 2])
        mark.assert_not_called()

    def test_a_version_row_or_an_empty_document_is_skipped(self):
        for doc in (Doc(51, (2026, 1, 1), root=3), Doc(52, (2026, 1, 1), content="  ")):
            with mock.patch.object(H, "similar") as similar:
                self.assertEqual(H.hint(doc, dry_run=False, log=lambda m: None), [])
            similar.assert_not_called()


class PostConsume(unittest.TestCase):
    def post_consume(self, env):
        doc = Doc(50, (2026, 1, 1))
        docs_mod = mock.MagicMock()
        docs_mod.Document.objects.filter.return_value = [doc]
        with mock.patch.dict(os.environ, {"DOCUMENT_ID": "50", **env}), mock.patch.object(V, "django"), \
                mock.patch.dict("sys.modules", {"documents": mock.MagicMock(), "documents.models": docs_mod}), \
                mock.patch.object(V, "process", return_value=False) as process, \
                mock.patch.object(V, "version_hints") as hints, mock.patch("builtins.print"):
            self.assertEqual(V.main([]), 0)
        return process, hints

    def test_a_new_document_gets_the_text_check_then_the_hint(self):
        process, hints = self.post_consume({})
        process.assert_called_once()
        hints.assert_called_once()

    def test_hints_still_run_with_vision_off(self):
        process, hints = self.post_consume({"PAPERLESS_VISION_OCR": "false"})
        process.assert_not_called()
        hints.assert_called_once()

    def test_a_failing_hint_never_fails_the_consume(self):
        doc = Doc(50, (2026, 1, 1))
        docs_mod = mock.MagicMock()
        docs_mod.Document.objects.filter.return_value = [doc]
        with mock.patch.dict(os.environ, {"DOCUMENT_ID": "50"}), mock.patch.object(V, "django"), \
                mock.patch.dict("sys.modules", {"documents": mock.MagicMock(), "documents.models": docs_mod}), \
                mock.patch.object(V, "process", return_value=False), \
                mock.patch.object(V, "version_hints", side_effect=RuntimeError("model busy")), \
                mock.patch("builtins.print"):
            self.assertEqual(V.main([]), 0)

    def test_by_hand_never_hints(self):
        with mock.patch.object(V.os, "geteuid", return_value=1000), mock.patch.object(V, "django"), \
                mock.patch.dict("sys.modules", {"documents": mock.MagicMock(), "documents.models": mock.MagicMock()}), \
                mock.patch.object(V, "process", return_value=False), \
                mock.patch.object(V, "version_hints") as hints, mock.patch("builtins.print"):
            V.main(["--doc", "50"])
        hints.assert_not_called()


if __name__ == "__main__":
    unittest.main()
