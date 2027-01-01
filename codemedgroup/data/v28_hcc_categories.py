"""
CodeMed Group — CMS-HCC V28 categories, hierarchy and risk scores.

Everything numeric here is read from data/official/hcc-model.jsonl.gz, which is
CMS's own V28 model software as served by the Nexus Government Data API. Do not
type a category, weight or rule into this file by hand.

Two things are CodeMed's own, and only used for display:
  - `family` groups categories so a RADV documentation checklist can be shown
  - `severity` is a label for the size of the CMS factor
"""
import gzip
import json
from pathlib import Path

MODEL_FILE = Path(__file__).parent / "official" / "hcc-model.jsonl.gz"

# CMS Rate Announcement factors for the 2024 CMS-HCC (V28) model. A raw score is
# DIVIDED by the normalization factor, then reduced by the coding adjustment.
# 2027: cms.gov "Calendar Year 2027 Risk Adjustment Implementation Information".
NORMALIZATION = {2026: 1.067, 2027: 1.079}
PAYMENT_YEAR = 2027
MA_CODING_ADJUSTMENT = 0.059

_FAMILIES = {
    "Infectious": [1, 2, 6], "Cancer": range(17, 24), "Diabetes": range(35, 39),
    "Metabolic": range(48, 52), "Hepatic": [62, 63, 64, 65, 68], "GI": range(77, 82),
    "Rheumatology": range(92, 95), "Hematologic": range(107, 116),
    "Neurology_Dementia": range(125, 128), "Behavioral_Health": [*range(135, 140), *range(151, 156)],
    "Neurology": range(180, 203), "Cardiorespiratory": range(211, 214),
    "Cardiac_HF": range(221, 227), "Cardiac_CAD": range(227, 230), "Cardiac_Arrhythmia": [238],
    "Cerebrovascular": range(248, 255), "Vascular": range(263, 268),
    "Respiratory": range(276, 284), "Eye": range(298, 301), "Renal": range(326, 330),
    "Wound": range(379, 384),
}
_FAMILY_OF = {hcc: name for name, members in _FAMILIES.items() for hcc in members}

# Groups and interaction terms exactly as defined in CMS macro V2826T1M.
_GROUPS = {
    "DIABETES": range(35, 39), "CARD_RESP_FAIL": range(211, 214), "HF": range(221, 227),
    "CHR_LUNG": range(276, 281), "KIDNEY": range(326, 330), "HCC238": [238],
    "SUBSTANCE_USE": range(135, 140), "PSYCHIATRIC": range(151, 156),
}
_INTERACTIONS = {
    "DIABETES_HF_V28": ("DIABETES", "HF"), "HF_CHR_LUNG_V28": ("HF", "CHR_LUNG"),
    "HF_KIDNEY_V28": ("HF", "KIDNEY"), "CHR_LUNG_CARD_RESP_FAIL_V28": ("CHR_LUNG", "CARD_RESP_FAIL"),
    "HF_HCC238_V28": ("HF", "HCC238"),
    "gSubUseDisorder_gPsych_V28": ("SUBSTANCE_USE", "PSYCHIATRIC"),
}


def severity_for(factor: float) -> str:
    if factor >= 1.0:
        return "critical"
    if factor >= 0.5:
        return "high"
    return "medium" if factor >= 0.25 else "standard"


def _load():
    categories, factors, hierarchies = {}, {}, []
    with gzip.open(MODEL_FILE, "rt", encoding="utf-8") as lines:
        records = [json.loads(line)["record"] for line in lines]
    for r in records:
        if r["kind"] == "factor":
            factors[r["key"].upper()] = {"factor": r["factor"], "label": r["label"]}
    for r in records:
        if r["kind"] != "category":
            continue
        hcc = int(r["key"][3:])
        weight = factors[f"CNA_HCC{hcc}"]["factor"]
        categories[hcc] = {
            "desc": r["label"], "family": _FAMILY_OF.get(hcc, "Other"),
            "severity": severity_for(weight), "raf_weight": weight,
            "hierarchy_group": None, "supersedes": r["supersedes"],
        }
    for parent, cat in categories.items():
        for child in cat["supersedes"]:
            hierarchies.append((parent, child, f"CMS V28 hierarchy: HCC {parent} replaces HCC {child}"))
    if len(categories) != 115:
        raise RuntimeError(f"{MODEL_FILE} should hold 115 V28 categories, found {len(categories)}")
    return categories, factors, hierarchies


