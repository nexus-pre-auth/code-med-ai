"""Regenerate data/cms/*.csv from CMS-derived packages.

    pip install hccinfhir==0.6.0 simple-icd-10-cm==1.5.0
    python scripts/refresh_cms_data.py

Sources
  hccinfhir (Apache-2.0)   CMS ICD-10 mappings (PY2027 V28, PY2026 V24), V28 labels,
                           hierarchies and relative factors, repackaged from CMS files.
  simple-icd-10-cm (MIT)   ICD-10-CM April 2026 code set and descriptions (CDC/CMS).

These are redistributions, not direct CMS downloads. Compare against the CMS ZIPs
before relying on them for payment or submission.
"""
import collections
import csv
import gzip
import io
import json
from importlib.resources import files
from pathlib import Path

import simple_icd_10_cm as icd

SRC = files("hccinfhir") / "data"
OUT = Path(__file__).resolve().parent.parent / "data" / "cms"
V28, V24 = "CMS-HCC Model V28", "CMS-HCC Model V24"


def rows(name):
    return csv.DictReader(io.StringIO((SRC / name).read_text()))


def mapping(name, model):
    out = collections.defaultdict(set)
    for r in rows(name):
        if r["model_name"] == model:
            out[r["diagnosis_code"]].add(int(r["cc"]))
    return out


def dotted(code):
    return code if len(code) <= 3 else f"{code[:3]}.{code[3:]}"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    v28 = mapping("ra_dx_to_cc_2027.csv", V28)
    v24 = mapping("ra_dx_to_cc_2026.csv", V24)

    all_codes = icd.get_all_codes(with_dots=True)
    billable = {c for c in all_codes if icd.is_leaf(c)}
    wanted = billable | {dotted(c) for c in v28}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["icd10_code", "description", "v28_hccs", "v24_hccs"])
    for code in sorted(wanted):
        raw = code.replace(".", "")
        desc = icd.get_full_description(code) if hasattr(icd, "get_full_description") and icd.is_valid_item(code) \
            else icd.get_description(code) if icd.is_valid_item(code) else ""
        w.writerow([code, desc, ";".join(map(str, sorted(v28.get(raw, ())))),
                    ";".join(map(str, sorted(v24.get(raw, ()))))])
    (OUT / "icd10_hcc_map.csv.gz").write_bytes(gzip.compress(buf.getvalue().encode(), 9, mtime=0))

    coef = {}
    for r in rows("ra_coefficients_2026.csv"):
        name = r["coefficient"]
        if name.startswith("CNA_") and (r["model_version"] == "C28" or name.endswith("_V28")) \
                and r["model_domain"] == "CMS-HCC":
            coef[name[4:]] = float(r["value"])
    labels = {int(r["cc"][3:]): r["label"] for r in rows("ra_labels_2026.csv")
              if r["model_domain"] == "CMS-HCC" and r["model_version"] == "V28" and r["cc"].startswith("HCC")}
    hier = sorted({(int(r["cc_parent"]), int(r["cc_child"])) for r in rows("ra_hierarchies_2026.csv")
                   if r["model_domain"] == "CMS-HCC" and r["model_version"] == "V28"})
    edits = [{"icd10": dotted(r["icd10"]), "type": r["edit_type"], "sex": r["sex"], "age_min": r["age_min"],
              "age_max": r["age_max"], "action": r["action"], "hcc": r["cc_override"]}
             for r in rows("ra_dx_edits.csv") if r["model_name"] == V28]
    (OUT / "v28_model.json").write_text(json.dumps({
        "mapping_year": 2027, "segment": "CNA (community, non-dual, aged)",
        "labels": labels, "coefficients": coef, "hierarchies": hier, "edits": edits}, indent=1, sort_keys=True))
    print(len(wanted), "codes;", len(v28), "V28-mapped;", len(labels), "HCCs;", len(hier), "hierarchy pairs;", len(edits), "edits")


if __name__ == "__main__":
    main()
