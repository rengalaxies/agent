"""Synthetic comparison of release-review workflows; no network or writer roles."""
from collections import Counter
from dataclasses import replace
import json
import random

from examples.release_passport.handoff import prepare, review
from examples.release_passport.passport import evaluate, issue_receipt
from examples.release_passport.rollout_scope import inventory_digest, select
from examples.release_passport.test_handoff import fixture, receipts, h

KINDS=("clean","same_approved_checks_next_release","missing_receipt","other_cohort",
       "old_candidate","stale_inventory","owner_test_failure","copied_notification")


def hand_config(inventory,pin,c,expected_plans,observations):
    """Strong CI control with separate inventory and a handcrafted per-case plan.

    Plans (including accepted policies, scope binds and check owners) are supplied by
    a test author here. In real hand configuration a team must maintain these.
    This function intentionally does not call composite handoff.review/prepare.
    """
    sel=select(inventory,pin,now=50)
    if sel.blockers or set(c)!=set(sel.eligible) or set(observations)-set(c):
        return "HOLD"
    for row in sel.eligible:
        p,q=expected_plans[row]
        unique={r.signature:r for r in observations.get(row,())}
        if evaluate(p,q,tuple(unique.values()),now=50).verdict!="READY_FOR_REVIEW":
            return "HOLD"
    return "READY_FOR_REVIEW"


def go():
    rng=random.Random(12046)
    metrics={k:Counter() for k in ("http_green","signed_ci_exact_scope","impactmap")}
    per_kind={}
    scenarios=list(KINDS)*48
    for index,kind in enumerate(scenarios):
        inv,pin,configs,keys=fixture(index)
        pack=receipts(inv,pin,configs,keys)
        # The strongest CI control is supplied the same scopes and exact policies.
        # It does not need product privileges; this line constructs the manual setup.
        plans,_=prepare(inv,pin,configs,review_id="review-1",now=50)
        destination=rng.choice(inv.reachable)
        other=next(x for x in inv.reachable if x!=destination)
        expected="READY_FOR_REVIEW" if kind in (KINDS[0],KINDS[1],KINDS[-1]) else "HOLD"
        if kind=="same_approved_checks_next_release":
            # An earlier build held an obligation on the same team. Its absence
            # from the latest search is not an authorization to drop it.
            old=replace(inv, generation=f'prior-{index}', artifact=h(f'earlier {index}'))
            old_pin=replace(pin, generation=old.generation, artifact=old.artifact,
                            inventory_sha256=inventory_digest(old))
            old_plans,_=prepare(old,old_pin,configs,review_id="prior-review",now=50)
            c2={q:replace(value,discovery=replace(value.discovery,consumers=()),prior=old_plans[q][1])
                for q,value in configs.items()}
            pack=receipts(inv,pin,c2,keys)
            configs=c2
            plans,_=prepare(inv,pin,configs,review_id="review-1",now=50)
            assert all(q.required_consumers==("finance","reporting") for _,q in plans.values())
        elif kind=="missing_receipt":
            pack[destination]=pack[destination][:-1]
        elif kind=="other_cohort":
            pack[destination]=pack[other]
        elif kind=="old_candidate":
            old,old_pin,old_cfg,old_keys=fixture(index+10_000)
            # Same consumer keys and contracts, different actual version.
            old_cfg={q:replace(val,policy=configs[q].policy) for q,val in old_cfg.items()}
            pack[destination]=receipts(old,old_pin,old_cfg,keys)[destination]
        elif kind=="stale_inventory":
            inv=replace(inv,reachable=(destination,))
            assert inventory_digest(inv)!=pin.inventory_sha256
        elif kind=="owner_test_failure":
            p,q=plans[destination]; check=p.checks[0]
            failed=issue_receipt(q,check,keys[check.consumer],result="FAIL",result_sha256=h("business failed"),
                                 issued_at=49,expires_at=65)
            pack[destination]=(failed,pack[destination][1])
        elif kind=="copied_notification":
            pack[destination]=pack[destination]+pack[destination]
        prod=review(inv,pin,configs,pack,review_id="review-1",now=50)
        assert not prod.release_approved
        answers={"http_green":"READY_FOR_REVIEW",
                 "signed_ci_exact_scope":hand_config(inv,pin,configs,plans,pack),
                 "impactmap":prod.verdict}
        for m, got in answers.items():
            metrics[m]["cases"]+=1
            metrics[m]["correct"]+=got==expected
            metrics[m]["false_ready"]+=got=="READY_FOR_REVIEW" and expected=="HOLD"
            metrics[m]["false_hold"]+=got=="HOLD" and expected=="READY_FOR_REVIEW"
        per_kind.setdefault(kind,Counter())[prod.verdict]+=1
    assert metrics["impactmap"]["correct"]==metrics["signed_ci_exact_scope"]["correct"]==384
    assert metrics["http_green"]["false_ready"]==240
    return {"cases":len(scenarios),"seed":12046,"counts":{k:dict(v) for k,v in metrics.items()},
            "per_kind":{k:dict(v) for k,v in per_kind.items()},
            "limits":"Author fixtures; deterministic protocol control, not a company CI installation. No time/ROI, no discovery of unknown owner or real CI infrastructure."}

if __name__=="__main__":
    print(json.dumps(go(),ensure_ascii=False,sort_keys=True,indent=2))