V28_HCC_CATEGORIES, V28_FACTORS, V28_HIERARCHIES = _load()

# Kept for the count shown in the API: the interaction terms CMS scores.
V28_INTERACTIONS = [{"label": name, "groups": groups} for name, groups in _INTERACTIONS.items()]


# ── RADV documentation checklists (CodeMed guidance, not CMS text) ────────────
V28_RADV_REQUIREMENTS: dict[str, dict] = {'Diabetes': {'encounter_requirements': 'Face-to-face encounter with eligible CPT/HCPCS code; '
                                        'physician/NP/PA only — no labs or radiology alone',
              'documentation': ['Progress note dated within payment year with DM type and complication in '
                                'Assessment/Plan',
                                'MEAT: Monitor (HbA1c trending), Evaluate (exam findings), Assess (diagnosis '
                                'statement), Treat (medications/insulin listed)',
                                'For complication codes: objective findings (GFR for nephropathy, '
                                'monofilament test for neuropathy, fundus exam for retinopathy)',
                                'For HCC 36 (severe acute): DKA hospitalization record or ketoacidosis labs '
                                'with physician interpretation',
                                'For HCC 37 (chronic complications): specific complication code must be '
                                'used, not E11.9']},
 'Cardiac_HF': {'encounter_requirements': 'Face-to-face with cardiologist, internist, or FP — inpatient or '
                                          'outpatient; telehealth only if audio-video (not audio-only)',
                'documentation': ['Echocardiogram documenting EF% (required to distinguish HFrEF from HFpEF)',
                                  'Progress note explicitly stating systolic/diastolic/combined type (not '
                                  "just 'CHF')",
                                  'Current medication list (diuretics, ACE/ARB/ARNI, beta-blocker, SGLT2 '
                                  'inhibitor)',
                                  'NYHA functional class documented in note',
                                  'For end-stage HF (HCC 222): advanced therapy evaluation (LVAD, '
                                  'transplant, or hospice)']},
 'Cancer': {'encounter_requirements': 'Oncologist or treating physician face-to-face with active treatment '
                                      'plan; inpatient qualifies if attending physician is oncology',
            'documentation': ['Pathology report confirming cancer type, primary site, and grade',
                              'Imaging report (CT/PET) documenting active tumor or metastatic sites',
                              "Active treatment plan in oncologist's note (chemotherapy, radiation, "
                              'immunotherapy)',
                              'For metastatic codes (HCC 17/18): imaging confirming specific metastatic site',
                              'Staging documentation in the note (AJCC stage or equivalent)']},
 'Renal': {'encounter_requirements': 'Face-to-face with nephrologist or PCP; GFR-based staging must appear '
                                     'in physician note (not lab report alone)',
           'documentation': ['GFR value with physician-documented CKD stage in progress note',
                             'Stage 3 MUST specify 3a (N18.31) or 3b (N18.32) — V28 split these; unspecified '
                             'N18.30 disfavored',
                             'Underlying etiology documented (diabetic nephropathy, hypertensive, IgA, etc.)',
                             'For ESRD (N18.6): dialysis modality documented (HD, PD) or transplant status',
                             'Medication adjustments for CKD documented (dose adjustments, avoidance of '
                             'NSAIDs)']},
 'Behavioral_Health': {'encounter_requirements': 'Psychiatric provider, behavioral health specialist, or '
                                                 'PCP; telehealth acceptable if audio-video',
                       'documentation': ['DSM-5 diagnosis with severity specifier (mild/moderate/severe) in '
                                         'Assessment',
                                         'For schizophrenia: type specified (paranoid, undifferentiated, '
                                         'schizoaffective, etc.)',
                                         'For SUD: substance type, severity, and remission status specified',
                                         'Active treatment documented (medications, therapy modality, MAT '
                                         'for SUD)',
                                         'Mental status exam (orientation, mood, affect, cognition) in '
                                         'note']},
 'Neurology_Dementia': {'encounter_requirements': 'Neurologist, geriatrician, or PCP with documented '
                                                  'cognitive assessment; caregiver-only history insufficient',
                        'documentation': ['Objective cognitive assessment score in note: MMSE, MoCA, CDR, or '
                                          'SLUMS',
                                          'Dementia severity (mild, moderate or severe) stated by the '
                                          'clinician',
                                          "Etiology specified: Alzheimer's (G30.x), vascular (F01.x), Lewy "
                                          'body (G31.83), frontotemporal (G31.0x)',
                                          'ADL/IADL functional status documented',
                                          'Behavioral/psychological symptoms noted if present (agitation, '
                                          'psychosis, wandering)']},
 'Wound': {'encounter_requirements': 'Wound care specialist, surgeon, or hospitalist; wound care nurse '
                                     'documentation alone insufficient — needs MD/DO/NP/PA countersignature',
           'documentation': ['Wound measurement (length × width × depth in cm) with clinician signature',
                             'Depth or stage of the wound recorded by the clinician',
                             'Anatomical location with laterality',
                             'Wound photos attached to note',
                             'Wound vac or debridement order with ICD-10 code matching wound stage']},
 'Hepatic': {'encounter_requirements': 'Gastroenterologist, hepatologist, or internist; inpatient or '
                                       'outpatient',
             'documentation': ['Liver biopsy (fibrosis/cirrhosis grade), or fibroscan/elastography score in '
                               'note',
                               'Etiology documented: viral (HBV/HCV), alcoholic, NAFLD/NASH',
                               'For cirrhosis (HCC 64): decompensated (ascites, varices) vs compensated '
                               'status',
                               'For end-stage (HCC 63): MELD score and/or transplant evaluation',
                               'Antiviral therapy documented if HBV/HCV']},
 'Respiratory': {'encounter_requirements': 'Pulmonologist, hospitalist, or PCP; spirometry results should be '
                                           'in chart',
                 'documentation': ['Spirometry (FEV1/FVC ratio and % predicted) documented in note',
                                   'GOLD classification for COPD (I-IV) or asthma severity '
                                   '(mild/moderate/severe/persistent)',
                                   'Exacerbation history documented (hospitalizations, steroid courses)',
                                   'Current inhaler therapy documented (SABA, LABA, ICS, LAMA)',
                                   'For J44.0/J44.1 (acute exacerbation): hospitalization or ED visit '
                                   'record']}}


