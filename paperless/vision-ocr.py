#!/usr/bin/env python3
"""Paperless: read the scans Tesseract can't with the local vision model (RUNBOOK.md step 6b).

ID cards and passports (security print behind the letters) and a phone app's broken text layer give Paperless a few
garbled words, so search finds nothing and the AI invents a title. Gemma 4 (Paperless AI's own model, on Ollama here;
nothing leaves the machine) reads them well. This script asks it for a transcription of such a document and keeps it
when it is better than what Paperless has.

- Post-consume script (PAPERLESS_POST_CONSUME_SCRIPT; Paperless sets DOCUMENT_ID): after a new document is stored.
  Paperless ran its workflows before this, on the poor text, so the AI workflow (paperless/ai-workflow.py: 200+
  characters) skipped it; once the text is better, its AI actions run here. Never fails the consume: always exit 0.
- Then, for every new document, paperless/version-hint.py: is it probably a newer version of one already there?
- By hand, as Paperless' own user (the search index belongs to it):
    docker compose exec -T -u paperless paperless /usr/src/paperless/scripts/vision-ocr.py --backfill [--dry-run]
    ... --doc ID [--dry-run]
  Existing documents get the text only: their titles and tags stay.

PAPERLESS_VISION_OCR=false turns it off. The model is PAPERLESS_VISION_OCR_MODEL, else Paperless AI's.
"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

MAX_PAGES = 6             # an ID is 1-2 pages; a long scan's first pages are what the title and tags need
MAX_SIDE = 2000           # pixels: enough for an ID card's small print, bounded for the model
MIN_CHARS = 200           # the AI workflow's own threshold
MIN_WORD_RATIO = 0.3      # below this, most of the "text" is OCR noise
MAX_TOKENS = 2048         # per page: a dense letter is ~1000; a model caught in a loop stops here, not at 32k
# Not the machine-readable lines of an ID (P<IND...<<<<): their runs of "<" send the model into a loop, and their
# facts are printed in the fields above them
PROMPT = ("Transcribe all text visible in this scanned document page exactly as printed, in reading order, in its "
          "own language. Include names, numbers and dates. Skip the machine-readable zone of ID documents (the "
          "lines made of capitals and < signs). Plain text only, no commentary, no formatting. Write [unreadable] "
          "for a part you cannot read; never guess.")

_TOKEN_STRIP = ".,;:!?()[]{}«»\"'“”‘’/-–—*"
_WORD = re.compile(r"[^\W\d_]{3,}")
_VOWEL = re.compile(r"[aeiouyàâäéèêëîïôöûüùœæ]", re.I)


def good_words(text: str) -> int:
    """Tokens that look like words: letters only, three or more, with a vowel (OCR noise rarely has one)."""
    n = 0
    for tok in (text or "").split():
        tok = tok.strip(_TOKEN_STRIP)
        if _WORD.fullmatch(tok) and _VOWEL.search(tok) and tok.lower() != "unreadable":
            n += 1
    return n


def is_poor(text: str) -> bool:
    text = (text or "").strip()
    if len(text) < MIN_CHARS:
        return True
    tokens = len(text.split())
    return good_words(text) / tokens < MIN_WORD_RATIO


def is_better(new: str, old: str) -> bool:
    """Keep the model's text only when it has clearly more real words than Paperless' own."""
    g = good_words(new)
    return g >= 10 and g >= 1.2 * good_words(old)


def clean(text: str) -> str:
    text = re.sub(r"^```[a-z]*\n|\n?```\s*$", "", (text or "").strip())
    text = re.sub(r"^.*<{5,}.*$", "", text, flags=re.M)   # a machine-readable line it wrote anyway
    text = re.sub(r"(\[unreadable\]\s*){2,}", "[unreadable]\n", text)  # a bad scan's run of them, once
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def page_images(path: Path, mime: str, tmp: Path) -> list[Path]:
    """JPEGs of the first pages, longest side at most MAX_SIDE."""
    from PIL import Image  # Paperless ships Pillow
    if mime == "application/pdf":
        subprocess.run(["pdftoppm", "-r", "200", "-f", "1", "-l", str(MAX_PAGES), "-jpeg", str(path), str(tmp / "p")],
                       check=True, capture_output=True, timeout=300)
        frames = [Image.open(p) for p in sorted(tmp.glob("p-*.jpg"))]
    elif mime.startswith("image/"):
        img = Image.open(path)
        frames = []
        for i in range(min(getattr(img, "n_frames", 1), MAX_PAGES)):
            img.seek(i)
            frames.append(img.copy())
    else:
        return []
    out = []
    for i, im in enumerate(frames):
        im = im.convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        p = tmp / f"page-{i:02d}.jpg"
        im.save(p, "JPEG", quality=90)
        out.append(p)
    return out


def transcribe(image: Path, endpoint: str, model: str, timeout: int) -> str:
    # think: False: Gemma 4 would otherwise reason about the page first and spend the token budget on that
    body = {"model": model, "prompt": PROMPT, "stream": False, "think": False,
            "options": {"temperature": 0, "num_predict": MAX_TOKENS},
            "images": [base64.b64encode(image.read_bytes()).decode()]}
    req = urllib.request.Request(endpoint.rstrip("/") + "/api/generate", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return clean(json.load(r).get("response", ""))


def read_document(path: Path, mime: str) -> str:
    endpoint = os.environ.get("PAPERLESS_AI_LLM_ENDPOINT", "http://ollama:11434")
    model = os.environ.get("PAPERLESS_VISION_OCR_MODEL") or os.environ.get("PAPERLESS_AI_LLM_MODEL", "gemma4:12b")
    timeout = int(os.environ.get("PAPERLESS_AI_LLM_REQUEST_TIMEOUT", "300"))
    texts = []
    with tempfile.TemporaryDirectory() as d:
        for i, page in enumerate(page_images(path, mime, Path(d)), 1):
            try:
                texts.append(transcribe(page, endpoint, model, timeout))
            except urllib.error.HTTPError as e:  # e.g. "token repeat limit reached": the other pages still count
                print(f"vision-ocr: page {i}: HTTP {e.code} {e.read()[:200].decode(errors='replace')}", flush=True)
    return "\n\n".join(t for t in texts if t)


def django():
    sys.path.insert(0, "/usr/src/paperless/src")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
    import django as dj
    dj.setup()
    import paperless.celery  # noqa: F401  (the broker for .delay)


def store(doc, text: str) -> None:
    """As Paperless' own content update: no save() (file handling), then the search and AI indexes."""
    from documents.caching import clear_document_caches
    from documents.models import Document
    from documents.search import get_backend
    from paperless.config import AIConfig
    Document.objects.filter(pk=doc.pk).update(content=text)
    doc.refresh_from_db()
    clear_document_caches(doc.pk)
    get_backend().add_or_update(doc)
    if AIConfig().llm_index_enabled:
        from paperless_ai.indexing import llm_index_add_or_update_document
        llm_index_add_or_update_document(doc)


