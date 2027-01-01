"""CodeMed's answers must match CMS, and nothing unverified may get in."""
import gzip
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "data")]
KEY = "k" * 40
CITE = {"source_name": "CMS", "source_fetched_at": "2027-01-01T00:00:00Z"}


def policy(pid, effective="2020-01-01", retired=None, status="A"):
    return {"policy_id": pid, "doc_type": "LCD", "title": f"Walkers {pid}", "status": status,
            "contractor": "MAC", "effective_date": effective, "retirement_date": retired,
            "text": f"Covers procedure 99998 under {pid}.", "url": "https://cms.gov/x",
            "citation": {**CITE, "record_hash": pid}}


ARTICLE = {"policy_id": "A10001", "doc_type": "ARTICLE", "title": "Walker billing", "status": "A",
           "contractor": "MAC", "effective_date": "2020-01-01", "lcd_ids": ["L10001"],
           "hcpcs_codes": ["E0143"], "text": "Billing for walkers.", "url": "https://cms.gov/a",
           "covered_groups": [{"group": 1, "instructions": "For E0143 only.", "codes": ["E11.22"]}],
           "noncovered_groups": [{"group": 1, "instructions": "Never covered.", "codes": ["Z00.00"]}],
           "citation": {**CITE, "record_hash": "A10001"}}


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    folder = tmp_path_factory.mktemp("data")
    for name in ("hcc-model", "hcc-mappings"):
        (folder / f"{name}.jsonl.gz").write_bytes((ROOT / "data/official" / f"{name}.jsonl.gz").read_bytes())
    feeds = {
        "coverage-policies": [policy("L10001"), policy("L10002", effective=None, status="P"),
                              policy("L10003", retired="2021-01-01"), policy("L10004", effective="2999-01-01")],
        "coverage-articles": [ARTICLE],
    }
    for name, records in feeds.items():
        with gzip.open(folder / f"{name}.jsonl.gz", "wt") as out:
            out.writelines(json.dumps({"dataset": name, "record": r}) + "\n" for r in records)
    os.environ.update(DB_PATH=str(folder / "t.db"), GOVDATA_SNAPSHOT_DIR=str(folder),
                      SERVICE_API_KEYS=f"rxrcm:{KEY}")
    import build_seed_db
    import govdata_sync
    govdata_sync.MINIMUM.update({"coverage-policies": 1, "coverage-articles": 1})
    build_seed_db.build()
    return folder


@pytest.fixture()
def client(built):
    import app
    app._rate_store.clear()
    c = app.app.test_client()
    c.environ_base["HTTP_X_API_KEY"] = KEY
    return c


@pytest.mark.parametrize("code,hccs", [
    ("E11.22", [37]), ("e1122", [37]), ("E10.10", [36]), ("N18.31", [329]), ("N18.32", [328]),
    ("I50.9", [226]), ("E08.311", [37, 298]), ("I13.2", [226, 326]), ("F32.9", []), ("I12.9", [])])
def test_lookup_matches_cms(client, code, hccs):
    assert client.get(f"/api/v1/v28/lookup?code={code}").json["v28_hccs"] == hccs


def test_score_matches_cms_factors(client):
    r = client.post("/api/v1/v28/simulate", json={"icd10_codes": ["I13.2", "E11.22"], "age": 72, "sex": "F"}).json
    # 0.395 age/sex + 0.166 + 0.360 + 0.815 + diabetes*HF 0.112 + HF*kidney 0.176, no count bonus at 3
    assert r["total_raf"] == pytest.approx(2.024)
    assert r["adjusted_raf"] == pytest.approx(2.024 / 1.079 * 0.941, abs=1e-4)


def test_hierarchy_drops_the_milder_category(client):
    r = client.post("/api/v1/v28/simulate", json={"icd10_codes": ["E10.10", "E11.9"]}).json
    assert [h["hcc"] for h in r["active_hccs"]] == [36] and r["suppressed_hccs"] == [38]


def test_categories_outside_v28_are_refused(client):
    assert client.post("/api/v1/v28/simulate", json={"hcc_numbers": [85]}).status_code == 400
    assert client.post("/api/v1/v28/simulate", json={"hcc_numbers": ["x"]}).status_code == 400


def test_only_policies_in_force_are_loaded(client):
    assert client.get("/api/v1/policies/L10001").status_code == 200
    for pid in ("L10002", "L10003", "L10004", "L38226"):
        assert client.get(f"/api/v1/policies/{pid}").status_code == 404


def test_evidence_keeps_instructions_and_citation(client):
    r = client.get("/api/v1/evidence?icd10=E11.22&icd10=Z00.00&hcpcs=E0143").json
    found = r["policies"][0]
    assert found["policy_id"] == "A10001" and found["citation"]["record_hash"] == "A10001"
    assert {(d["icd10"], d["covered"], d["instructions"]) for d in found["diagnosis_rules"]} == {
        ("E11.22", True, "For E0143 only."), ("Z00.00", False, "Never covered.")}