def enforce_hierarchy(hcc_list: list[int]) -> dict:
    """Drop categories that CMS replaces with a more severe one.
    Returns {kept, suppressed, rules_applied}."""
    present = set(hcc_list)
    suppressed, rules = set(), []
    for parent, child, rule in V28_HIERARCHIES:
        if parent in present and child in present:
            suppressed.add(child)
            rules.append({
                "parent_hcc": parent, "parent_desc": V28_HCC_CATEGORIES[parent]["desc"],
                "suppressed_hcc": child, "suppressed_desc": V28_HCC_CATEGORIES[child]["desc"],
                "rule": rule,
            })
    return {
        "kept": [h for h in hcc_list if h not in suppressed],
        "suppressed": sorted(suppressed),
        "rules_applied": rules,
    }


def segment_for(age: int, segment: str = "CNA") -> str:
    """CMS scores members under 65 with the disabled version of a community model."""
    return f"{segment[:2]}D" if age < 65 and segment in ("CNA", "CFA", "CPA") else segment


def _factor(segment: str, variable: str) -> float:
    found = V28_FACTORS.get(f"{segment}_{variable}".upper())
    return found["factor"] if found else 0.0


def score_interactions(hcc_list: list[int], segment: str = "CNA") -> dict:
    """CMS's interaction and payment-HCC-count terms for categories that are left
    after the hierarchy. Returns {interactions_found, total_interaction_raf}."""
    present = set(hcc_list)
    found = []
    for name, (first, second) in _INTERACTIONS.items():
        pair = [min(present & set(_GROUPS[g]), default=None) for g in (first, second)]
        factor = _factor(segment, name)
        if None not in pair and factor:
            found.append({
                "hccs": pair, "label": name, "additional_raf": factor,
                "desc": V28_FACTORS[f"{segment}_{name}".upper()]["label"],
            })
    count = len(present & set(V28_HCC_CATEGORIES))
    variable = "D10P" if count >= 10 else f"D{count}"
    if count and _factor(segment, variable):
        found.append({
            "hccs": [], "label": variable, "additional_raf": _factor(segment, variable),
            "desc": V28_FACTORS[f"{segment}_{variable}"]["label"],
        })
    return {
        "interactions_found": found,
        "total_interaction_raf": round(sum(i["additional_raf"] for i in found), 4),
    }


