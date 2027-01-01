"""
CodeMed Group — Data Ingestion Pipeline
Adds payer policies, HIPAA documents and files you already have to nexusauth.db.

CMS policies, diagnosis mappings and risk factors don't come in here. They come
through the Nexus Government Data API: see govdata_sync.py.

Usage:
  python ingest.py --type json     --file lcd_export.json --db data/nexusauth.db
  python ingest.py --type csv      --file policies.csv --db data/nexusauth.db
  python ingest.py --type payer    --file aetna_policies.csv --payer AETNA
  python ingest.py --type hipaa    --file hipaa_privacy_rule.txt
  python ingest.py --type rebuild-fts --db data/nexusauth.db
"""
import argparse, csv, hashlib, json, logging, re, sqlite3, time, xml.etree.ElementTree as ET
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("codemedgroup.ingest")

DEFAULT_DB = Path(__file__).parent / "nexusauth.db"


# ── Database helpers ──────────────────────────────────────────

def connect_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def compute_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def insert_document(conn: sqlite3.Connection, doc: dict) -> bool:
    """Insert a document. Returns True if inserted, False if duplicate."""
    content = doc.get("content_text") or ""
    h = compute_hash(content)
    try:
        conn.execute("""
            INSERT OR IGNORE INTO documents
            (source_id, source_type, title, document_type, payer_code, source_url,
             content_text, indication_text, coding_text, cpt_codes, icd10_codes,
             hcpcs_codes, specialties, confidence_score, effective_date, content_hash)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            doc.get("source_id","UNKNOWN"),
            doc.get("source_type","lcd"),
            doc.get("title","Untitled"),
            doc.get("document_type","prior_auth_criteria"),
            doc.get("payer_code","CMS"),
            doc.get("source_url",""),
            content,
            doc.get("indication_text",""),
            doc.get("coding_text",""),
            json.dumps(doc.get("cpt_codes") or []),
            json.dumps(doc.get("icd10_codes") or []),
            json.dumps(doc.get("hcpcs_codes") or []),
            json.dumps(doc.get("specialties") or []),
            doc.get("confidence_score", 0.85),
            doc.get("effective_date","2024-01-01"),
            h,
        ))
        return conn.total_changes > 0
    except sqlite3.Error as e:
        logger.warning(f"Insert error for {doc.get('source_id')}: {e}")
        return False


def insert_hipaa(conn: sqlite3.Connection, doc: dict) -> bool:
    content = doc.get("content_text") or ""
    h = compute_hash(content)
    try:
        conn.execute("""
            INSERT OR IGNORE INTO hipaa_corpus
            (source_id, title, section, category, content_text, summary_text, effective_date, content_hash)
            VALUES (?,?,?,?,?,?,?,?)
        """, (
            doc.get("source_id","HIPAA-UNKNOWN"),
            doc.get("title","HIPAA Document"),
            doc.get("section",""),
            doc.get("category","general"),
            content,
            doc.get("summary_text",""),
            doc.get("effective_date","2024-01-01"),
            h,
        ))
        return conn.total_changes > 0
    except sqlite3.Error as e:
        logger.warning(f"HIPAA insert error: {e}")
        return False


def rebuild_fts(conn: sqlite3.Connection) -> None:
    """Rebuild both FTS indexes from scratch."""
    logger.info("Rebuilding FTS indexes...")
    try:
        conn.execute("INSERT INTO documents_fts(documents_fts) VALUES('rebuild')")
        logger.info("documents_fts rebuilt")
    except sqlite3.Error as e:
        logger.warning(f"documents_fts rebuild error: {e}")
    try:
        conn.execute("INSERT INTO hipaa_fts(hipaa_fts) VALUES('rebuild')")
        logger.info("hipaa_fts rebuilt")
    except sqlite3.Error as e:
        logger.warning(f"hipaa_fts rebuild error (may not exist yet): {e}")
    conn.commit()


def ensure_fts_populated(conn: sqlite3.Connection) -> None:
    """Backfill FTS index if it has fewer rows than the documents table."""
    try:
        doc_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        fts_count = conn.execute("SELECT COUNT(*) FROM documents_fts").fetchone()[0]
        if fts_count < doc_count:
            logger.info(f"FTS index behind ({fts_count} vs {doc_count} docs) — rebuilding")
            rebuild_fts(conn)
    except sqlite3.Error as e:
        logger.warning(f"FTS check failed: {e}")


# ── CMS API scraper ───────────────────────────────────────────

def ingest_cms_json(conn: sqlite3.Connection, filepath: str) -> int:
    inserted = 0
    with open(filepath, encoding="utf-8") as f:
        data = json.load(f)
    items = data if isinstance(data, list) else (data.get("items") or data.get("results") or [data])
    for item in items:
        doc_type = "ncd" if (item.get("ncdId") or "ncd" in str(item.get("id","")).lower()) else "lcd"
        doc = _parse_cms_api_item(item, doc_type)
        if doc and insert_document(conn, doc):
            inserted += 1
    conn.commit()
    logger.info(f"JSON ingest: {inserted} new documents from {filepath}")
    return inserted


# ── CSV importer ──────────────────────────────────────────────

def ingest_cms_csv(conn: sqlite3.Connection, filepath: str) -> int:
    inserted = 0
    with open(filepath, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            # Auto-detect LCD vs NCD
            doc_type = "ncd" if any(k for k in row if "ncd" in k.lower()) else "lcd"
            source_id = (row.get("LCD ID") or row.get("NCD ID") or row.get("id") or
                         row.get("source_id") or row.get("PolicyID",""))
            if not source_id:
                continue
            title = row.get("Title") or row.get("PolicyName") or row.get("title","")
            content = (row.get("Content") or row.get("PolicyText") or
                       row.get("IndicationsAndLimitations") or row.get("content",""))
            if not content:
                content = title
            icd_raw = row.get("ICD10Codes") or row.get("DiagnosisCodes") or ""
            cpt_raw = row.get("CPTCodes") or row.get("ProcedureCodes") or ""
            icd_codes = [c.strip() for c in re.split(r"[;,|]", icd_raw) if c.strip()] if icd_raw else []
            cpt_codes = [c.strip() for c in re.split(r"[;,|]", cpt_raw) if c.strip()] if cpt_raw else []
            doc = {
                "source_id": source_id,
                "source_type": doc_type,
                "title": title,
                "document_type": doc_type,
                "payer_code": row.get("Payer","CMS").upper(),
                "source_url": row.get("URL") or row.get("SourceURL",""),
                "content_text": content,
                "indication_text": row.get("Indications",""),
                "coding_text": row.get("CodingGuidance",""),
                "icd10_codes": icd_codes,
                "cpt_codes": cpt_codes,
                "hcpcs_codes": [],
                "specialties": [],
                "confidence_score": float(row.get("confidence_score",0.85)),
                "effective_date": row.get("EffectiveDate","2024-01-01"),
            }
            if insert_document(conn, doc):
                inserted += 1
    conn.commit()
    logger.info(f"CSV ingest: {inserted} new documents from {filepath}")
    return inserted


# ── XML importer ──────────────────────────────────────────────

def ingest_cms_xml(conn: sqlite3.Connection, filepath: str) -> int:
    inserted = 0
    tree = ET.parse(filepath)
    root = tree.getroot()
    # Strip namespace if present
    ns_pattern = re.compile(r'\{[^}]+\}')

    def tag(el):
        return ns_pattern.sub('', el.tag).lower()

    def find_text(el, *tags):
        for t in tags:
            child = el.find(".//" + t)
            if child is not None and child.text:
                return child.text.strip()
        return ""

    policies = [root] if tag(root) not in ("policies","lcds","ncds","root") else list(root)
    for policy in policies:
        source_id = (find_text(policy,"lcdId","ncdId","id","sourceId") or
                     policy.get("id",""))
        if not source_id:
            continue
        doc_type = "ncd" if "ncd" in tag(policy) else "lcd"
        content_parts = []
        for field in ("indicationsAndLimitations","coverageText","content","description","body"):
            val = find_text(policy, field)
            if val:
                content_parts.append(val)
                break
        icd_codes = [el.text.strip() for el in policy.findall(".//icdCode")
                     if el.text and el.text.strip()]
        cpt_codes = [el.text.strip() for el in policy.findall(".//cptCode")
                     if el.text and el.text.strip()]
        doc = {
            "source_id": source_id,
            "source_type": doc_type,
            "title": find_text(policy,"title","name","policyTitle"),
            "document_type": doc_type,
            "payer_code": "CMS",
            "source_url": find_text(policy,"url","sourceUrl"),
            "content_text": "\n\n".join(content_parts) or find_text(policy,"title"),
            "indication_text": find_text(policy,"indications","coveredIndications"),
            "coding_text": find_text(policy,"codingGuidance","codes"),
            "icd10_codes": icd_codes,
            "cpt_codes": cpt_codes,
            "hcpcs_codes": [],
            "specialties": [],
            "confidence_score": 0.88,
            "effective_date": find_text(policy,"effectiveDate","revisionDate") or "2024-01-01",
        }
        if insert_document(conn, doc):
            inserted += 1
    conn.commit()
    logger.info(f"XML ingest: {inserted} new documents from {filepath}")
    return inserted


# ── Payer policy importer ─────────────────────────────────────

def ingest_payer_policy_file(conn: sqlite3.Connection, filepath: str,
                              payer_code: str, document_type: str = "payer_policy") -> int:
    path = Path(filepath)
    inserted = 0
    suffix = path.suffix.lower()

    if suffix in (".txt", ".md"):
        content = path.read_text(encoding="utf-8", errors="replace")
        # Use first non-empty line as title
        title = next((l.strip().lstrip("#").strip() for l in content.splitlines() if l.strip()), path.stem)
        source_id = f"{payer_code}-{path.stem[:40]}"
        doc = {
            "source_id": source_id, "source_type": "payer_policy",
            "title": title, "document_type": document_type,
            "payer_code": payer_code.upper(),
            "content_text": content,
            "confidence_score": 0.82, "effective_date": "2024-01-01",
        }
        if insert_document(conn, doc):
            inserted += 1

    elif suffix == ".json":
        with open(filepath, encoding="utf-8") as f:
            data = json.load(f)
        items = data if isinstance(data, list) else [data]
        for item in items:
            item.setdefault("payer_code", payer_code.upper())
            item.setdefault("document_type", document_type)
            item.setdefault("source_type", "payer_policy")
            if insert_document(conn, item):
                inserted += 1

    elif suffix == ".csv":
        with open(filepath, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                source_id = row.get("source_id") or row.get("PolicyID") or row.get("id","")
                if not source_id:
                    continue
                doc = {
                    "source_id": source_id,
                    "source_type": "payer_policy",
                    "title": row.get("title") or row.get("Title",""),
                    "document_type": document_type,
                    "payer_code": payer_code.upper(),
                    "content_text": row.get("content") or row.get("Content",""),
                    "indication_text": row.get("indication_text",""),
                    "coding_text": row.get("coding_text",""),
                    "icd10_codes": [c.strip() for c in str(row.get("icd10_codes","")).split(",") if c.strip()],
                    "cpt_codes": [c.strip() for c in str(row.get("cpt_codes","")).split(",") if c.strip()],
                    "confidence_score": 0.82, "effective_date": "2024-01-01",
                }
                if insert_document(conn, doc):
                    inserted += 1

    conn.commit()
    logger.info(f"Payer policy ingest ({payer_code}): {inserted} new documents from {filepath}")
    return inserted


# ── HIPAA document importer ───────────────────────────────────

HIPAA_SEED = [
    {
        "source_id": "HIPAA-PRIVACY-164.502",
        "title": "HIPAA Privacy Rule — Uses and Disclosures of PHI (45 CFR §164.502)",
        "section": "45 CFR §164.502",
        "category": "privacy_rule",
        "effective_date": "2013-03-26",
        "summary_text": "Covered entities may use or disclose PHI only as permitted or required by the Privacy Rule. Permitted uses include treatment, payment, and healthcare operations (TPO) without patient authorization.",
        "content_text": """45 CFR §164.502 — Uses and Disclosures of Protected Health Information

General Rules:
A covered entity may not use or disclose PHI except as permitted or required by this subpart.

Permitted Without Authorization (TPO):
1. Treatment: providing, coordinating, or managing health care
2. Payment: obtaining reimbursement, determining coverage, billing and collections
3. Healthcare Operations: quality assessment, competency assurance, business management

Minimum Necessary Standard:
- When using or disclosing PHI, make reasonable efforts to use/disclose only the minimum necessary
- Does not apply to disclosures to the individual, for treatment, pursuant to an authorization, or required by law

De-identification:
PHI is de-identified (and not subject to the Privacy Rule) when either:
- Expert Determination Method: qualified statistical/scientific expert certifies very small risk of identification
- Safe Harbor Method: 18 specific identifiers removed (name, address, dates except year, phone, fax, email, SSN, MRN, health plan numbers, account numbers, certificate/license numbers, URLs, IP addresses, device identifiers, biometric identifiers, full-face photos, any unique code)

Business Associate Agreements (BAA):
Required when disclosing PHI to business associates. BAA must specify:
- Permitted uses/disclosures of PHI
- Safeguards required
- Reporting of breaches and violations
- Return or destruction of PHI at contract termination""",
    },
    {
        "source_id": "HIPAA-SECURITY-164.312",
        "title": "HIPAA Security Rule — Technical Safeguards (45 CFR §164.312)",
        "section": "45 CFR §164.312",
        "category": "security_rule",
        "effective_date": "2013-03-26",
        "summary_text": "Covered entities must implement technical policies and procedures to allow access only to authorized persons and software programs. Includes access controls, audit controls, integrity controls, and transmission security.",
        "content_text": """45 CFR §164.312 — Technical Safeguards

Access Controls (Required):
- Unique user identification: assign each user a unique ID for tracking
- Emergency access procedure: obtain necessary ePHI during emergency
- Automatic logoff: addressable — terminate session after inactivity
- Encryption and decryption: addressable — mechanism to encrypt/decrypt ePHI

Audit Controls (Required):
- Hardware, software, and procedural mechanisms to record/examine activity in systems containing ePHI

Integrity Controls:
- Authenticate ePHI: addressable — corroborate that ePHI has not been altered or destroyed improperly
- Electronic mechanisms to confirm ePHI not altered or destroyed without authorization

Person/Entity Authentication (Required):
- Verify that persons/entities seeking access to ePHI are who they claim to be

Transmission Security (Required):
- Guard against unauthorized access to ePHI transmitted over electronic communications networks
- Encryption: addressable — encrypt ePHI when deemed appropriate

Risk Analysis (Required under §164.308):
- Conduct accurate and thorough assessment of potential risks to ePHI confidentiality, integrity, availability
- Implement security measures to reduce risks to a reasonable and appropriate level""",
    },
    {
        "source_id": "HIPAA-BREACH-164.400",
        "title": "HIPAA Breach Notification Rule (45 CFR §164.400–414)",
        "section": "45 CFR §164.400-414",
        "category": "breach_notification",
        "effective_date": "2013-03-26",
        "summary_text": "Covered entities must notify affected individuals, HHS, and sometimes media of breaches of unsecured PHI. 60-day notification deadline for individuals; HHS notification varies by breach size.",
        "content_text": """45 CFR §164.400-414 — Breach Notification Rule

Definition of Breach:
Impermissible acquisition, access, use, or disclosure of PHI that compromises security or privacy of PHI.

Exceptions to Breach Definition:
1. Unintentional acquisition by workforce member acting in good faith within scope
2. Inadvertent disclosure between authorized persons at covered entity
3. Unauthorized disclosure where covered entity believes unauthorized person could not retain PHI

Presumption:
Every impermissible use/disclosure is presumed a breach UNLESS low probability PHI was compromised (4-factor risk assessment):
1. Nature and extent of PHI involved (identifiers, sensitivity)
2. Who used/received PHI
3. Was PHI actually acquired/viewed
4. Extent to which risk has been mitigated

Notification Deadlines:
- To individuals: without unreasonable delay, no later than 60 calendar days after discovery
- To HHS (large breach ≥500 individuals): same 60-day timeline
- To HHS (small breach <500 individuals): annual log submitted by 60 days after end of calendar year
- To media (breaches ≥500 in state/jurisdiction): same 60-day timeline

Content of Notification:
- Description of what happened (approximate date of breach)
- Types of PHI involved
- Steps individuals should take to protect themselves
- Description of covered entity investigation and mitigation steps
- Contact information

Business Associate Obligations:
Must notify covered entity without unreasonable delay and within 60 days of discovering a breach.""",
    },
    {
        "source_id": "HIPAA-MINIMUM-NECESSARY",
        "title": "HIPAA Minimum Necessary Standard — Billing and Prior Authorization",
        "section": "45 CFR §164.514(d)",
        "category": "privacy_rule",
        "effective_date": "2013-03-26",
        "summary_text": "For billing and prior authorization, only the PHI required to obtain reimbursement or authorization may be disclosed. Clinical notes beyond what the payer requires are NOT minimum necessary.",
        "content_text": """Minimum Necessary Standard — Application to Revenue Cycle Management

For Payment Purposes (including Prior Authorization):
- Covered entities must limit PHI disclosed to what is reasonably necessary for payment
- Diagnosis codes (ICD-10), procedure codes (CPT/HCPCS), dates of service, provider NPI, and plan member ID are generally minimum necessary for claims submission
- Full clinical notes, psychotherapy notes, and sensitive PHI categories should NOT be submitted unless specifically required by the payer

Prior Authorization Submissions:
- Submit only the clinical documentation the payer specifies in their criteria
- Do not include full medical records if treatment notes summary suffices
- Psychotherapy notes require separate, specific authorization (§164.508)
- HIV/AIDS, substance use disorder (42 CFR Part 2), and reproductive health records require heightened protections

Sensitive PHI Categories Requiring Extra Protection:
1. Mental health/behavioral health records
2. HIV/AIDS status
3. Substance use disorder records (42 CFR Part 2 applies independently)
4. Reproductive health (state laws may be stricter post-Dobbs)
5. Genetic information (GINA applies separately)

Business Associate Agreements for Clearinghouses:
- Billing clearinghouses (Availity, Change Healthcare, Waystar) must have BAA
- Include minimum necessary provisions in the BAA
- Clearinghouse breach reporting obligations flow back to covered entity

Workforce Training Requirements:
- All staff with access to PHI must be trained on minimum necessary
- Training documentation required
- Sanctions policy required for violations""",
    },
]


def ingest_hipaa_document(conn: sqlite3.Connection, filepath: str) -> int:
    path = Path(filepath)
    content = path.read_text(encoding="utf-8", errors="replace")
    lines = content.splitlines()
    title = next((l.strip().lstrip("#").strip() for l in lines if l.strip()), path.stem)
    source_id = f"HIPAA-{path.stem[:40].upper().replace(' ','-')}"
    doc = {
        "source_id": source_id,
        "title": title,
        "section": "",
        "category": "general",
        "content_text": content,
        "summary_text": content[:500],
        "effective_date": "2024-01-01",
    }
    inserted = 1 if insert_hipaa(conn, doc) else 0
    conn.commit()
    logger.info(f"HIPAA doc ingest: {inserted} new document from {filepath}")
    return inserted


def _ingest_hipaa_seed(conn: sqlite3.Connection) -> int:
    inserted = 0
    for doc in HIPAA_SEED:
        if insert_hipaa(conn, doc):
            inserted += 1
    conn.commit()
    logger.info(f"HIPAA seed ingest: {inserted} new documents")
    return inserted


# ── CLI ───────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="CodeMed Group Data Ingestion Pipeline")
    parser.add_argument("--type", required=True,
                        choices=["json","csv","xml","payer","hipaa","rebuild-fts","seed-hipaa"],
                        help="Ingest type")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Path to nexusauth.db")
    parser.add_argument("--file", help="Input file path (for json/csv/xml/payer/hipaa)")
    parser.add_argument("--payer", default="CMS", help="Payer code (for payer type)")
    args = parser.parse_args()

    conn = connect_db(args.db)
    total = 0

    if args.type == "json":
        if not args.file: parser.error("--file required for json type")
        total += ingest_cms_json(conn, args.file)
    elif args.type == "csv":
        if not args.file: parser.error("--file required for csv type")
        total += ingest_cms_csv(conn, args.file)
    elif args.type == "xml":
        if not args.file: parser.error("--file required for xml type")
        total += ingest_cms_xml(conn, args.file)
    elif args.type == "payer":
        if not args.file: parser.error("--file required for payer type")
        total += ingest_payer_policy_file(conn, args.file, args.payer)
    elif args.type == "hipaa":
        if args.file:
            total += ingest_hipaa_document(conn, args.file)
        else:
            total += _ingest_hipaa_seed(conn)
    elif args.type == "seed-hipaa":
        total += _ingest_hipaa_seed(conn)
    elif args.type == "rebuild-fts":
        rebuild_fts(conn)
        print("FTS indexes rebuilt successfully.")
        conn.close()
        return

    ensure_fts_populated(conn)
    doc_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    hipaa_count = conn.execute("SELECT COUNT(*) FROM hipaa_corpus").fetchone()[0]
    conn.close()

    print(f"\n✅ Ingest complete: {total} new documents inserted")
    print(f"   Total documents: {doc_count}")
    print(f"   HIPAA corpus: {hipaa_count}")


if __name__ == "__main__":
    main()
