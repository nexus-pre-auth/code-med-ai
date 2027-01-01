"""
CodeMed Group — V28 HCC reference and RAF estimation

Labels, relative factors and hierarchies are loaded from data/cms/v28_model.json, which
scripts/refresh_cms_data.py generates from CMS-derived files. Do not hand-edit values here.

Scope: community, non-dual, aged (CNA) segment only. Estimates are not a substitute for
the official CMS model software.
"""
import json
from pathlib import Path

_MODEL = json.loads((Path(__file__).parent / "cms" / "v28_model.json").read_text())
_COEF = _MODEL["coefficients"]

# Payment-year constants: CMS CY2027 Rate Announcement (April 6, 2026)
PAYMENT_YEAR = 2027
NORMALIZATION_FACTOR = 1.079
MA_CODING_ADJUSTMENT = 0.059

# (first HCC, last HCC, family) — display grouping only, not a CMS concept
_FAMILIES = [
    (1, 6, "Infectious"), (17, 23, "Cancer"), (35, 38, "Diabetes"), (48, 51, "Metabolic"),
    (62, 68, "Hepatic"), (77, 81, "GI"), (92, 94, "Musculoskeletal"), (107, 115, "Hematologic"),
    (125, 127, "Neurology_Dementia"), (135, 155, "Behavioral_Health"), (180, 202, "Neurology"),
    (211, 213, "Cardiorespiratory_Failure"), (221, 226, "Cardiac_HF"), (227, 238, "Cardiac_Other"),
    (248, 254, "Cerebrovascular"), (263, 267, "Vascular"), (276, 283, "Respiratory"),
    (298, 300, "Eye"), (326, 329, "Renal"), (379, 383, "Wound"), (385, 387, "Skin"),
    (397, 405, "Injury"), (409, 463, "Status"),
]


def _family(hcc: int) -> str:
    return next((f for lo, hi, f in _FAMILIES if lo <= hcc <= hi), "Other")


def _severity(weight: float) -> str:
    """Payment tier, derived from the CNA relative factor."""
    return "critical" if weight >= 1.0 else "high" if weight >= 0.5 else "medium" if weight >= 0.25 else "standard"


V28_HCC_CATEGORIES: dict[int, dict] = {
    int(h): {
        "desc": label,
        "family": _family(int(h)),
        "severity": _severity(_COEF[f"HCC{h}"]),
        "raf_weight": _COEF[f"HCC{h}"],
        "hierarchy_group": None,
    }
    for h, label in sorted(_MODEL["labels"].items(), key=lambda kv: int(kv[0]))
}

V28_HIERARCHIES: list[tuple[int, int, str]] = [
    (p, c, f"HCC {p} ({V28_HCC_CATEGORIES[p]['desc']}) suppresses HCC {c}")
    for p, c in _MODEL["hierarchies"]
]

_DIABETES = {35, 36, 37, 38}
_HF = {221, 222, 223, 224, 225, 226}
_LUNG = {276, 277, 278, 279, 280}
_KIDNEY = {326, 327, 328, 329}
_CARD_RESP_FAIL = {211, 212, 213}

# The five interactions CMS pays in the community aged segment. Each fires once per
# person, however many HCCs match a group.
V28_INTERACTIONS: list[dict] = [
    {"groups": [_DIABETES, _HF], "label": "DIABETES_HF_V28", "desc": "Diabetes + heart failure"},
    {"groups": [_HF, _LUNG], "label": "HF_CHR_LUNG_V28", "desc": "Heart failure + chronic lung disease"},
    {"groups": [_HF, _KIDNEY], "label": "HF_KIDNEY_V28", "desc": "Heart failure + chronic kidney disease"},
    {"groups": [_LUNG, _CARD_RESP_FAIL], "label": "CHR_LUNG_CARD_RESP_FAIL_V28",
     "desc": "Chronic lung disease + cardiorespiratory failure"},
    {"groups": [_HF, {238}], "label": "HF_HCC238_V28", "desc": "Heart failure + specified arrhythmia"},
]
for _i in V28_INTERACTIONS:
    _i["additional_raf"] = _COEF[_i["label"]]