def _age_band(age: int) -> str:
    for top, band in ((34, "0_34"), (44, "35_44"), (54, "45_54"), (59, "55_59"), (64, "60_64")):
        if age <= top:
            return band
    if age >= 95:
        return "95_GT"
    low = age - age % 5
    return f"{low}_{low + 4}"


def simulate_raf(hcc_list: list[int], age: int = 70, sex: str = "F", segment: str = "CNA") -> dict:
    """Raw V28 risk score for a continuing enrollee, using CMS's factors.

    Not included: originally-disabled and Medicaid status, and new enrollees.
    """
    segment = segment_for(age, segment)
    hccs = [h for h in dict.fromkeys(hcc_list) if h in V28_HCC_CATEGORIES]
    unknown = sorted(set(hcc_list) - set(hccs))
    # CMS "heart interaction patch": HCC 223 only counts beside another heart
    # failure category.
    if 223 in hccs and not {221, 222, 224, 225, 226} & set(hccs):
        hccs.remove(223)
    hierarchy = enforce_hierarchy(hccs)
    details = [
        {"hcc": h, "desc": V28_HCC_CATEGORIES[h]["desc"], "raf_weight": _factor(segment, f"HCC{h}")}
        for h in hierarchy["kept"]
    ]
    interactions = score_interactions(hierarchy["kept"], segment)
    demographic = _factor(segment, f"{'M' if sex.upper() == 'M' else 'F'}{_age_band(age)}")
    hcc_raf = sum(d["raf_weight"] for d in details)
    return {
        "total_raf": round(demographic + hcc_raf + interactions["total_interaction_raf"], 4),
        "demographic_raf": demographic,
        "hcc_raf": round(hcc_raf, 4),
        "interaction_raf": interactions["total_interaction_raf"],
        "active_hccs": details,
        "suppressed_hccs": hierarchy["suppressed"],
        "hierarchy_rules_applied": hierarchy["rules_applied"],
        "interactions_found": interactions["interactions_found"],
        "unknown_hccs": unknown,
        "segment": segment,
        "note": "CMS V28 relative factors. An estimate: it leaves out originally-disabled "
                "and Medicaid status, and new enrollees.",
    }


def adjust_raf(raw: float, plan_type: str = "non_pace", year: int = PAYMENT_YEAR) -> dict:
    """Payment score: raw / normalization factor x (1 - coding adjustment)."""
    factor = NORMALIZATION[year]
    result = {
        "payment_year": year, "normalization_factor": factor,
        "ma_coding_adjustment": MA_CODING_ADJUSTMENT,
        "adjusted_raf": round(raw / factor * (1 - MA_CODING_ADJUSTMENT), 4),
        "methodology": f"adjusted_raf = {raw} / {factor} x (1 - {MA_CODING_ADJUSTMENT})",
    }
    if plan_type == "pace":
        result["plan_note"] = ("V28 half only. For 2027 CMS pays PACE on 50% V28 and 50% of the "
                               "older V22 model, which CodeMed doesn't calculate.")
    return result


def get_radv_requirements(hcc: int) -> dict | None:
    """CodeMed's RADV documentation checklist for a category, if there is one."""
    return V28_RADV_REQUIREMENTS.get(V28_HCC_CATEGORIES.get(hcc, {}).get("family", ""))
