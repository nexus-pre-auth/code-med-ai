"""
CodeMed Group — Database Builder
Runs on every deploy: python data/build_seed_db.py

Creates anything missing, sets up keys from the environment, then loads official
data through the Nexus Government Data API (see govdata_sync.py). It never deletes
users, API keys or the audit log. Use --reset to start from an empty database.
"""
import os, sys, sqlite3, json, hashlib, secrets
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

DB_PATH = Path(os.environ.get("DB_PATH") or Path(__file__).parent / "nexusauth.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id        TEXT NOT NULL,
    source_type      TEXT NOT NULL DEFAULT 'lcd',
    title            TEXT NOT NULL,
    document_type    TEXT NOT NULL DEFAULT 'prior_auth_criteria',
    payer_code       TEXT DEFAULT 'CMS',
    source_url       TEXT,
    content_text     TEXT,
    indication_text  TEXT,
    coding_text      TEXT,
    evidence_text    TEXT,
    cpt_codes        TEXT DEFAULT '[]',
    icd10_codes      TEXT DEFAULT '[]',
    hcpcs_codes      TEXT DEFAULT '[]',
    specialties      TEXT DEFAULT '[]',
    routing_targets  TEXT DEFAULT '["NexusAuth"]',
    confidence_score REAL DEFAULT 0.85,
    effective_date   TEXT,
    status           TEXT DEFAULT 'active',
    content_hash     TEXT UNIQUE,
    created_at       TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS v28_hcc_codes (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    icd10_code         TEXT NOT NULL UNIQUE,
    description        TEXT,
    v28_hcc            TEXT,
    v24_hcc            TEXT,
    v28_pays           INTEGER DEFAULT 0,
    v24_pays           INTEGER DEFAULT 0,
    hcc_label          TEXT,
    payment_tier       TEXT DEFAULT 'standard',
    v28_change_note    TEXT,
    clinical_rationale TEXT
);

CREATE TABLE IF NOT EXISTS api_keys (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    key_hash      TEXT NOT NULL UNIQUE,
    customer_name TEXT NOT NULL,
    tier          TEXT DEFAULT 'demo',
    active        INTEGER DEFAULT 1,
    monthly_usage INTEGER DEFAULT 0,
    last_used     TEXT,
    notes         TEXT,
    created_at    TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS audit_log (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    action           TEXT NOT NULL,
    resource_type    TEXT,
    user_session     TEXT,
    ip_address       TEXT,
    query_text       TEXT,
    response_time_ms INTEGER,
    created_at       TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS hipaa_corpus (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       TEXT NOT NULL UNIQUE,
    title           TEXT NOT NULL,
    section         TEXT,
    category        TEXT,
    content_text    TEXT,
    summary_text    TEXT,
    effective_date  TEXT,
    content_hash    TEXT UNIQUE,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
    source_id UNINDEXED,
    title,
    content_text,
    indication_text,
    coding_text,
    content=documents,
    content_rowid=id,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS hipaa_fts USING fts5(
    source_id UNINDEXED,
    title,
    section,
    content_text,
    summary_text,
    content=hipaa_corpus,
    content_rowid=id,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS documents_ai AFTER INSERT ON documents BEGIN
    INSERT INTO documents_fts(rowid, source_id, title, content_text, indication_text, coding_text)
    VALUES (new.id, new.source_id, new.title, new.content_text, new.indication_text, new.coding_text);
END;

CREATE TRIGGER IF NOT EXISTS documents_ad AFTER DELETE ON documents BEGIN
    INSERT INTO documents_fts(documents_fts, rowid, source_id, title, content_text, indication_text, coding_text)
    VALUES ('delete', old.id, old.source_id, old.title, old.content_text, old.indication_text, old.coding_text);
END;

CREATE TRIGGER IF NOT EXISTS documents_au AFTER UPDATE ON documents BEGIN
    INSERT INTO documents_fts(documents_fts, rowid, source_id, title, content_text, indication_text, coding_text)
    VALUES ('delete', old.id, old.source_id, old.title, old.content_text, old.indication_text, old.coding_text);
    INSERT INTO documents_fts(rowid, source_id, title, content_text, indication_text, coding_text)
    VALUES (new.id, new.source_id, new.title, new.content_text, new.indication_text, new.coding_text);
END;

CREATE TRIGGER IF NOT EXISTS hipaa_ai AFTER INSERT ON hipaa_corpus BEGIN
    INSERT INTO hipaa_fts(rowid, source_id, title, section, content_text, summary_text)
    VALUES (new.id, new.source_id, new.title, new.section, new.content_text, new.summary_text);
END;

-- V28 HCC category reference (115 payment HCCs with metadata)
CREATE TABLE IF NOT EXISTS v28_hcc_categories (
    hcc_number       INTEGER PRIMARY KEY,
    description      TEXT NOT NULL,
    disease_family   TEXT,
    severity         TEXT DEFAULT 'standard',
    raf_weight       REAL DEFAULT 0.0,
    hierarchy_group  TEXT,
    created_at       TEXT DEFAULT (datetime('now'))
);

-- CMS model configuration: normalization factors, MA coding adjustment, PACE blend
CREATE TABLE IF NOT EXISTS cms_model_config (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    config_year      INTEGER NOT NULL,
    config_key       TEXT NOT NULL,
    config_value     TEXT NOT NULL,
    description      TEXT,
    source           TEXT,
    UNIQUE(config_year, config_key)
);

-- Portal user accounts (optional auth — enforced via REQUIRE_AUTH env var)
CREATE TABLE IF NOT EXISTS users (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    email        TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    password     TEXT NOT NULL,
    role         TEXT DEFAULT 'user',
    active       INTEGER DEFAULT 1,
    created_at   TEXT DEFAULT (datetime('now'))
);

-- Encounter-eligible CPT/HCPCS codes for V28 encounter filtering
-- Loaded from CMS ZIP: 2026-medicare-advantage-risk-adjustment-eligible-cpt-hcpcs-codes.zip
CREATE TABLE IF NOT EXISTS v28_eligible_cpt (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    code             TEXT NOT NULL UNIQUE,
    code_type        TEXT DEFAULT 'CPT',
    description      TEXT,
    eligible_year    INTEGER DEFAULT 2026
);
"""

# Connected products that may hold a service key. MedBlueprints is a separate
# business and is deliberately not one of them.
SERVICES = {"rxrcm", "lavidas", "shadowinspector", "elderlyai", "pa-integrity"}


def service_keys(raw: str) -> dict:
    """Parse SERVICE_API_KEYS, e.g. "rxrcm:<key>,lavidas:<key>"."""
    keys = {}
    for part in filter(None, (p.strip() for p in raw.split(","))):
        name, _, key = part.partition(":")
        name, key = name.strip().lower(), key.strip()
        if name not in SERVICES:
            raise SystemExit(f"SERVICE_API_KEYS: '{name}' is not a connected product. "
                             f"Allowed: {', '.join(sorted(SERVICES))}")
        if len(key) < 32:
            raise SystemExit(f"SERVICE_API_KEYS: the {name} key must be at least 32 random characters.")
        if key in keys.values() or name in keys:
            raise SystemExit("SERVICE_API_KEYS: give each product one key of its own.")
        keys[name] = key
    return keys


def build(reset: bool = False):
    if reset and DB_PATH.exists():
        DB_PATH.unlink()
        print(f"Removed existing {DB_PATH}")

    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    # Seed 2026 CMS model configuration (normalization factors, MA coding adjustment)
    CMS_2026_CONFIG = [
        # Normalization factors — applied to RAF before payment calculation
        (2026, "norm_factor_cms_hcc_v28_part_c",    "1.067",  "2024 CMS-HCC V28 Part C normalization factor", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_cms_hcc_v22_part_c",    "1.187",  "2017 CMS-HCC V22 Part C normalization factor (PACE blend)", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_esrd_dialysis_v24",      "1.062",  "2023 ESRD V24 dialysis normalization factor", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_esrd_dialysis_v21",      "1.129",  "2019 ESRD V21 dialysis normalization factor (PACE)", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_esrd_graft_v24",         "1.104",  "2023 ESRD V24 graft normalization factor", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_esrd_graft_v21",         "1.203",  "2019 ESRD V21 graft normalization factor (PACE)", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_rxhcc_ma_pd",            "1.194",  "RxHCC MA-PD 2022/2023 calibration normalization", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_rxhcc_pdp",              "0.887",  "RxHCC PDP 2022/2023 calibration normalization", "2026 CMS Final Rate Announcement"),
        (2026, "norm_factor_rxhcc_pace",             "1.202",  "RxHCC PACE 2018/2019 calibration normalization", "2026 CMS Final Rate Announcement"),
        # MA coding intensity adjustment
        (2026, "ma_coding_intensity_adjustment",     "0.059",  "5.90% statutory minimum coding intensity adjustment applied to all MA plans", "2026 CMS Final Rate Announcement"),
        # PACE blending
        (2026, "pace_v28_blend_pct",                 "0.10",   "PACE plans: 10% V28 (2024 CMS-HCC) weight in 2026", "2026 CMS Final Rate Announcement"),
        (2026, "pace_v22_blend_pct",                 "0.90",   "PACE plans: 90% V22 (2017 CMS-HCC) weight in 2026", "2026 CMS Final Rate Announcement"),
        # Non-PACE MA
        (2026, "non_pace_v28_blend_pct",             "1.00",   "Non-PACE MA: 100% V28 (full phase-in complete)", "2026 CMS Final Rate Announcement"),
        # Revenue impact
        (2026, "avg_risk_score_change_v28_vs_blend", "-0.0301", "-3.01% average risk score change vs 2025 V24/V28 blend", "2026 CMS Final Rate Announcement"),
        (2026, "ma_payment_increase_pct",            "0.0506",  "5.06% average MA payment increase for 2026", "2026 CMS Final Rate Announcement"),
        (2026, "effective_growth_rate",              "0.0904",  "9.04% effective growth rate (includes Q4 2024 FFS data)", "2026 CMS Final Rate Announcement"),
        # Data sources
        (2026, "data_source_non_pace",              "encounter_data_ffs_only", "Non-PACE: encounter data + FFS claims only; RAPS no longer accepted for new data", "2026 Implementation Memo"),
        (2026, "data_source_pace",                  "raps_encounter_ffs_blend", "PACE: RAPS + encounter + FFS blended", "2026 Implementation Memo"),
        # V28 model stats
        (2026, "v28_payment_hccs",                  "115",    "Number of payment HCC categories in V28 (vs 86 in V24)", "CMS V28 Model Documentation"),
        (2026, "v28_icd10_mapped_codes",             "7770",   "Approximate number of ICD-10-CM codes mapping to V28 payment HCCs (vs 9,797 in V24)", "CMS V28 Model Documentation"),
        (2026, "v28_icd10_removed_codes",            "2290",   "ICD-10-CM codes removed from HCC mapping in V28 vs V24 transition", "CMS V28 Model Documentation"),
        # MOR/MMR record types — Non-PACE MA (2026)
        (2026, "mor_record_type_non_pace_part_c",    "2024 CMS-HCC V28 M",  "Non-PACE Part C MOR/MMR record type identifier for 2026 payment year", "CMS MOR/MMR 2026 Spec"),
        (2026, "mor_record_type_non_pace_rxhcc",     "2026 RxHCC V08 6",    "Non-PACE Part D RxHCC MOR/MMR record type for 2026", "CMS MOR/MMR 2026 Spec"),
        (2026, "mor_record_type_non_pace_esrd",      "2023 ESRD V24 L",     "Non-PACE ESRD MOR/MMR record type for 2026", "CMS MOR/MMR 2026 Spec"),
        # MOR/MMR record types — PACE (2026, blended V28+V22)
        (2026, "mor_record_type_pace_part_c",        "2024 CMS-HCC V28 M",  "PACE Part C MOR/MMR record type — V28 portion (10% weight)", "CMS MOR/MMR 2026 Spec / PCUG Nov 2025"),
        (2026, "mor_record_type_pace_rxhcc",         "2026 RxHCC V08 6/7",  "PACE Part D RxHCC MOR/MMR record type — V08 records 6 and 7", "CMS MOR/MMR 2026 Spec / PCUG Nov 2025"),
        (2026, "mor_record_type_pace_v22",           "2017 CMS-HCC V22 K",  "PACE V22 legacy MOR/MMR record type — 90% weight in 2026 blend", "CMS MOR/MMR 2026 Spec / PCUG Nov 2025"),
        (2026, "mor_record_type_pace_esrd_v24",      "2023 ESRD V24 L",     "PACE ESRD V24 MOR/MMR record type", "CMS MOR/MMR 2026 Spec"),
        (2026, "mor_record_type_pace_esrd_v21",      "2019 ESRD V21 B",     "PACE ESRD V21 legacy MOR/MMR record type", "CMS MOR/MMR 2026 Spec"),
        # Frailty supplemental payment — FIDE-SNPs
        (2026, "norm_factor_frailty_fide_snps",      "full_2024_factors",   "Frailty supplemental payment uses full 2024 CMS frailty factors for FIDE-SNPs in 2026 — no phase-in reduction", "2026 CMS Final Rate Announcement"),
        # Encounter data filtering rules — what qualifies for risk adjustment
        (2026, "encounter_filter_face_to_face_required",   "true",  "Diagnoses must come from face-to-face visits with eligible CPT/HCPCS codes to qualify for risk adjustment", "2026 CMS Encounter Data Guidance"),
        (2026, "encounter_excluded_audio_only_telehealth",  "true",  "Audio-only telehealth visits do NOT qualify as face-to-face encounters for risk adjustment (video-enabled telehealth does qualify)", "2026 CMS Encounter Data Guidance"),
        (2026, "encounter_excluded_labs_radiology_alone",   "true",  "Laboratory, radiology, and pathology results alone (without face-to-face CPT/HCPCS) do not qualify diagnoses for risk adjustment", "2026 CMS Encounter Data Guidance"),
        (2026, "encounter_excluded_home_health_snf_no_f2f", "true",  "Home health agency and SNF claims without an accompanying face-to-face CPT/HCPCS encounter code do not qualify for risk adjustment", "2026 CMS Encounter Data Guidance"),
        (2026, "encounter_accepted_sources",         "physician_inpatient_outpatient_facility", "Qualifying face-to-face sources: physician office (E&M), inpatient hospital, outpatient hospital, FQHC/RHC — with eligible CPT/HCPCS", "2026 CMS Encounter Data Guidance"),
        # Medical education cost adjustment
        (2026, "medical_education_cost_adjustment",   "1.00",   "100% technical adjustment applied in 2026 — 3-year phase-in to remove medical education costs from growth rate calculation is complete", "2026 CMS Final Rate Announcement"),
        # CMS scale
        (2026, "cms_beneficiary_count",              "150000000", "CMS covers 150 million Americans across Medicare, Medicaid/CHIP, and Marketplace", "CMS Strategic Plan 2026"),
        # MIPS HIPAA Security attestation
        (2026, "mips_hipaa_security_attestation_required", "true", "CMS-1832-F: MIPS eligible clinicians must attest to HIPAA Security Rule compliance — formal risk analysis + risk management plan required", "CY2026 Physician Fee Schedule CMS-1832-F"),
        (2026, "mips_max_negative_adjustment",       "-0.09",  "Maximum MIPS negative payment adjustment for low performers in CY2026: −9%", "CY2026 PFS CMS-1832-F"),
        # Part D redesign
        (2026, "part_d_oop_cap_dollars",             "2000",   "Medicare Part D annual out-of-pocket cap: $2,000 (IRA; effective 2025, continuing 2026)", "Inflation Reduction Act / 2026 Part D Program Instructions"),
        (2026, "part_d_m3p_available",               "true",   "Medicare Prescription Payment Plan (M3P): beneficiaries can spread Part D OOP costs in monthly installments", "2026 Part D Program Instructions"),
        (2026, "part_d_rxhcc_non_pace_record",       "2026 RxHCC V08 6",  "Non-PACE MA-PD RxHCC MOR/MMR record type for 2026", "2026 Part D Redesign Program Instructions"),
        (2026, "part_d_rxhcc_pace_records",          "2026 RxHCC V08 6/7", "PACE RxHCC MOR/MMR record types (records 6 and 7) for 2026", "2026 Part D Redesign Program Instructions"),
        # CPT surgery coding guidelines
        (2026, "cabg_combined_series_start_cpt",     "33517",  "CABG combined arterial-venous series starts at 33517 — must use this series when both arterial and venous conduits are used", "AMA CPT 2026"),
        (2026, "cabg_radial_artery_harvest_cpt",     "35600",  "Upper extremity artery harvest (e.g., radial) for CABG: separately reportable as CPT 35600", "AMA CPT 2026"),
        (2026, "cabg_saphenous_harvest_bundled",     "true",   "Lower extremity (saphenous) vein harvest for CABG: BUNDLED — do not bill separately", "AMA CPT 2026 / NCCI Edits"),
        (2026, "pacemaker_upgrade_dual_cpt",         "33214",  "Upgrade single-chamber to dual-chamber pacemaker: CPT 33214 — includes removal, lead test, new lead + generator; do not unbundle", "AMA CPT 2026"),
        (2026, "colonoscopy_requires_cecum",         "true",   "Colonoscopy CPT codes (45378+) require documentation that scope reached the cecum; failure = recode as sigmoidoscopy (45330)", "AMA CPT 2026 / CMS Correct Coding"),
        (2026, "small_intestine_addon_cpt",          "44121",  "Multiple small intestine resections: 44120 once + 44121 (add-on) for each additional — never multiple units of 44120", "AMA CPT 2026"),
        (2026, "enterolysis_adhesions_cpt",          "44005",  "Extensive intestinal adhesion lysis: CPT 44005. Add Modifier 22 for unusually time-consuming cases with documented complexity", "AMA CPT 2026"),
        # V28 audit and hierarchy
        (2026, "v28_hierarchy_enforcement",          "automated", "V28 CMS payment engine automatically suppresses child HCCs when parent is present — code stacking is a RADV audit trigger", "CMS V28 Model Documentation"),
        (2026, "meat_evidence_required",             "true",   "Each coded HCC requires MEAT (Monitor/Evaluate/Assess/Treat) evidence in the provider note for the payment year", "CMS RADV Program Guidance PY2020+"),
        (2026, "radv_audit_scope",                   "annual_all_plans", "RADV audits: annual for ALL MA plans starting PY2020; invalid HCC triggers repayment of full HCC payment × enrollment count", "CMS RADV Guidance PY2020+"),
        # 2027
        (2027, "norm_factor_cms_hcc_v28_part_c", "1.079", "2024 CMS-HCC (V28) normalization factor", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_cms_hcc_v22_part_c", "1.202", "2017 CMS-HCC (V22) normalization factor, PACE", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_esrd_dialysis_v24", "1.072", "2023 ESRD dialysis normalization factor", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_esrd_dialysis_v21", "1.145", "2019 ESRD dialysis normalization factor, PACE", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_esrd_graft_v24", "1.119", "2023 ESRD functioning graft normalization factor", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_esrd_graft_v21", "1.209", "2019 ESRD functioning graft normalization factor, PACE", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_rxhcc_ma_pd", "1.109", "2027 RxHCC MA-PD normalization factor", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_rxhcc_pdp", "1.005", "2027 RxHCC PDP normalization factor", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "norm_factor_rxhcc_pace", "1.237", "2027 RxHCC (2018/2019 calibration) normalization factor, PACE", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "pace_v28_blend", "0.50", "PACE: share of the risk score from the V28 model", "CMS CY2027 Risk Adjustment Implementation Information"),
        (2027, "pace_v22_blend", "0.50", "PACE: share of the risk score from the V22 model", "CMS CY2027 Risk Adjustment Implementation Information"),
    ]
    for config_year, config_key, config_value, description, source in CMS_2026_CONFIG:
        conn.execute("""
            INSERT OR REPLACE INTO cms_model_config
            (config_year, config_key, config_value, description, source)
            VALUES (?,?,?,?,?)
        """, (config_year, config_key, config_value, description, source))

    # Revoke the demo key that used to be written in this file. It was public,
    # so it must never work again, including on databases built before this change.
    revoked_hash = "8d5ac26ef32f60b78abb1278abd2ed6652a57fe0f9e005d83ec93b39d075c51c"
    conn.execute("UPDATE api_keys SET active=0, notes='Revoked: key was public' WHERE key_hash=?",
                 (revoked_hash,))

    # Optional demo key. Set DEMO_API_KEY to a long random value, never commit it.
    demo_key = os.environ.get("DEMO_API_KEY", "").strip()
    demo_hash = hashlib.sha256(demo_key.encode()).hexdigest() if demo_key else ""
    # Changing or removing DEMO_API_KEY switches the previous demo key off.
    conn.execute("UPDATE api_keys SET active=0 WHERE notes='Demo key from DEMO_API_KEY' AND key_hash<>?",
                 (demo_hash,))
    if demo_key:
        if len(demo_key) < 32 or demo_hash == revoked_hash:
            raise SystemExit("DEMO_API_KEY must be a new random value of at least 32 characters.")
        conn.execute("""
            INSERT INTO api_keys (key_hash, customer_name, tier, notes)
            VALUES (?, 'CodeMed Demo', 'demo', 'Demo key from DEMO_API_KEY')
            ON CONFLICT(key_hash) DO UPDATE SET active=1
        """, (demo_hash,))

    # One key per connected product. Removing a product from the setting revokes it.
    wanted = service_keys(os.environ.get("SERVICE_API_KEYS", ""))
    conn.execute("UPDATE api_keys SET active=0 WHERE notes LIKE 'service:%'")
    for name, key in wanted.items():
        conn.execute("""
            INSERT INTO api_keys (key_hash, customer_name, tier, notes) VALUES (?,?,'enterprise',?)
            ON CONFLICT(key_hash) DO UPDATE SET active=1, tier='enterprise'
        """, (hashlib.sha256(key.encode()).hexdigest(), name, f"service:{name}"))

    conn.commit()

    from govdata_sync import sync
    outcome = sync(conn, os.environ.get("GOVDATA_API_URL", ""), os.environ.get("GOVDATA_API_KEY", ""))
    conn.close()

    conn2 = sqlite3.connect(DB_PATH)
    v28_total   = conn2.execute("SELECT COUNT(*) FROM v28_hcc_codes").fetchone()[0]
    documents   = conn2.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    v28_rejected = conn2.execute("SELECT COUNT(*) FROM v28_hcc_codes WHERE v28_pays=0 AND v24_pays=1").fetchone()[0]
    conn2.close()
    print(f"✅ nexusauth.db built at {DB_PATH}")
    print(f"   {documents} coverage policies and articles")
    print(f"   {v28_total} V28 HCC codes ({v28_rejected} rejected in V28)")
    for dataset, problem in outcome.items():
        print(f"   {dataset}: {'ok' if not problem else 'NOT LOADED: ' + problem}")
    print(f"   Connected products: {', '.join(sorted(wanted)) or 'none'}")
    print(f"   Demo API key: {'enabled from DEMO_API_KEY' if demo_key else 'none'}")

if __name__ == "__main__":
    build(reset="--reset" in sys.argv)
