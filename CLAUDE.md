# CodeMed AI — Project Context for Claude Code

## Project Overview
CodeMed AI is a **HIPAA-aware V28 HCC risk adjustment and medical billing intelligence platform**.
It is NOT a general-purpose chatbot. Every response must be grounded in CMS policy and clinical coding rules.

## Stack
- **Backend**: Flask 3.0+ (app.py — 1,600+ lines), Python 3.11+
- **Database**: SQLite with FTS5 full-text search (WAL mode), nexusauth.db
- **AI**: Anthropic Claude (claude-sonnet-4-20250514) via SDK + urllib fallback
- **Frontend**: Jinja2 templates + vanilla JS (portal.js) + portal.css
- **Deployment**: Railway via Nixpacks builder

## Key Files
```
app.py                        # Flask entry point — ALL routes, RAG engine, V28 lookup
data/build_seed_db.py         # Runs on every deploy: schema, keys from env, then the data sync. Never wipes data
data/govdata_sync.py          # THE ONLY way government data gets in: Nexus Government Data API bulk feeds
data/official/                # Snapshot of those feeds (V28 model + mapping) for when the API isn't set up
data/v28_hcc_categories.py    # Hierarchy, interactions, RAF score. Every number is read from data/official/
data/ingest.py                # Payer policies and HIPAA files you supply (not CMS data)
data/hcc_mapper.py            # ComboCodeEnforcer — fragmented coding detection
data/clinical_scenarios.jsonl # 8-module clinical intelligence for RAG enrichment
templates/                    # 18 Jinja2 templates (landing, dashboard, chat, v28, etc.)
static/css/portal.css         # All portal styling
static/js/portal.js           # Frontend for all portal tools
```

## Critical Constraints — NEVER VIOLATE
1. **No PHI in plaintext** — Never log patient names, MBIs, SSNs, or DOBs. Audit logs store query text only (anonymized). PHI requires signed BAA (Growth/Enterprise tiers only).
2. **HCC hierarchy must be enforced** — If a parent HCC is present, child HCCs must be suppressed. Use `enforce_hierarchy()` from `v28_hcc_categories.py` for every batch/simulate operation.
3. **Every LCD/NCD citation must carry a valid policy_id** — Format: `LCD L#####` or `NCD ###.##`. Never fabricate a policy ID.
4. **Audio-only telehealth is excluded from V28 qualifying encounters** — CPT 99441/99442/99443 do not count. This is CMS rule, not an opinion.
5. **RAPS is deprecated for non-PACE plans** — Non-PACE MA plans must use EDR only since 1/1/2024. PACE still accepts RAPS for V22 (90%) portion.
6. **Upgrade suggestions for REJECTED codes must sort by payment_tier** — Order: critical > high > medium > standard.

## Official data
- Flow: CMS -> nexus-gov-data-api -> `data/govdata_sync.py` -> CodeMed -> connected products
- Never type a policy, mapping, weight or rule into this repo. If a number is wrong, fix it in the gov API
- CodeMed serves RxRCM, Lavidas, ShadowInspector, ElderlyAI and PA Submission Integrity.
  MedBlueprints is a separate business and must never be connected
- A diagnosis can count toward two HCCs: score with `v28_hccs`, never `v28_hcc`
- No policy found means say so. Never fall back to "general guidelines"

## CMS V28 Model — 2027
- Non-PACE MA: 100% V28, EDR+FFS only. PACE: 50% V28 + 50% V22
- 115 payment HCCs
- Payment score = raw / 1.079 x (1 - 0.059). The normalization factor DIVIDES
- Source: CMS "Calendar Year 2027 Risk Adjustment Implementation Information"

## V28 Lookup — Statuses
- `VALID`: v28_pays == 1 — maps to a paying HCC in V28
- `REJECTED`: v24_pays == 1 AND v28_pays == 0 — **REVENUE RISK** — was valid in V24, not V28
- `NOT_MAPPED`: v28_pays == 0 AND v24_pays == 0 — never mapped to a paying HCC
- `NOT_FOUND`: code not in corpus at all

