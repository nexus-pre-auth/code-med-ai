import random
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "data")]

import build_seed_db  # noqa: E402
import v28_hcc_categories as v28  # noqa: E402

DEMO_KEY = "cmg_demo_key_replace_in_production"


@pytest.fixture(scope="session")
def db(tmp_path_factory):
    build_seed_db.DB_PATH = tmp_path_factory.mktemp("db") / "test.db"
    build_seed_db.build()
    return build_seed_db.DB_PATH


@pytest.fixture()
def app(db, monkeypatch):
    import app as module
    monkeypatch.setattr(module, "DB_PATH", str(db))
    module.app.config["TESTING"] = True
    return module


@pytest.fixture()
def client(app):
    c = app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    return c


@pytest.mark.parametrize("code,status,hccs", [
    ("E11.9", "VALID", [38]), ("E11.22", "VALID", [37]), ("E11.311", "VALID", [37, 298]),
    ("I50.9", "VALID", [226]), ("N18.4", "VALID", [327]), ("C50.911", "VALID", [23]),
    ("I10", "NOT_MAPPED", []), ("ZZZ", "NOT_FOUND", None),
])
def test_lookup(client, code, status, hccs):
    r = client.post("/portal/v28/lookup", json={"code": code}).get_json()
    assert r["status"] == status
    assert r.get("v28_hccs") == hccs


def test_totals(db):
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM v28_hcc_codes WHERE v28_pays=1").fetchone()[0] == 8019
    assert len(v28.V28_HCC_CATEGORIES) == 115


def test_known_score():
    s = v28.simulate_raf([37, 226, 280, 328], age=72, sex="F")
    assert s["total_raf"] == pytest.approx(0.395 + 0.166 + 0.36 + 0.319 + 0.127 + 0.112 + 0.078 + 0.176)
    assert s["adjusted_raf"] == pytest.approx(s["total_raf"] / 1.079 * 0.941, abs=1e-4)


def test_matches_reference_model(client):
    """Random patients scored here and by hccinfhir must agree."""
    hccinfhir = pytest.importorskip("hccinfhir")
    ref = hccinfhir.HCCInFHIR(model_name="CMS-HCC Model V28")
    con = sqlite3.connect(build_seed_db.DB_PATH)
    codes = [r[0] for r in con.execute("SELECT icd10_code FROM v28_hcc_codes WHERE v28_pays=1")]
    rng = random.Random(7)
    for _ in range(1500):
        dx, age, sex = rng.sample(codes, rng.randint(1, 14)), rng.randint(65, 99), rng.choice("FM")
        ours = client.post("/portal/v28/simulate-raf", json={"icd10_codes": dx, "age": age, "sex": sex}).get_json()
        want = ref.calculate_from_diagnosis(dx, age=age, sex=sex)
        assert ours["total_raf"] == pytest.approx(want.risk_score, abs=2e-3), (dx, age, sex)


@pytest.mark.parametrize("body", [{"age": 50}, {"sex": "X"}, {"age": "old"}, {"hcc_numbers": [9999]}])
def test_bad_input_is_400(client, body):
    assert client.post("/portal/v28/simulate-raf", json={"icd10_codes": ["E11.9"], **body}).status_code == 400


def test_signed_out_is_blocked(app):
    c = app.app.test_client()
    for path in ("/portal/chat", "/portal/key/create", "/portal/appeals/generate", "/portal/v28/lookup"):
        assert c.post(path, json={}).status_code == 401, path
    assert c.get("/chat").status_code == 302


def test_keys(app, client):
    assert client.get("/api/v1/v28/lookup?code=E11.9", headers={"X-API-Key": DEMO_KEY}).status_code in (401, 403)
    made = client.post("/portal/key/create", data={"name": "t", "tier": "enterprise"}).get_json()
    assert made["tier"] == "demo"
    h = {"X-API-Key": made["api_key"]}
    assert client.get("/api/v1/v28/lookup?code=E11.9", headers=h).get_json()["v28_hcc"] == "38"
    for path, body in (("batch", {"codes": ["E11.311", "I50.9", "E11.9"]}), ("simulate", {"icd10_codes": ["E11.311"]}),
                       ("hierarchy", {"hcc_numbers": [37, 38]})):
        assert client.post(f"/api/v1/v28/{path}", json=body, headers=h).status_code == 200, path
    assert client.get("/api/v1/v28/normalization", headers=h).get_json()["config"]["norm_factor_cms_hcc_v28_part_c"] == "1.079"


def test_member_and_radv(client):
    r = client.post("/portal/member/risk-profile", json={"icd10_codes": ["E11.22", "I50.22", "F32.9"], "age": 72, "sex": "F"})
    assert r.status_code == 200 and r.get_json()["raf"]["interactions"]
    assert client.post("/portal/v28/radv-requirements", json={"query": "HCC 37"}).status_code == 200


