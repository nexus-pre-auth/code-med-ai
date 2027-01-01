"""
CodeMed Group — official data loader.

Government data reaches CodeMed one way: through the Nexus Government Data API.
This reads its bulk feeds and replaces CodeMed's copy. Nothing here calls CMS
directly, and nothing is typed in by hand.

  GOVDATA_API_URL + GOVDATA_API_KEY set   read the live feeds
  not set                                 read the snapshot files in data/official/
                                          (or in GOVDATA_SNAPSHOT_DIR)

Each dataset is replaced in one transaction. If a feed is missing, unreachable or
suspiciously small, the data already loaded is kept and the problem is reported.

Usage:
  python data/govdata_sync.py              load everything available
  python data/govdata_sync.py --strict     exit 1 if any dataset failed
"""
import argparse
import gzip
import json
import logging
import os
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("codemed.govdata_sync")
HERE = Path(__file__).parent
SNAPSHOTS = Path(os.environ.get("GOVDATA_SNAPSHOT_DIR") or HERE / "official")
DEFAULT_DB = Path(os.environ.get("DB_PATH") or HERE / "nexusauth.db")

# A feed with fewer records than this is broken, not small.
MINIMUM = {"hcc-model": 1000, "hcc-mappings": 15000, "coverage-policies": 1000,
           "coverage-articles": 800}
# And one that shrinks this much since the last load needs a person to look.
MAX_SHRINK = 0.20

SCHEMA = """
CREATE TABLE IF NOT EXISTS data_sources (
    dataset     TEXT PRIMARY KEY,
    records     INTEGER NOT NULL,
    source_name TEXT,
    fetched_at  TEXT,
    loaded_at   TEXT NOT NULL,
    loaded_from TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_codes (
    icd10_code TEXT NOT NULL,
    policy_id  TEXT NOT NULL,
    covered    INTEGER NOT NULL,
    grp        INTEGER NOT NULL,
    PRIMARY KEY (icd10_code, policy_id, covered, grp)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_policy_codes_policy ON policy_codes(policy_id);
CREATE TABLE IF NOT EXISTS policy_groups (
    policy_id    TEXT NOT NULL,
    covered      INTEGER NOT NULL,
    grp          INTEGER NOT NULL,
    instructions TEXT NOT NULL,
    PRIMARY KEY (policy_id, covered, grp)
) WITHOUT ROWID;
"""


class SyncError(Exception):
    pass


