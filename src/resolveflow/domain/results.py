from sqlalchemy import select

from resolveflow.storage.models import Effect, record
from resolveflow.tools.contracts import FinalResponse


def final_for(session, run, outcome, explanation, evidence=None):
    effects = list(session.scalars(select(Effect).where(Effect.run_id == run.id)))
    return FinalResponse(
        outcome=outcome,
        explanation=explanation,
        evidence_ids=evidence
        or [o["observation_id"] for o in run.state.get("observations", [])][-12:],
        missing_information=(run.clarification or {}).get("fields", []),
        proposal_id=run.proposal_id,
        action_ids=[e.id for e in effects],
    ).model_dump() | {
        "mode": run.mode,
        "run_id": run.id,
        "committed_effects": [record(e) for e in effects],
        "simulated": True,
    }
