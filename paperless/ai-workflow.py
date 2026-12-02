# Paperless AI workflow (RUNBOOK.md step 6b), through Paperless' own serializer (same checks as the UI).
# docker compose exec -T paperless python3 manage.py shell < paperless/ai-workflow.py
# Run it again to undo changes made in the UI: it sets the workflow to exactly this.
from documents.models import MatchingModel as M, Workflow, WorkflowAction as A, WorkflowTrigger as T
from documents.serialisers import WorkflowSerializer
F = A.AISuggestionField
data = {
  "name": "AI: fill in new documents",
  "order": 0, "enabled": True,
  # Only when a document is added (a scheduled re-run rewrites every document again and again), and only with
  # 200+ characters of text: an ID card's scan gives a few garbled words, and a title from those is invented.
  "triggers": [{"type": T.WorkflowTriggerType.DOCUMENT_ADDED, "sources": [1,2,3,4],
                "matching_algorithm": M.MATCH_REGEX, "match": r"[\s\S]{200}", "is_insensitive": True}],
  "actions": [
    # Scanner names ("Adobe Scan 22 Jun 2026") are never worth keeping
    {"type": A.WorkflowActionType.APPLY_AI_SUGGESTIONS, "order": 0,
     "ai_suggestion_fields": [F.TITLE], "ai_overwrite_existing": True, "ai_create_missing": False},
    # Only where empty, only existing items (a model left to name things makes a tag of every name, number and
    # date it reads); created date stays with Paperless' parser
    {"type": A.WorkflowActionType.APPLY_AI_SUGGESTIONS, "order": 1,
     "ai_suggestion_fields": [F.TAGS, F.CORRESPONDENT, F.DOCUMENT_TYPE],
     "ai_overwrite_existing": False, "ai_create_missing": False},
  ],
}
old = Workflow.objects.filter(name=data["name"]).first()
s = WorkflowSerializer(old, data=data) if old else WorkflowSerializer(data=data)
if s.is_valid():
    w = s.save()
    print("updated" if old else "created", "workflow", w.pk,
          [(a.order, a.ai_suggestion_fields, a.ai_overwrite_existing, a.ai_create_missing) for a in w.actions.order_by("order")],
          [(t.type, t.sources, t.matching_algorithm, t.match) for t in w.triggers.all()])
else:
    print("INVALID", s.errors)