V28_RADV_REQUIREMENTS: dict[str, dict] = {
    "Diabetes": {
        "encounter_requirements": (
            "Face-to-face encounter with eligible CPT/HCPCS code; "
            "physician/NP/PA only — no labs or radiology alone"
        ),
        "documentation": [
            "Progress note dated within payment year with DM type and complication in Assessment/Plan",
            "MEAT: Monitor (HbA1c trending), Evaluate (exam findings), Assess (diagnosis statement), Treat (medications/insulin listed)",
            "For complication codes: objective findings (GFR for nephropathy, monofilament test for neuropathy, fundus exam for retinopathy)",
            "For HCC 36 (severe acute): DKA hospitalization record or ketoacidosis labs with physician interpretation",
            "For HCC 37 (chronic complications): specific complication code must be used, not E11.9",
        ],
        "v28_traps": [
            "E11.9 (unspecified T2DM) — maps to HCC 38 only; a documented complication belongs in HCC 37",
            "F32.9 companion code — no longer maps to paying HCC in V28 (affects DM + depression combos)",
            "Problem list only — code must appear in dated A/P note, not just problem list",
        ],
        "upgrade_path": (
            "Unspecified → Specify complication: "
            "E11.9 → E11.40 (neuropathy), E11.21 (nephropathy), E11.319 (retinopathy) — HCC 37; E11.65 (hyperglycemia) stays in HCC 38"
        ),
    },

    "Cardiac_HF": {
        "encounter_requirements": (
            "Face-to-face with cardiologist, internist, or FP — "
            "inpatient or outpatient; telehealth only if audio-video (not audio-only)"
        ),
        "documentation": [
            "Echocardiogram documenting EF% (required to distinguish HFrEF from HFpEF)",
            "Progress note explicitly stating systolic/diastolic/combined type (not just 'CHF')",
            "Current medication list (diuretics, ACE/ARB/ARNI, beta-blocker, SGLT2 inhibitor)",
            "NYHA functional class documented in note",
            "For end-stage HF (HCC 222): advanced therapy evaluation (LVAD, transplant, or hospice)",
        ],
        "v28_traps": [
            "I50.9 (unspecified HF) — still maps to HCC 226 in V28; document type and acuity when the record supports it",
            "I50.1 (left ventricular failure) — code the specific type only when the provider documents it",
            "Discharge summary only without outpatient follow-up — need visit in same payment year",
        ],
        "upgrade_path": (
            "I50.9 → I50.20 (systolic unspecified) or I50.30 (diastolic unspecified) → "
            "with EF: I50.22 (chronic systolic) or I50.32 (chronic diastolic)"
        ),
    },

    "Cancer": {
        "encounter_requirements": (
            "Oncologist or treating physician face-to-face with active treatment plan; "
            "inpatient qualifies if attending physician is oncology"
        ),
        "documentation": [
            "Pathology report confirming cancer type, primary site, and grade",
            "Imaging report (CT/PET) documenting active tumor or metastatic sites",
            "Active treatment plan in oncologist's note (chemotherapy, radiation, immunotherapy)",
            "For metastatic codes (HCC 17/18): imaging confirming specific metastatic site",
            "Staging documentation in the note (AJCC stage or equivalent)",
        ],
        "v28_traps": [
            "History of cancer only (Z85.x) — does not map to payment HCC; need active diagnosis codes",
            "Remission codes without active condition codes — lose HCC payment",
            "Missing metastatic site documentation — affects which HCC tier applies",
        ],
        "upgrade_path": (
            "Localized cancer → if metastases identified on imaging, update to metastatic code (C78.x/C79.x) + primary site"
        ),
    },

    "Renal": {
        "encounter_requirements": (
            "Face-to-face with nephrologist or PCP; "
            "GFR-based staging must appear in physician note (not lab report alone)"
        ),
        "documentation": [
            "GFR value with physician-documented CKD stage in progress note",
            "Stage 3 MUST specify 3a (N18.31) or 3b (N18.32) — V28 split these; unspecified N18.30 disfavored",
            "Underlying etiology documented (diabetic nephropathy, hypertensive, IgA, etc.)",
            "For ESRD (N18.6): dialysis modality documented (HD, PD) or transplant status",
            "Medication adjustments for CKD documented (dose adjustments, avoidance of NSAIDs)",
        ],
        "v28_traps": [
            "N18.9 (unspecified CKD) — V28 prefers staged codes; use N18.31/N18.32/N18.4 etc.",
            "Lab-only CKD documentation — GFR lab alone insufficient; needs physician staging in note",
            "CKD stage 2 (N18.2) — does NOT map to a paying V28 HCC",
        ],
        "upgrade_path": (
            "N18.9 → determine stage from GFR: "
            ">60=stage 2 (no pay), 45-59=N18.31 (HCC 329), 30-44=N18.32 (HCC 328), 15-29=N18.4 (HCC 327), <15=N18.5 (HCC 326)"
        ),
    },

    "Behavioral_Health": {
        "encounter_requirements": (
            "Psychiatric provider, behavioral health specialist, or PCP; "
            "telehealth acceptable if audio-video"
        ),
        "documentation": [
            "DSM-5 diagnosis with severity specifier (mild/moderate/severe) in Assessment",
            "For schizophrenia: type specified (paranoid, undifferentiated, schizoaffective, etc.)",
            "For SUD: substance type, severity, and remission status specified",
            "Active treatment documented (medications, therapy modality, MAT for SUD)",
            "Mental status exam (orientation, mood, affect, cognition) in note",
        ],
        "v28_traps": [
            "F32.9 (unspecified major depression) — REMOVED from V28 payment HCCs; must specify severity",
            "F33.9 (unspecified recurrent depression) — REMOVED; F33.1 and F33.2 map to HCC 155, F33.0 (mild) does not",
            "F11.90 (unspecified opioid use) — REMOVED; must use F11.10 (abuse) or F11.20 (dependence)",
            "F10.10 (alcohol abuse, uncomplicated) does not map to a paying V28 HCC; F10.20 (dependence) maps to HCC 139",
        ],
        "upgrade_path": (
            "F32.9 → F32.1 (moderate) or F32.2 (severe without psychosis); "
            "F11.90 → F11.20 (dependence) with documentation of compulsive use"
        ),
    },

    "Neurology_Dementia": {
        "encounter_requirements": (
            "Neurologist, geriatrician, or PCP with documented cognitive assessment; "
            "caregiver-only history insufficient"
        ),
        "documentation": [
            "Objective cognitive assessment score in note: MMSE, MoCA, CDR, or SLUMS",
            "Severity mapped to HCC: MMSE 0-17 = severe (HCC 125), 18-23 = moderate (HCC 126), 24+ = mild (HCC 127)",
            "Etiology specified: Alzheimer's (G30.x), vascular (F01.x), Lewy body (G31.83), frontotemporal (G31.0x)",
            "ADL/IADL functional status documented",
            "Behavioral/psychological symptoms noted if present (agitation, psychosis, wandering)",
        ],
        "v28_traps": [
            "G30.9 (Alzheimer's unspecified) — maps to HCC 127 (mild); "
            "with severity assessment could map to HCC 125/126 with behavioral disturbance codes",
            "No cognitive testing score — hard to defend severity level in RADV audit",
        ],
        "upgrade_path": (
            "Unspecified dementia → conduct MMSE/MoCA → document severity → "
            "use G31.83 (Lewy body) or G30.1 (late onset Alzheimer's) with severity-appropriate HCC"
        ),
    },

    "Wound": {
        "encounter_requirements": (
            "Wound care specialist, surgeon, or hospitalist; "
            "wound care nurse documentation alone insufficient — needs MD/DO/NP/PA countersignature"
        ),
        "documentation": [
            "Wound measurement (length × width × depth in cm) with clinician signature",
            "Depth classification by clinician: pressure ulcer stage 2 (HCC 382), stage 3 (HCC 381), stage 4 (HCC 379)",
            "Anatomical location with laterality",
            "Wound photos attached to note",
            "Wound vac or debridement order with ICD-10 code matching wound stage",
        ],
        "v28_traps": [
            "Wound staging only by wound care nurse without physician co-sign — rejected in RADV",
            "Pressure ulcer vs. diabetic ulcer vs. venous ulcer — use correct category code",
        ],
        "upgrade_path": (
            "L89 (pressure ulcer) → specify stage: L89.x0 (unstageable), L89.x3 (stage 3 → HCC 381), L89.x4 (stage 4 → HCC 379)"
        ),
    },

    "Hepatic": {
        "encounter_requirements": (
            "Gastroenterologist, hepatologist, or internist; "
            "inpatient or outpatient"
        ),
        "documentation": [
            "Liver biopsy (fibrosis/cirrhosis grade), or fibroscan/elastography score in note",
            "Etiology documented: viral (HBV/HCV), alcoholic, NAFLD/NASH",
            "For cirrhosis (HCC 64): decompensated (ascites, varices) vs compensated status",
            "For end-stage (HCC 63): MELD score and/or transplant evaluation",
            "Antiviral therapy documented if HBV/HCV",
        ],
        "v28_traps": [
            "Elevated LFTs alone — not sufficient; needs physician interpretation and diagnosis code",
            "K76.0 (fatty liver) — does NOT map to a paying V28 HCC",
        ],
        "upgrade_path": (
            "K76.0 (fatty liver) → if advanced: K74.60 (unspecified cirrhosis → HCC 64) with biopsy support"
        ),
    },

    "Respiratory": {
        "encounter_requirements": (
            "Pulmonologist, hospitalist, or PCP; "
            "spirometry results should be in chart"
        ),
        "documentation": [
            "Spirometry (FEV1/FVC ratio and % predicted) documented in note",
            "GOLD classification for COPD (I-IV) or asthma severity (mild/moderate/severe/persistent)",
            "Exacerbation history documented (hospitalizations, steroid courses)",
            "Current inhaler therapy documented (SABA, LABA, ICS, LAMA)",
            "For J44.0/J44.1 (acute exacerbation): hospitalization or ED visit record",
        ],
        "v28_traps": [
            "J44.9 (COPD unspecified), J44.0 and J44.1 all map to HCC 280 in V28",
            "Asthma — only severe persistent (J45.5x) maps to a paying HCC (279)",
        ],
        "upgrade_path": (
            "J44.9 → J44.1 only when an acute exacerbation is documented; the HCC does not change"
        ),
    },
}


