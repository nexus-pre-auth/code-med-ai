"""
CodeMed Group — combination-code checks.

Finds diagnoses that ICD-10-CM says to report with one combination code. The rules
come from the ICD-10-CM Official Guidelines, sections I.C.9.a (hypertension with
heart failure or kidney disease) and I.A.15 ("with", used for diabetes with kidney
disease). Both presume a link unless the record says the conditions are unrelated,
so each finding asks a coder to check the record. It never changes a code.
"""
HEART_FAILURE = "I50"
LATE_CKD = ("N18.5", "N18.6")
HTN_SOURCE = "ICD-10-CM Official Guidelines I.C.9.a"
DM_SOURCE = "ICD-10-CM Official Guidelines I.A.15"


def _finding(codes: list, use: str, title: str, source: str) -> dict:
    return {
        "codes": sorted(codes), "recommended_code": use, "recommended_description": title,
        "also_report": "Keep the code for the kidney disease stage or type of heart failure.",
        "check": "Applies unless the record says the conditions are unrelated.",
        "source": source,
    }


def check_combinations(codes: list[str]) -> list[dict]:
    present = {c.strip().upper() for c in codes if c and c.strip()}
    ckd = [c for c in present if c.startswith("N18")]
    failure = [c for c in present if c.startswith(HEART_FAILURE)]
    late = any(c in LATE_CKD for c in ckd)
    found = []
    if "I10" in present and ckd and failure:
        found.append(_finding(
            ["I10", *ckd, *failure], "I13.2" if late else "I13.0",
            "Hypertensive heart and chronic kidney disease with heart failure and "
            + ("stage 5 or end-stage kidney disease" if late else "stage 1-4 or unspecified kidney disease"),
            HTN_SOURCE))
    elif "I10" in present and ckd:
        found.append(_finding(
            ["I10", *ckd], "I12.0" if late else "I12.9",
            "Hypertensive chronic kidney disease with "
            + ("stage 5 or end-stage kidney disease" if late else "stage 1-4 or unspecified kidney disease"),
            HTN_SOURCE))
    elif "I10" in present and failure:
        found.append(_finding(["I10", *failure], "I11.0",
                              "Hypertensive heart disease with heart failure", HTN_SOURCE))
    for plain, combined, kind in (("E11.9", "E11.22", "Type 2"), ("E10.9", "E10.22", "Type 1")):
        if plain in present and ckd:
            found.append(_finding([plain, *ckd], combined,
                                  f"{kind} diabetes mellitus with diabetic chronic kidney disease", DM_SOURCE))
    return found