def prepare(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for table, column, kind in (
        ("documents", "origin", "TEXT DEFAULT 'codemed'"), ("documents", "citation", "TEXT"),
        ("documents", "contractor", "TEXT"), ("documents", "related_ids", "TEXT DEFAULT '[]'"),
        ("v28_hcc_codes", "v28_hccs", "TEXT DEFAULT '[]'"), ("v28_hcc_codes", "citation", "TEXT"),
    ):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    conn.commit()


# ── Reading ───────────────────────────────────────────────────

def read_live(dataset: str, url: str, key: str):
    after = 0
    while after is not None:
        query = urllib.parse.urlencode({"after": after, "limit": 1000})
        request = urllib.request.Request(
            f"{url.rstrip('/')}/api/v1/gov/bulk/{dataset}?{query}", headers={"X-API-Key": key})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                page = json.load(response)
        except urllib.error.HTTPError as err:
            raise SyncError(f"Gov Data API answered {err.code} for {dataset}") from err
        except (urllib.error.URLError, TimeoutError, ValueError) as err:
            raise SyncError(f"Gov Data API could not be read for {dataset}: {err}") from err
        yield from page["data"]
        after = page["meta"]["next"]


def read_snapshot(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            yield json.loads(line)["record"]


# ── Writing ───────────────────────────────────────────────────

def load_model(conn, records: list) -> None:
    from v28_hcc_categories import _FAMILY_OF, severity_for
    weights = {r["key"].upper(): r["factor"] for r in records if r["kind"] == "factor"}
    rows = []
    for r in records:
        if r["kind"] == "category":
            hcc = int(r["key"][3:])
            weight = weights[f"CNA_HCC{hcc}"]
            rows.append((hcc, r["label"], _FAMILY_OF.get(hcc, "Other"), severity_for(weight), weight))
    if len(rows) != 115:
        raise SyncError(f"V28 has 115 categories, the feed has {len(rows)}")
    conn.execute("DELETE FROM v28_hcc_categories")
    conn.executemany(
        "INSERT INTO v28_hcc_categories (hcc_number, description, disease_family, severity, "
        "raf_weight) VALUES (?,?,?,?,?)", rows)


def load_mappings(conn, records: list) -> None:
    """Today's V28 answer comes from the newest year; the V24 answer from the
    newest year CMS still published one."""
    categories = dict(conn.execute("SELECT hcc_number, description FROM v28_hcc_categories"))
    severity = dict(conn.execute("SELECT hcc_number, severity FROM v28_hcc_categories"))
    if not categories:
        raise SyncError("load hcc-model before hcc-mappings")
    newest = {}
    for r in records:
        for model in ("CMS-HCC V28", "CMS-HCC V24"):
            if model in r["models"]:
                newest[model] = max(newest.get(model, 0), r["payment_year"])
    if set(newest) != {"CMS-HCC V28", "CMS-HCC V24"}:
        raise SyncError("the mapping feed needs a V28 year and a V24 year")

    codes: dict = {}
    for r in sorted(records, key=lambda r: r["payment_year"]):
        code = codes.setdefault(r["icd10_code"], {"v28": [], "v24": []})
        code.update(description=r["description"], citation=r["citation"])
        for model, field in (("CMS-HCC V28", "v28"), ("CMS-HCC V24", "v24")):
            entry = r["models"].get(model)
            if entry and entry["payment"] and r["payment_year"] == newest[model]:
                code[field] = entry["categories"]
    order = ("critical", "high", "medium", "standard")
    rows = []
    for name, c in codes.items():
        v28 = sorted(c["v28"], key=int)
        tiers = [severity[int(h)] for h in v28]
        rows.append((
            name, c["description"], v28[0] if v28 else None, c["v24"][0] if c["v24"] else None,
            bool(v28), bool(c["v24"]), "; ".join(categories[int(h)] for h in v28) or None,
            min(tiers, key=order.index) if tiers else "standard",
            json.dumps([int(h) for h in v28]), json.dumps(c["citation"]),
        ))
    if sum(r[4] for r in rows) < 7000:
        raise SyncError("fewer than 7,000 codes map to V28, which can't be right")
    conn.execute("DELETE FROM v28_hcc_codes")
    conn.executemany(
        "INSERT INTO v28_hcc_codes (icd10_code, description, v28_hcc, v24_hcc, v28_pays, v24_pays, "
        "hcc_label, payment_tier, v28_hccs, citation) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)


def _in_force(r: dict, today: str) -> bool:
    """Proposed policies have no effective date, and must never be cited."""
    if not r["effective_date"] or r["effective_date"] > today or r.get("status") == "P":
        return False
    return not r.get("retirement_date") or r["retirement_date"] > today


def _insert_document(conn, r: dict, kind: str) -> None:
    conn.execute(
        "INSERT INTO documents (source_id, source_type, title, document_type, payer_code, "
        "source_url, content_text, hcpcs_codes, confidence_score, effective_date, content_hash, "
        "origin, citation, contractor, related_ids) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (r["policy_id"], kind, r["title"], kind, "CMS", r["url"], r["text"],
         json.dumps(r.get("hcpcs_codes", [])), 1.0, r["effective_date"],
         r["citation"]["record_hash"], "govdata", json.dumps(r["citation"]), r["contractor"],
         json.dumps(r.get("lcd_ids", []))))


def load_policies(conn, records: list) -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    # Any LCD or NCD that didn't come from the feed is unverified, so it goes too.
    conn.execute("DELETE FROM documents WHERE source_type IN ('lcd', 'ncd')")
    for r in records:
        if _in_force(r, today):
            _insert_document(conn, r, r["doc_type"].lower())


def load_articles(conn, records: list) -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    conn.execute("DELETE FROM documents WHERE source_type = 'article'")
    conn.execute("DELETE FROM policy_codes")
    conn.execute("DELETE FROM policy_groups")
    for r in records:
        if not _in_force(r, today):
            continue
        _insert_document(conn, r, "article")
        for covered, groups in ((1, r["covered_groups"]), (0, r["noncovered_groups"])):
            for g in groups:
                conn.execute("INSERT INTO policy_groups VALUES (?,?,?,?)",
                             (r["policy_id"], covered, g["group"], g["instructions"]))
                conn.executemany("INSERT INTO policy_codes VALUES (?,?,?,?)",
                                 [(c, r["policy_id"], covered, g["group"]) for c in g["codes"]])


LOADERS = {"hcc-model": load_model, "hcc-mappings": load_mappings,
           "coverage-policies": load_policies, "coverage-articles": load_articles}


def save_snapshot(dataset: str, records: list) -> None:
    """Keep the model file the scoring code reads in step with the live feed."""
    target = HERE / "official" / f"{dataset}.jsonl.gz"
    partial = target.with_suffix(".partial")
    with gzip.open(partial, "wt", encoding="utf-8") as out:
        for record in records:
            out.write(json.dumps({"dataset": dataset, "record": record}, sort_keys=True) + "\n")
    partial.replace(target)


def sync(conn: sqlite3.Connection, url: str = "", key: str = "", snapshots: Path = SNAPSHOTS) -> dict:
    """Load every dataset. Returns {dataset: problem or None}."""
    prepare(conn)
    outcome = {}
    for dataset, load in LOADERS.items():
        path = snapshots / f"{dataset}.jsonl.gz"
        before = conn.execute("SELECT records, loaded_from FROM data_sources WHERE dataset=?", (dataset,)).fetchone()
        sources = [("live", lambda: read_live(dataset, url, key))] if url and key else []
        # A bundled file must not overwrite newer data that came from the API.
        if path.exists() and (not before or before[1] == "snapshot"):
            sources.append(("snapshot", lambda: read_snapshot(path)))
        problem = None if before and not (url and key) else "no Gov Data API configured and no snapshot file"
        for name, read in sources:
            try:
                records = list(read())
                if len(records) < MINIMUM[dataset]:
                    raise SyncError(f"only {len(records)} records, expected {MINIMUM[dataset]} or more")
                if before and len(records) < before[0] * (1 - MAX_SHRINK):
                    raise SyncError(f"dropped from {before[0]} to {len(records)} records")
                with conn:  # all or nothing
                    load(conn, records)
                    newest = max(records, key=lambda r: r["citation"]["source_fetched_at"])["citation"]
                    conn.execute(
                        "INSERT OR REPLACE INTO data_sources VALUES (?,?,?,?,?,?)",
                        (dataset, len(records), newest["source_name"], newest["source_fetched_at"],
                         datetime.now(timezone.utc).isoformat(), name))
                if name == "live" and dataset == "hcc-model":
                    save_snapshot(dataset, records)
                problem = None
                logger.info("%s: %s records from %s", dataset, len(records), name)
                break
            except (SyncError, KeyError, ValueError, sqlite3.Error, OSError) as err:
                problem = f"{name}: {err}"
                logger.error("%s: %s. Keeping what was loaded before.", dataset, problem)
        outcome[dataset] = problem
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    conn = sqlite3.connect(args.db)
    outcome = sync(conn, os.environ.get("GOVDATA_API_URL", ""), os.environ.get("GOVDATA_API_KEY", ""))
    for dataset, problem in outcome.items():
        print(f"  {dataset:<20} {'ok' if not problem else 'NOT LOADED: ' + problem}")
    return 1 if args.strict and any(outcome.values()) else 0


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