def test_evidence_follows_the_policy_to_its_article(client):
    r = client.get("/api/v1/evidence?icd10=E11.22&hcpcs=99998").json
    assert {p["policy_id"] for p in r["policies"]} == {"L10001", "A10001"}


def test_evidence_says_when_nothing_was_found(client):
    r = client.get("/api/v1/evidence?hcpcs=00000").json
    assert r["policies"] == [] and "doesn't mean" in r["note"]
    assert client.get("/api/v1/evidence?icd10=John%20Smith").status_code == 400


def test_no_policy_means_no_appeal(client, monkeypatch):
    import app
    monkeypatch.setattr(app, "call_claude", lambda *a, **k: pytest.fail("must not write a letter"))
    body = {"cpt_code": "00000", "icd10_codes": ["Q99.9"], "denial_reason": "x", "payer": "x", "provider_name": "x"}
    assert client.post("/api/v1/appeals/generate", json=body).status_code == 422
    assert client.post("/portal/appeals/generate", json=body).status_code == 422


def test_appeal_cites_the_real_policy(client, monkeypatch):
    import app
    seen = []
    monkeypatch.setattr(app, "call_claude", lambda prompt, *a: seen.append(prompt) or "letter")
    body = {"cpt_code": "E0143", "icd10_codes": ["E11.22"], "denial_reason": "x", "payer": "x", "provider_name": "x"}
    assert client.post("/api/v1/appeals/generate", json=body).json["sources"][0]["id"] == "A10001"
    assert "A10001 supports E11.22. For E0143 only." in seen[0]


@pytest.mark.parametrize("codes,expected", [
    (["I10", "N18.4"], ["I12.9"]), (["I10", "N18.6"], ["I12.0"]), (["I10", "I50.9"], ["I11.0"]),
    (["I10", "N18.4", "I50.9"], ["I13.0"]), (["I10", "N18.5", "I50.9"], ["I13.2"]),
    (["E11.9", "N18.4"], ["E11.22"]), (["I10", "E11.9"], [])])
def test_combination_codes(codes, expected):
    from hcc_mapper import check_combinations
    assert [f["recommended_code"] for f in check_combinations(codes)] == expected


@pytest.mark.parametrize("path", ["/", "/v28", "/raf", "/radv", "/member", "/docs", "/dashboard", "/appeals", "/hipaa"])
def test_pages_open(client, path):
    assert client.get(path).status_code == 200


def test_portal_tools(client):
    raf = client.post("/portal/v28/simulate-raf", json={"icd10_codes": ["I13.2", "J44.9", "E08.311"]}).json
    assert raf["interactions"][-1]["hcc1"] is None  # the payment-HCC count term has no pair
    assert client.post("/portal/v28/radv-requirements", json={"query": "HCC 37"}).json["hcc"] == 37
    member = client.post("/portal/member/risk-profile", json={"icd10_codes": ["I13.2", "J44.9", "E08.311"]})
    assert member.json["raf"]["adjusted_raf"] == raf["adjusted_raf"]


def test_status_makes_no_compliance_claim(client):
    r = client.get("/api/v1/status").json
    assert "hipaa_compliant" not in r and r["data"]["hcc-model"]["records"] == 1352


def test_redeploy_keeps_users_and_keys(built):
    import build_seed_db
    conn = sqlite3.connect(built / "t.db")
    with conn:
        conn.execute("INSERT INTO users (email, name, password) VALUES ('a@b.c','A','x')")
        conn.execute("INSERT INTO api_keys (key_hash, customer_name) VALUES ('h','Customer')")
    build_seed_db.build()
    assert conn.execute("SELECT COUNT(*) FROM users WHERE email='a@b.c'").fetchone()[0] == 1
    assert conn.execute("SELECT active FROM api_keys WHERE key_hash='h'").fetchone()[0] == 1


def test_bad_feed_keeps_the_old_data(built):
    import govdata_sync as g
    conn = sqlite3.connect(built / "t.db")
    before = conn.execute("SELECT COUNT(*) FROM v28_hcc_codes").fetchone()
    with pytest.raises(g.SyncError), conn:
        g.load_mappings(conn, [{"icd10_code": "A00", "description": "x", "payment_year": 2026, "citation": {},
                                "models": {m: {"categories": ["1"], "payment": True}
                                           for m in ("CMS-HCC V28", "CMS-HCC V24")}}])
    outcome = g.sync(conn, "http://127.0.0.1:9", "key", built / "nowhere")
    assert all(outcome.values())
    assert conn.execute("SELECT COUNT(*) FROM v28_hcc_codes").fetchone() == before


def test_service_keys_are_limited_to_connected_products():
    from build_seed_db import service_keys
    assert service_keys(f"rxrcm:{'a' * 32}, lavidas:{'b' * 32}").keys() == {"rxrcm", "lavidas"}
    for bad in (f"medblueprints:{'a' * 32}", "rxrcm:short", f"rxrcm:{'a' * 32},lavidas:{'a' * 32}"):
        with pytest.raises(SystemExit):
            service_keys(bad)