## Database Tables (nexusauth.db)
```
documents           — CMS LCDs, NCDs and billing articles in force
documents_fts       — FTS5 virtual table for corpus search
hipaa_corpus        — HIPAA reference documents
hipaa_fts           — FTS5 for HIPAA docs
v28_hcc_codes       — CMS's ICD-10 → V28/V24 mapping
v28_hcc_categories  — 115 HCCs with RAF weights, hierarchy metadata
policy_codes        — Which diagnoses each article lists as supporting or not supporting coverage
policy_groups       — CMS instructions for each of those lists
data_sources        — When each official dataset was fetched and loaded
v28_eligible_cpt    — Encounter-eligible CPT/HCPCS codes
cms_model_config    — 2026 normalization factors & MA coding adjustment (53 keys)
api_keys            — API customers (hashed keys, tier, usage)
audit_log           — API calls, contact forms, user sessions
users               — Portal user accounts (email, name, bcrypt hash)
clinical_scenarios  — 8-module clinical intelligence for RAG (see data/clinical_scenarios.jsonl)
```

## Auth Architecture
- **API**: SHA-256 hashed keys, tiered rate limits (demo: 10rpm/100mo → enterprise: 200rpm/999999mo)
- **Portal**: Session-based login, gated by `REQUIRE_AUTH` env var (default: false)
- **`@require_api_key`** decorator: validates key, checks rate limit, logs to audit_log
- **`@login_required`** decorator: redirects to /login if REQUIRE_AUTH=true and no session

## Combination codes (data/hcc_mapper.py)
`check_combinations()` covers only rules in the ICD-10-CM Official Guidelines: hypertension with
CKD and/or heart failure (I.C.9.a), and diabetes with CKD (I.A.15). Returned as `combination_codes`.

## RADV Risk Flags (on V28 batch results)
- `HIGH`: "History of" prefix without current treatment evidence, acute-only conditions (e.g., pneumonia after discharge), unlinked assessments (listed but not addressed)
- `MEDIUM`: Unspecified codes where specificity upgrade exists, conditions not addressed in past 12 months
- `LOW`: Valid but lower-tier codes, single-source documentation

## Clinical Scenario RAG (data/clinical_scenarios.jsonl)
Schema: `{category, tier, clinical_scenario, provider_text, ai_reasoning, correct_codes, incorrect_codes, combo_requirement, query_suggestion}`
Modules: DM/complications, fragmented coding, specificity, RADV, encounters, interactions, PACE/non-PACE, MEAT documentation

## Environment Variables
```bash
SECRET_KEY          # Flask session secret (auto-generated if missing)
ANTHROPIC_API_KEY   # Required for AI features
DB_PATH             # Default: data/nexusauth.db. On Railway, point it at a volume or accounts are lost on deploy
DEMO_API_KEY        # Optional demo key (32+ random chars); blank = no demo key
ADMIN_TOKEN         # Required to create API keys at /portal/key/create; blank = disabled
GOVDATA_API_URL     # Nexus Government Data API address
GOVDATA_API_KEY     # Its service key (needs the "bulk" scope)
SERVICE_API_KEYS    # Keys for connected products: "rxrcm:<key>,lavidas:<key>"
REQUIRE_AUTH        # "true" to enforce portal login
PORT                # Default: 5000
```

## Common Gotchas
- `get_db()` uses Flask `g` context — never call outside request context; use `connect_db()` in scripts
- FTS5 queries must escape special chars; `build_fts_query()` handles this
- `v28_lookup()` queries DB each call — batch the DB call for 200-code batches
- `enforce_hierarchy()` returns `{kept: [...], suppressed: [...], rules_applied: [...]}` — always display suppressed codes to user so they understand why HCCs disappeared
- Cache key is `MD5(query|tier|doc_type|payer)` — tier matters, same query at different tiers may return different detail
- Railway Nixpacks: `requirements.txt` must list all deps; no Pipfile support