def test_rebuild_keeps_accounts_and_drops_leaked_key(db):
    con = sqlite3.connect(db)
    con.execute("INSERT INTO users (email,name,password) VALUES ('a@example.com','A','x')")
    con.execute("INSERT INTO api_keys (key_hash,customer_name) VALUES (?, 'leak')", (build_seed_db.LEAKED_KEY_HASH,))
    con.commit(); con.close()
    build_seed_db.build()
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM users WHERE email='a@example.com'").fetchone()[0] == 1
    assert con.execute("SELECT count(*) FROM api_keys WHERE customer_name='leak'").fetchone()[0] == 0


def test_answers_skip_thinking_blocks(app, monkeypatch):
    class Block:
        def __init__(self, **k): self.__dict__.update(k)
    sent = {}
    class Client:
        class messages:
            @staticmethod
            def create(**k):
                sent.update(k)
                return Block(content=[Block(type="thinking", thinking="hmm"), Block(type="text", text="Answer")])
    monkeypatch.setattr(app, "get_claude_client", lambda: Client)
    assert app.call_claude("q") == "Answer"
    assert sent["model"] == "claude-sonnet-5-6" and "temperature" not in sent


def test_pages_render(client):
    for path in ("/", "/dashboard", "/chat", "/v28", "/raf", "/radv", "/member", "/appeals", "/docs"):
        assert client.get(path).status_code == 200, path


def test_no_hipaa_compliance_claims(client):
    assert "hipaa_compliant" not in client.get("/api/v1/status").get_json()
    for page in (ROOT / "templates").glob("*.html"):
        assert "HIPAA Compliant" not in page.read_text(), page.name


def fake_ai(app, monkeypatch, reply="Answer", sent=None):
    class Messages:
        def create(self, **k):
            if sent is not None:
                sent.update(k)
            return type("R", (), {"content": [{"type": "text", "text": reply}]})
    monkeypatch.setattr(app, "get_claude_client", lambda: type("C", (), {"messages": Messages()}))


def test_ai_daily_limits(app, client, monkeypatch):
    fake_ai(app, monkeypatch)
    with client.session_transaction() as s:
        s["user_id"] = 901
    monkeypatch.setattr(app, "AI_DAILY_LIMIT_PER_USER", 2)
    codes = [client.post("/portal/chat", json={"query": "What is HCC 37?"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    monkeypatch.setattr(app, "AI_DAILY_LIMIT_PER_USER", 99)
    monkeypatch.setattr(app, "AI_DAILY_LIMIT_TOTAL", 1)
    assert client.post("/portal/chat", json={"query": "q"}).status_code == 429


@pytest.mark.parametrize("text,blocked", [
    ("SSN 123-45-6789", True), ("member 1EG4-TE5-MK73", True), ("member 1eg4te5mk73", True),
    ("Does E11.311 map to HCC 37 with CPT 99214?", False), ("LCD L38226, call 310-555-0199", False),
])
def test_patient_identifiers_never_reach_ai(app, client, monkeypatch, text, blocked):
    sent = {}
    fake_ai(app, monkeypatch, sent=sent)
    with client.session_transaction() as s:
        s["user_id"] = 902
    r = client.post("/portal/chat", json={"query": text})
    assert (r.status_code == 400) is blocked and bool(sent) is not blocked


def test_history_is_valid_for_the_api(app, monkeypatch):
    sent = {}
    fake_ai(app, monkeypatch, sent=sent)
    turns = [{"role": r, "content": str(i)} for i, r in enumerate(["assistant", "user", "assistant", "user"])]
    app.call_claude("now", turns)
    assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user"]


def test_ai_failure_is_an_error_not_an_answer(app, client, monkeypatch):
    fake_ai(app, monkeypatch, reply="")
    with client.session_transaction() as s:
        s["user_id"] = 903
    r = client.post("/portal/chat", json={"query": "q"})
    assert r.status_code == 503 and "answer" not in r.get_json()


def test_leads(app, client, monkeypatch):
    assert client.get("/admin/leads").status_code == 404
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    form = {"name": "<b>Jo</b>", "email": "jo@example.com", "message": "Demo please"}
    assert client.post("/contact", data=form).status_code == 200
    assert client.post("/contact", data={"name": "x"}).status_code == 400
    assert client.get("/admin/leads").status_code == 401
    assert client.get("/admin/leads", auth=("a", "wrong")).status_code == 401
    page = client.get("/admin/leads", auth=("a", "pw"))
    assert b"jo@example.com" in page.data and b"<b>Jo" not in page.data


def test_login_throttle(app):
    c = app.app.test_client()
    form = {"email": "victim@example.com", "password": "wrong"}
    assert [c.post("/login", data=form).status_code for _ in range(11)] == [200] * 10 + [429]


def test_key_limits(app, client, monkeypatch):
    with client.session_transaction() as s:
        s["user_id"] = 904
    made = [client.post("/portal/key/create", data={"name": "k"}) for _ in range(4)]
    assert [r.status_code for r in made] == [200, 200, 200, 400]
    monkeypatch.setitem(app.TIERS, "demo", {"rpm": 99, "monthly": 1, "price": 0})
    h = {"X-API-Key": made[0].get_json()["api_key"]}
    assert [client.get("/api/v1/v28/lookup?code=I10", headers=h).status_code for _ in range(2)] == [200, 429]