# ── Hierarchy Enforcement ──────────────────────────────────────────────────────

def enforce_hierarchy(hcc_list: list[int]) -> dict:
    """Apply CMS V28 hierarchies. Returns {kept, suppressed, rules_applied}."""
    hccs = list(dict.fromkeys(int(h) for h in hcc_list))
    present = set(hccs)
    suppressed, rules = set(), []
    for parent, child, description in V28_HIERARCHIES:
        if parent in present and child in present:
            suppressed.add(child)
            rules.append({
                "parent_hcc": parent, "parent_desc": V28_HCC_CATEGORIES[parent]["desc"],
                "suppressed_hcc": child, "suppressed_desc": V28_HCC_CATEGORIES[child]["desc"],
                "rule": description,
            })
    return {"kept": [h for h in hccs if h not in suppressed],
            "suppressed": sorted(suppressed), "rules_applied": rules}


def score_interactions(hcc_list: list[int]) -> dict:
    """Score CMS interactions for HCCs that survived the hierarchy."""
    present, found = set(hcc_list), []
    for ix in V28_INTERACTIONS:
        matches = [sorted(g & present) for g in ix["groups"]]
        if all(matches):
            found.append({"hccs": [m[0] for m in matches], "label": ix["label"],
                          "desc": ix["desc"], "additional_raf": ix["additional_raf"]})
    return {"interactions_found": found,
            "total_interaction_raf": round(sum(f["additional_raf"] for f in found), 4)}


