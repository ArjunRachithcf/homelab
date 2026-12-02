"""paperless/vision-ocr.py: which text counts as poor, when the model's text is kept, and that a post-consume run
never fails Paperless' consume."""
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def load():
    spec = importlib.util.spec_from_file_location("vision_ocr", ROOT / "paperless/vision-ocr.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


V = load()

LETTER = ("Service de la population et des migrants. Monsieur, nous avons examiné votre demande d'octroi du permis "
          "d'établissement et vous prions de nous faire parvenir les documents suivants avant la fin du mois. "
          "Veuillez agréer, Monsieur, nos salutations distinguées.")
NOISE = ("Page r~ervee aux autorltts comp~tentes pour dellvrer le p.isseport Paglno resi!.IYOdo \" las ovtor!dode$ "
         "I foibehald! de pasudstedcndt mJ1uJ,g1'eder t Amtlich, Vermr~e \"p;,cp,{cra, yra n~ apxtS,ray tbw 0p;.•tx>1 "
         "m~ fKOQ(Jr; ,ou ffia6drQP.& f f'tJCt! rt!stl}'ed 1w'l#Wng ~l:wnvcs Leotfuma = < © + ® œ = 3 2 >> >>> 4 % ii")
PERMIT = ("TITRE DE SÉJOUR\nNOM, PRÉNOM\nRACHITH\nArjun\nSEXE\nM\nNATIONALITÉ\nIND\nCATÉGORIE DU TITRE\n"
          "Autorisation B membre de la famille\nDATE DE NAISSANCE\nVALIDITÉ DU TITRE\nOBSERVATIONS\n"
          "Regroupement familial\nActivité lucrative autorisée")


class Quality(unittest.TestCase):
    def test_empty_and_short_text_is_poor(self):
        self.assertTrue(V.is_poor(""))
        self.assertTrue(V.is_poor(None))
        self.assertTrue(V.is_poor("Scanned by CamScanner Scanned by CamScanner"))

    def test_a_real_letter_is_not_poor(self):
        self.assertGreaterEqual(len(LETTER), V.MIN_CHARS)
        self.assertFalse(V.is_poor(LETTER))

    def test_a_broken_text_layer_is_poor_even_when_long(self):
        self.assertGreaterEqual(len(NOISE), V.MIN_CHARS)
        self.assertTrue(V.is_poor(NOISE))

    def test_words_need_letters_and_a_vowel(self):
        self.assertEqual(V.good_words("Monsieur, «demande» 2026 RSR ee x 756.1358 Râpes"), 3)  # Monsieur demande Râpes

    def test_the_models_text_is_kept_only_when_clearly_better(self):
        self.assertTrue(V.is_better(PERMIT, ""))
        self.assertTrue(V.is_better(PERMIT, NOISE[:60]))
        self.assertFalse(V.is_better("Passeport [unreadable]", ""))   # too little to trust
        self.assertFalse(V.is_better(PERMIT, PERMIT + " " + LETTER))   # Paperless' own is as good

    def test_clean_drops_code_fences_and_blank_runs(self):
        self.assertEqual(V.clean("```text\nNOM\n\n\n\nRACHITH\n```"), "NOM\n\nRACHITH")

    def test_clean_drops_machine_readable_lines(self):
        self.assertEqual(V.clean("NOM\nRACHITH\nP<INDRACHITH<<ARJUN<<<<<<<<<<<<\nBA1234<<<<<5IND"), "NOM\nRACHITH")

    def test_unreadable_is_not_a_word_and_a_run_of_it_is_kept_once(self):
        self.assertEqual(V.good_words("Passport [unreadable] [unreadable]"), 1)
        self.assertEqual(V.clean("NOM\n[unreadable]\n[unreadable]\n[unreadable]\nFIN"), "NOM\n[unreadable]\nFIN")
        self.assertFalse(V.is_better("Passeport\n" + "[unreadable]\n" * 40, ""))

    def test_a_failing_page_does_not_lose_the_others(self):
        import urllib.error
        err = urllib.error.HTTPError("u", 500, "x", {}, None)
        err.read = lambda *a: b'{"error":"prediction aborted, token repeat limit reached"}'
        with mock.patch.object(V, "page_images", return_value=[Path("a"), Path("b")]), \
                mock.patch.object(V, "transcribe", side_effect=[err, "TITRE DE SEJOUR"]), mock.patch("builtins.print"):
            self.assertEqual(V.read_document(Path("x.pdf"), "application/pdf"), "TITRE DE SEJOUR")


class Doc:
    def __init__(self, content, pk=7, mime="application/pdf"):
        self.content, self.pk, self.mime_type, self.source_path = content, pk, mime, "/nowhere/x.pdf"


class Process(unittest.TestCase):
    def test_good_text_is_left_alone_without_asking_the_model(self):
        with mock.patch.object(V, "read_document") as read:
            self.assertFalse(V.process(Doc(LETTER), dry_run=False, then_ai=True, log=lambda m: None))
        read.assert_not_called()

    def test_poor_text_is_replaced_then_the_ai_runs(self):
        doc = Doc("")
        with mock.patch.object(V, "read_document", return_value=PERMIT), mock.patch.object(V, "store") as store, \
                mock.patch.object(V, "run_ai_workflows", return_value=["AI"]) as ai:
            self.assertTrue(V.process(doc, dry_run=False, then_ai=True, log=lambda m: None))
        store.assert_called_once_with(doc, PERMIT)
        ai.assert_called_once_with(doc)

    def test_a_new_version_gets_the_text_but_not_the_ai(self):
        doc = Doc("")
        doc.root_document_id = 3
        with mock.patch.object(V, "read_document", return_value=PERMIT), mock.patch.object(V, "store") as store, \
                mock.patch.object(V, "run_ai_workflows") as ai:
            self.assertTrue(V.process(doc, dry_run=False, then_ai=True, log=lambda m: None))
        store.assert_called_once()
        ai.assert_not_called()

    def test_backfill_keeps_titles_and_tags(self):
        with mock.patch.object(V, "read_document", return_value=PERMIT), mock.patch.object(V, "store"), \
                mock.patch.object(V, "run_ai_workflows") as ai:
            V.process(Doc(""), dry_run=False, then_ai=False, log=lambda m: None)
        ai.assert_not_called()

    def test_dry_run_changes_nothing(self):
        with mock.patch.object(V, "read_document", return_value=PERMIT), mock.patch.object(V, "store") as store:
            self.assertTrue(V.process(Doc(""), dry_run=True, then_ai=True, log=lambda m: None))
        store.assert_not_called()

    def test_worse_text_is_not_stored(self):
        with mock.patch.object(V, "read_document", return_value="[unreadable]"), mock.patch.object(V, "store") as store:
            self.assertFalse(V.process(Doc(""), dry_run=False, then_ai=True, log=lambda m: None))
        store.assert_not_called()


class PostConsume(unittest.TestCase):
    def test_off_switch(self):
        with mock.patch.dict(os.environ, {"PAPERLESS_VISION_OCR": "false", "PAPERLESS_VERSION_HINTS": "false", "DOCUMENT_ID": "1"}), \
                mock.patch.object(V, "django") as dj:
            self.assertEqual(V.main([]), 0)
        dj.assert_not_called()

    def test_a_failure_never_fails_the_consume(self):
        with mock.patch.dict(os.environ, {"DOCUMENT_ID": "1"}), \
                mock.patch.object(V, "django", side_effect=RuntimeError("no Django here")), \
                mock.patch("builtins.print"):
            self.assertEqual(V.main([]), 0)

    def test_by_hand_as_root_is_refused(self):
        with mock.patch.object(V.os, "geteuid", return_value=0), mock.patch("builtins.print"):
            self.assertEqual(V.main(["--backfill"]), 2)


if __name__ == "__main__":
    unittest.main()
