#!/usr/bin/env python3
"""Paperless: point out when a new document is probably a newer version of one already there (RUNBOOK.md step 6b).

A renewed ID, a new residence permit, a re-signed contract arrive as separate documents. Paperless 3.3 keeps versions
under one document ("Merge as versions"), but never merges on its own, and neither does this: a wrong merge hides a
document. It suggests instead. The closest older documents in Paperless' own similarity index (same owner) are
candidates; the local model (Paperless AI's) decides whether the new one is really a newer version of one of them:
the same kind of document, for the same person or the same matter, updated, renewed or re-issued. This month's
invoice is not a version of last month's, nor one person's ID of another's. A yes sets the document link field
"Possible version of" on both; a person filters on it, checks, and merges.

Called by paperless/vision-ocr.py after a new document is stored (post-consume). By hand, as Paperless' own user:
    docker compose exec -T -u paperless paperless /usr/src/paperless/scripts/version-hint.py --all [--dry-run]
    ... --doc ID [--dry-run]
PAPERLESS_VERSION_HINTS=false turns it off.
"""
import json
import os
import re
import sys
import urllib.request

FIELD = "Possible version of"
MIN_SCORE = 0.8           # Paperless' similarity: versions and copies 0.87-0.99, related but different up to ~0.85
MAX_CANDIDATES = 3
EXCERPT = 2500            # characters of each document the model compares
PROMPT = """You compare two documents from a family's archive. NEW was just added; OLDER was there before.

Is NEW a newer version of OLDER: the same kind of document, for the same person or the same matter, that was updated,
renewed, re-issued, corrected, translated or signed (e.g. a renewed passport or permit of the same person, a re-signed
or amended copy of the same contract, an identical copy)?

It is NOT a version when it is a separate document of the same kind: another month's or year's invoice, statement or
tax assessment, another person's ID or certificate, another country's passport of the same person, a reply or a
request about the other document, another decision in the same case.

Answer with JSON only: {{"newer_version": true or false, "reason": "a few words"}}

OLDER (created {older_created}, title: {older_title}):
{older}

NEW (created {new_created}, title: {new_title}):
{new}
"""


def excerpt(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:EXCERPT]


def pick(scored: dict, docs: dict, new) -> list:
    """Candidates: other root documents of the same owner, at least MIN_SCORE, not newer than the new one."""
    out = []
    for pk, score in sorted(scored.items(), key=lambda kv: -kv[1]):
        old = docs.get(pk)
        if (old is None or pk == new.pk or score < MIN_SCORE or getattr(old, "root_document_id", None) is not None
                or old.owner_id != new.owner_id or (old.created, old.pk) > (new.created, new.pk)):
            continue
        out.append(old)
        if len(out) == MAX_CANDIDATES:
            break
    return out


def parse(answer: str) -> tuple[bool, str]:
    m = re.search(r"\{.*\}", answer or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    return d.get("newer_version") is True, str(d.get("reason", ""))[:200]


def ask(new, old) -> tuple[bool, str]:
    endpoint = os.environ.get("PAPERLESS_AI_LLM_ENDPOINT", "http://ollama:11434")
    model = os.environ.get("PAPERLESS_AI_LLM_MODEL", "gemma4:12b")
    prompt = PROMPT.format(older_created=old.created, older_title=old.title, older=excerpt(old.content),
                           new_created=new.created, new_title=new.title, new=excerpt(new.content))
    body = {"model": model, "prompt": prompt, "stream": False, "think": False, "format": "json",
            "options": {"temperature": 0, "num_predict": 200}}
    req = urllib.request.Request(endpoint.rstrip("/") + "/api/generate", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=int(os.environ.get("PAPERLESS_AI_LLM_REQUEST_TIMEOUT", "300"))) as r:
        return parse(json.load(r).get("response", ""))


def similar(doc) -> dict:
    from paperless_ai.indexing import retrieve_similar_nodes
    best = {}
    for n in retrieve_similar_nodes(doc, top_k=10):
        pk = int(n.node.metadata.get("document_id"))
        best[pk] = max(best.get(pk, 0.0), n.score or 0.0)
    return best


def mark(doc, old) -> None:
    """The link field on the new document, reflected onto the older one (as Paperless' own API does)."""
    from documents.bulk_edit import reflect_doclinks
    from documents.models import CustomField, CustomFieldInstance
    field, _ = CustomField.objects.get_or_create(name=FIELD, defaults={"data_type": CustomField.FieldDataType.DOCUMENTLINK})
    inst, _ = CustomFieldInstance.objects.get_or_create(document=doc, field=field)
    ids = sorted(set(inst.value_document_ids or []) | {old.pk})
    inst.value_document_ids = ids
    inst.save()
    reflect_doclinks(doc, field, ids)


def hint(doc, *, dry_run: bool, log) -> list[int]:
    """The older documents this one is probably a newer version of (marked unless dry_run)."""
    if not (doc.content or "").strip() or getattr(doc, "root_document_id", None) is not None:
        return []
    from documents.models import Document
    scored = similar(doc)
    found = []
    for old in pick(scored, Document.objects.in_bulk(list(scored)), doc):
        yes, reason = ask(doc, old)
        log(f"document {doc.pk} vs {old.pk} ({scored[old.pk]:.2f}): {'newer version' if yes else 'no'}: {reason}")
        if yes:
            found.append(old.pk)
            if not dry_run:
                mark(doc, old)
    return found


def main(argv: list[str]) -> int:
    def log(msg):
        print(f"version-hint: {msg}", flush=True)

    if os.environ.get("PAPERLESS_VERSION_HINTS", "true").lower() == "false":
        return 0
    if os.geteuid() == 0:
        log("run it as Paperless' user: docker compose exec -u paperless ...")
        return 2
    sys.path.insert(0, "/usr/src/paperless/src")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
    import django
    django.setup()
    from documents.models import Document
    if "--all" in argv:
        docs = Document.objects.filter(root_document__isnull=True).order_by("pk")
    elif "--doc" in argv:
        docs = Document.objects.filter(pk=int(argv[argv.index("--doc") + 1]))
    else:
        log(__doc__.strip().splitlines()[0])
        return 2
    n = 0
    for doc in docs:
        try:
            n += bool(hint(doc, dry_run="--dry-run" in argv, log=log))
        except Exception as e:
            log(f"document {doc.pk}: {type(e).__name__}: {e}")
    log(f"{n} document(s) look like a newer version of another")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
