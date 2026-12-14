"""Contract + scenario tests. Run: pytest -q  (no LLM key needed — template path)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["LLM_PROVIDER"] = ""        # force deterministic template path in tests
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest                                     # noqa: E402
from fastapi.testclient import TestClient         # noqa: E402

from app.main import app                          # noqa: E402

DATA = ROOT / "data" / "expanded"
QUALIFYING = ["would you", "do you", "can you tell", "what if", "how about"]
ACTIONING = ["done", "sending", "draft", "here", "confirm", "proceed", "next"]


def _load(sub, key):
    return {json.loads(f.read_text(encoding="utf-8"))[key]: json.loads(f.read_text(encoding="utf-8"))
            for f in sorted((DATA / sub).glob("*.json"))}


@pytest.fixture()
def client():
    c = TestClient(app)
    c.post("/v1/teardown")
    return c


@pytest.fixture()
def loaded(client):
    for scope, sub, key in [("category", "categories", "slug"), ("merchant", "merchants", "merchant_id"),
                            ("customer", "customers", "customer_id")]:
        for cid, payload in _load(sub, key).items():
            r = client.post("/v1/context", json={"scope": scope, "context_id": cid, "version": 1,
                                                 "payload": payload, "delivered_at": "2026-04-26T09:00:00Z"})
            assert r.status_code == 200, r.text
    return client


def push_trigger(client, tid, payload, version=1):
    return client.post("/v1/context", json={"scope": "trigger", "context_id": tid, "version": version,
                                            "payload": payload, "delivered_at": "2026-04-26T10:00:00Z"})


# ---------------------------------------------------------------- contract
def test_healthz_and_metadata(client):
    h = client.get("/v1/healthz").json()
    assert h["status"] == "ok" and set(h["contexts_loaded"]) == {"category", "merchant", "customer", "trigger"}
    m = client.get("/v1/metadata").json()
    for k in ("team_name", "team_members", "model", "approach", "contact_email", "version", "submitted_at"):
        assert k in m


def test_context_versioning(client):
    body = {"scope": "category", "context_id": "x", "version": 2, "payload": {"slug": "x"}, "delivered_at": "t"}
    r1 = client.post("/v1/context", json=body)
    assert r1.status_code == 200 and r1.json()["accepted"]
    r2 = client.post("/v1/context", json=body)                       # same version: no-op
    assert r2.status_code == 200 and r2.json()["stored_at"] == r1.json()["stored_at"]
    r3 = client.post("/v1/context", json={**body, "version": 1})      # stale
    assert r3.status_code == 409 and r3.json() == {"accepted": False, "reason": "stale_version", "current_version": 2}
    r4 = client.post("/v1/context", json={**body, "version": 3, "payload": {"slug": "x", "new": True}})
    assert r4.status_code == 200
    r5 = client.post("/v1/context", json={**body, "scope": "nope"})
    assert r5.status_code == 400 and r5.json()["reason"] == "invalid_scope"


def test_warmup_counts(loaded):
    c = loaded.get("/v1/healthz").json()["contexts_loaded"]
    assert c == {"category": 5, "merchant": 50, "customer": 200, "trigger": 0}


# ---------------------------------------------------------------- tick
REQUIRED = {"conversation_id", "merchant_id", "customer_id", "send_as", "trigger_id", "template_name",
            "template_params", "body", "cta", "suppression_key", "rationale"}


def test_tick_all_test_pairs(loaded):
    trig = _load("triggers", "id")
    pairs = json.loads((DATA / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]
    ids = [p["trigger_id"] for p in pairs]
    for tid in ids:
        assert push_trigger(loaded, tid, trig[tid]).status_code == 200
    r = loaded.post("/v1/tick", json={"now": "2026-04-26T10:30:00Z", "available_triggers": ids})
    acts = r.json()["actions"]
    assert 0 < len(acts) <= 20
    seen = set()
    for a in acts:
        assert REQUIRED <= set(a), a
        assert a["body"].strip() and "http" not in a["body"]
        assert a["send_as"] == ("merchant_on_behalf" if a["customer_id"] else "vera")
        rid = a["customer_id"] or a["merchant_id"]
        assert rid not in seen
        seen.add(rid)
    # suppression: same triggers again -> nothing new for already-sent keys
    r2 = loaded.post("/v1/tick", json={"now": "2026-04-26T10:35:00Z", "available_triggers": ids})
    sent_keys = {a["suppression_key"] for a in acts}
    assert not ({a["suppression_key"] for a in r2.json()["actions"]} & sent_keys)


def test_tick_expired_still_served_and_unknown_ignored(loaded):
    # the official simulator sends wall-clock `now`, later than the dataset's expiry dates
    trig = _load("triggers", "id")
    tid = "trg_001_research_digest_dentists"
    push_trigger(loaded, tid, trig[tid])
    r = loaded.post("/v1/tick", json={"now": "2026-12-14T15:00:00Z", "available_triggers": [tid, "nope"]})
    acts = r.json()["actions"]
    assert len(acts) == 1 and acts[0]["trigger_id"] == tid


def test_adaptive_digest_update(loaded):
    cat = _load("categories", "slug")["dentists"]
    new = json.loads(json.dumps(cat))
    new["digest"].append({"id": "d_new_item", "kind": "research", "title": "Silver diamine fluoride halts 81% of early lesions",
                          "source": "IJDR Nov 2026", "trial_n": 640, "patient_segment": "pediatric", "summary": "Pediatric trial."})
    r = loaded.post("/v1/context", json={"scope": "category", "context_id": "dentists", "version": 2, "payload": new,
                                         "delivered_at": "2026-04-26T10:10:00Z"})
    assert r.status_code == 200
    trg = {"id": "trg_new", "scope": "merchant", "kind": "research_digest", "source": "external",
           "merchant_id": "m_001_drmeera_dentist_delhi", "customer_id": None,
           "payload": {"category": "dentists", "top_item_id": "d_new_item"}, "urgency": 3,
           "suppression_key": "research:dentists:new", "expires_at": "2026-05-03T00:00:00Z"}
    push_trigger(loaded, "trg_new", trg)
    a = loaded.post("/v1/tick", json={"now": "2026-04-26T10:30:00Z", "available_triggers": ["trg_new"]}).json()["actions"][0]
    assert "IJDR Nov 2026" in a["body"] and "81%" in a["body"]


# ---------------------------------------------------------------- replay scenarios
def test_auto_reply_hell(loaded):
    mid = "m_001_drmeera_dentist_delhi"
    msg = "Thank you for contacting us! Our team will respond shortly."
    actions = []
    for i in range(1, 5):   # same text, different conversation ids (as judge_simulator does)
        r = loaded.post("/v1/reply", json={"conversation_id": f"conv_auto_{i}", "merchant_id": mid, "customer_id": None,
                                           "from_role": "merchant", "message": msg, "received_at": "t", "turn_number": i + 1})
        actions.append(r.json()["action"])
        if actions[-1] == "end":
            break
    assert actions[0] == "send" and actions[-1] == "end" and len(actions) <= 3


def test_intent_transition(loaded):
    r = loaded.post("/v1/reply", json={"conversation_id": "conv_intent_1", "merchant_id": "m_001_drmeera_dentist_delhi",
                                       "customer_id": None, "from_role": "merchant", "message": "Ok lets do it. Whats next?",
                                       "received_at": "t", "turn_number": 2}).json()
    body = r["body"].lower()
    assert r["action"] == "send"
    assert any(w in body for w in ACTIONING) and not any(q in body for q in QUALIFYING)


def test_hostile_stop(loaded):
    r = loaded.post("/v1/reply", json={"conversation_id": "conv_hostile", "merchant_id": "m_001_drmeera_dentist_delhi",
                                       "customer_id": None, "from_role": "merchant",
                                       "message": "Stop messaging me. This is useless spam.", "received_at": "t", "turn_number": 2}).json()
    assert r["action"] == "end"


def test_abuse_then_gst(loaded):
    base = {"conversation_id": "conv_h2", "merchant_id": "m_005_pizzajunction_restaurant_delhi", "customer_id": None,
            "from_role": "merchant", "received_at": "t"}
    r1 = loaded.post("/v1/reply", json={**base, "message": "You people are useless", "turn_number": 2}).json()
    assert r1["action"] == "send" and "sorry" in r1["body"].lower()
    r2 = loaded.post("/v1/reply", json={**base, "message": "can you also help me file my GST?", "turn_number": 3}).json()
    assert r2["action"] == "send" and "ca" in r2["body"].lower()


def test_customer_booking(loaded):
    trig = _load("triggers", "id")
    tid = [t for t, v in trig.items() if v["kind"] == "recall_due" and v["customer_id"] == "c_001_priya_for_m001"][0]
    push_trigger(loaded, tid, trig[tid])
    a = loaded.post("/v1/tick", json={"now": "2026-04-26T10:30:00Z", "available_triggers": [tid]}).json()["actions"][0]
    assert a["send_as"] == "merchant_on_behalf"
    r = loaded.post("/v1/reply", json={"conversation_id": a["conversation_id"], "merchant_id": a["merchant_id"],
                                       "customer_id": a["customer_id"], "from_role": "customer", "message": "2",
                                       "received_at": "t", "turn_number": 2}).json()
    assert r["action"] == "send" and "Thu 6 Nov" in r["body"]


def test_defer_and_not_interested(loaded):
    base = {"merchant_id": "m_002_bharat_dentist_mumbai", "customer_id": None, "from_role": "merchant", "received_at": "t", "turn_number": 2}
    assert loaded.post("/v1/reply", json={**base, "conversation_id": "c_d", "message": "busy right now, later"}).json()["action"] == "wait"
    assert loaded.post("/v1/reply", json={**base, "conversation_id": "c_n", "message": "Not interested"}).json()["action"] == "end"


def test_no_repeat_in_conversation(loaded):
    base = {"conversation_id": "conv_rep", "merchant_id": "m_002_bharat_dentist_mumbai", "customer_id": None,
            "from_role": "merchant", "received_at": "t"}
    bodies = []
    for i in range(2, 7):
        r = loaded.post("/v1/reply", json={**base, "message": "hmm ok", "turn_number": i}).json()
        if r["action"] != "send":
            break
        assert r["body"] not in bodies
        bodies.append(r["body"])