_EDITS: dict[str, list] = {}
for _e in _MODEL["edits"]:
    _EDITS.setdefault(_e["icd10"], []).append(_e)


def apply_dx_edits(code: str, hccs: list[int], age: int, sex: str) -> list[int]:
    """Apply CMS V28 age/sex diagnosis edits to one code's HCCs."""
    for e in _EDITS.get(code, ()):
        if e["sex"] and e["sex"] != {"M": "1", "F": "2"}.get(sex):
            continue
        # age_max = applies at or below; age_min = applies at or above; both = outside the range
        by_age = ((e["age_max"] and age <= int(e["age_max"])) or (e["age_min"] and age >= int(e["age_min"])))
        if (e["age_min"] or e["age_max"]) and not by_age:
            continue
        return [] if e["action"] == "invalid" else [int(e["hcc"])]
    return hccs


def _age_sex_coefficient(age: int, sex: str = "F") -> float:
    if age < 65:
        raise ValueError("RAF estimates cover the community aged segment only (age 65 or older)")
    if sex not in ("F", "M"):
        raise ValueError("sex must be 'F' or 'M'")
    band = "95_GT" if age >= 95 else f"{age // 5 * 5}_{age // 5 * 5 + 4}"
    return _COEF[f"{sex}{band}"]


def simulate_raf(hcc_list: list[int], age: int = 70, sex: str = "F") -> dict:
    """Estimate the raw and payment-adjusted V28 score for a CNA beneficiary."""
    demo_raf = _age_sex_coefficient(age, sex.upper())
    hccs = [int(h) for h in hcc_list]
    unknown = [h for h in hccs if h not in V28_HCC_CATEGORIES]
    if unknown:
        raise ValueError(f"Not V28 payment HCCs: {', '.join(map(str, unknown))}")
    # CMS "heart interaction patch": HCC 223 only counts alongside another HF HCC
    if 223 in hccs and not {221, 222, 224, 225, 226} & set(hccs):
        hccs = [h for h in hccs if h != 223]

    hierarchy = enforce_hierarchy(hccs)
    active = hierarchy["kept"]
    details = [{"hcc": h, "desc": V28_HCC_CATEGORIES[h]["desc"],
                "raf_weight": V28_HCC_CATEGORIES[h]["raf_weight"]} for h in active]
    hcc_raf = sum(d["raf_weight"] for d in details)
    interactions = score_interactions(active)
    n = len(active)
    count_raf = _COEF["D10P"] if n >= 10 else _COEF[f"D{n}"] if n else 0.0
    total = demo_raf + hcc_raf + interactions["total_interaction_raf"] + count_raf

    return {
        "total_raf": round(total, 4),
        "adjusted_raf": round(total / NORMALIZATION_FACTOR * (1 - MA_CODING_ADJUSTMENT), 4),
        "demographic_raf": demo_raf,
        "hcc_raf": round(hcc_raf, 4),
        "interaction_raf": interactions["total_interaction_raf"],
        "hcc_count_raf": count_raf,
        "active_hccs": details,
        "suppressed_hccs": hierarchy["suppressed"],
        "hierarchy_rules_applied": hierarchy["rules_applied"],
        "interactions_found": interactions["interactions_found"],
        "payment_year": PAYMENT_YEAR,
        "normalization_factor": NORMALIZATION_FACTOR,
        "ma_coding_adjustment": MA_CODING_ADJUSTMENT,
        "note": ("Estimate for the community, non-dual, aged segment. "
                 "Use official CMS model software for payment."),
    }


def get_radv_requirements(hcc: int) -> dict | None:
    """Return RADV documentation requirements for a given HCC number."""
    return V28_RADV_REQUIREMENTS.get(V28_HCC_CATEGORIES.get(hcc, {}).get("family", ""))