def run_ai_workflows(doc) -> list[str]:
    """The AI actions of every enabled 'document added' workflow that matches now, as Paperless would have run them."""
    from documents.matching import document_matches_workflow
    from documents.models import Workflow, WorkflowAction, WorkflowTrigger
    from documents.tasks import apply_ai_suggestions
    added = WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED
    ai = WorkflowAction.WorkflowActionType.APPLY_AI_SUGGESTIONS
    ran = []
    for wf in Workflow.objects.filter(enabled=True, triggers__type=added, actions__type=ai).distinct().order_by("order"):
        if document_matches_workflow(doc, wf, added):
            for action in wf.actions.filter(type=ai).order_by("order"):
                apply_ai_suggestions.delay(action.pk, doc.pk)
            ran.append(wf.name)
    return ran


def process(doc, *, dry_run: bool, then_ai: bool, log) -> bool:
    if not is_poor(doc.content):
        return False
    new = read_document(Path(doc.source_path), doc.mime_type)
    if not is_better(new, doc.content or ""):
        log(f"document {doc.pk}: the model's text is no better ({good_words(new)} words vs "
            f"{good_words(doc.content or '')}), kept")
        return False
    log(f"document {doc.pk}: {good_words(doc.content or '')} -> {good_words(new)} words"
        + (" (dry run)" if dry_run else ""))
    if dry_run:
        return True
    store(doc, new)
    # A new version of a document (Paperless 3.3) is its own row under the original: its text counts (the newest
    # version's is the document's), but titles and tags live on the original, which the AI left alone for a version
    if then_ai and getattr(doc, "root_document_id", None) is None:
        log(f"document {doc.pk}: AI workflows {run_ai_workflows(doc) or 'none matched'}")
    return True


def version_hints(doc, log) -> None:
    """paperless/version-hint.py, mounted next to this script."""
    if os.environ.get("PAPERLESS_VERSION_HINTS", "true").lower() == "false":
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("version_hint", Path(__file__).resolve().with_name("version-hint.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    doc.refresh_from_db()
    m.hint(doc, dry_run=False, log=lambda msg: log(f"version hint: {msg}"))


def main(argv: list[str]) -> int:
    def log(msg):
        print(f"vision-ocr: {msg}", flush=True)

    vision = os.environ.get("PAPERLESS_VISION_OCR", "true").lower() != "false"
    by_hand = bool(argv)
    if not vision and (by_hand or os.environ.get("PAPERLESS_VERSION_HINTS", "true").lower() == "false"):
        return 0
    if by_hand and os.geteuid() == 0:
        log("run it as Paperless' user: docker compose exec -u paperless ...")
        return 2
    dry_run = "--dry-run" in argv
    try:
        django()
        from documents.models import Document
        if "--backfill" in argv:
            docs = Document.objects.order_by("pk")
        elif "--doc" in argv:
            docs = Document.objects.filter(pk=int(argv[argv.index("--doc") + 1]))
        elif not by_hand and os.environ.get("DOCUMENT_ID"):
            docs = Document.objects.filter(pk=int(os.environ["DOCUMENT_ID"]))
        else:
            log(__doc__.strip().splitlines()[0])
            return 2 if by_hand else 0
        changed = 0
        for doc in docs:
            try:
                changed += vision and process(doc, dry_run=dry_run, then_ai=not by_hand, log=log)
            except Exception as e:  # one unreadable file or a busy model never stops the rest
                log(f"document {doc.pk}: {type(e).__name__}: {e}")
            if not by_hand:  # after the text is right: is it a newer version of one already there?
                try:
                    version_hints(doc, log)
                except Exception as e:
                    log(f"document {doc.pk}: version hint: {type(e).__name__}: {e}")
        if by_hand:
            log(f"{changed} document(s) {'would get' if dry_run else 'got'} the model's text")
    except Exception as e:
        log(f"{type(e).__name__}: {e}")
        return 1 if by_hand else 0  # a post-consume failure would mark a stored document as failed
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
