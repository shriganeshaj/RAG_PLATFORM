"""Build the synthetic evaluation corpus (fictional company "Kestrel Analytics").

Why synthetic: the real documents on this deployment (an AI syllabus and an AI
interview guide) cannot exercise the cases a production RAG system actually
fails on -- a numeric table with units, two versions of one policy that
disagree, a fact that lives in a different document from the question's subject,
an exact identifier, a question the corpus simply cannot answer. Here the gold
facts are known BY CONSTRUCTION: every fact is written into a document by this
script, and `benchmarks/quality/quality_benchmark.json` points at them with
anchor strings that `tests/test_quality_benchmark.py` re-verifies against the
generated text on every run.

Everything about "Kestrel Analytics" is invented; none of it can be in a
model's training data, so a correct answer can only come from retrieval.

    python scripts/build_quality_corpus.py            # writes benchmarks/quality/corpus/
    python scripts/build_quality_corpus.py --check    # fail if the files on disk are stale

Output is deterministic (fixed content, no timestamps in the text), so the
committed files and a fresh build agree.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

CORPUS_DIR = BACKEND / "benchmarks" / "quality" / "corpus"


# ---------------------------------------------------------------------------
# Content. Each document is a list of blocks:
#   ("h1"|"h2", text) | ("p", text) | ("bullets", [..]) | ("numbered", [..])
#   | ("table", caption, header_row, [rows])
# ---------------------------------------------------------------------------

DOCS: dict[str, dict] = {
    "kestrel_refund_policy_v1.docx": {
        "title": "Kestrel Analytics Refund Policy - Version 1.0",
        "blocks": [
            ("h1", "Kestrel Analytics Refund Policy - Version 1.0"),
            ("p", "Policy code: POL-RF-2023-07. Effective date: 1 January 2023. Owner: Customer Finance."),
            ("h2", "1. Scope"),
            ("p", "This policy applies to every paid subscription purchased through the Kestrel web console."),
            ("h2", "2. Refund window"),
            ("p", "Customers may request a refund within 14 days of the initial purchase date. "
                  "Enterprise contracts are governed by their order form and may allow up to 30 days."),
            ("h2", "3. Processing fee"),
            ("p", "A processing fee of 2.5% is deducted from every approved refund."),
            ("h2", "4. How to request a refund"),
            ("numbered", [
                "Email refunds@kestrel-analytics.example with the invoice number and the reason for the request.",
                "Customer Finance replies within 2 business days to confirm the request is eligible.",
                "On approval, the refund is issued to the original payment method.",
            ]),
            ("h2", "5. Non-refundable items"),
            ("bullets", [
                "Add-on credits",
                "Custom integrations",
                "Usage-based overage charges",
            ]),
            ("h2", "6. Processing time"),
            ("p", "Approved refunds are issued within 10 business days."),
        ],
    },
    "kestrel_refund_policy_v2.docx": {
        "title": "Kestrel Analytics Refund Policy - Version 2.0",
        "blocks": [
            ("h1", "Kestrel Analytics Refund Policy - Version 2.0"),
            ("p", "Policy code: POL-RF-2024-03. Effective date: 1 March 2024. Owner: Customer Finance. "
                  "This version supersedes POL-RF-2023-07 (Version 1.0)."),
            ("h2", "1. Scope"),
            ("p", "This policy applies to every paid subscription purchased through the Kestrel web console."),
            ("h2", "2. Refund window"),
            ("p", "Customers may request a refund within 30 days of the initial purchase date on any plan. "
                  "Enterprise contracts allow up to 45 days."),
            ("h2", "3. Processing fee"),
            ("p", "The processing fee has been waived. No fee is deducted from approved refunds."),
            ("h2", "4. How to request a refund"),
            ("numbered", [
                "Open a refund request in the support portal at support.kestrel-analytics.example/refunds.",
                "Select the invoice and give the reason for the request.",
                "Customer Finance reviews the request within 1 business day.",
                "On approval, the refund is issued to the original payment method.",
            ]),
            ("h2", "5. Non-refundable items"),
            ("bullets", [
                "Add-on credits",
                "Custom integrations",
            ]),
            ("p", "Usage-based overage charges are refundable when disputed within 30 days of the invoice date."),
            ("h2", "6. Processing time"),
            ("p", "Approved refunds are issued within 7 business days."),
        ],
    },
    "kestrel_pricing_2024.docx": {
        "title": "Kestrel Analytics Pricing and Plan Limits (2024)",
        "blocks": [
            ("h1", "Kestrel Analytics Pricing and Plan Limits (2024)"),
            ("p", "This sheet lists the 2024 list prices and the limits included in each self-serve plan. "
                  "All prices are in US dollars (USD) per month, billed monthly, unless stated otherwise."),
            ("table", "Table 1: Plan limits and pricing",
             ["Plan", "Monthly price (USD)", "Included seats", "API calls per month (millions)",
              "Storage (GB)", "Support response SLA (hours)"],
             [
                 ["Starter", "49", "3", "0.5", "100", "48"],
                 ["Team", "199", "10", "5", "500", "12"],
                 ["Business", "599", "40", "50", "2,000", "4"],
                 ["Enterprise", "Custom", "Unlimited", "Custom", "Custom", "1"],
             ]),
            ("h2", "Billing notes"),
            ("bullets", [
                "Annual billing: 15% is deducted from the monthly price when a plan is billed annually.",
                "Overage: API calls above the plan allowance are billed at 0.40 USD per additional million calls.",
                "The Enterprise plan is priced by order form.",
            ]),
            ("table", "Table 2: Add-ons",
             ["Add-on", "Price (USD)", "Billing unit"],
             [
                 ["Extra seat", "12", "per seat per month"],
                 ["Extra storage", "0.10", "per GB per month"],
                 ["Priority support", "250", "flat per month"],
             ]),
        ],
    },
    "kestrel_security_whitepaper.pdf": {
        "title": "Kestrel Analytics Security and Data Handling Whitepaper",
        "blocks": [
            ("h1", "Kestrel Analytics Security and Data Handling Whitepaper"),
            ("p", "Document ID: SEC-WP-2024-02. Audience: customer security reviewers."),
            ("h2", "1. Encryption"),
            ("p", "Customer data is encrypted at rest with AES-256 and in transit with TLS 1.3."),
            ("h2", "2. Data residency"),
            ("p", "Customer data can be pinned to one of three regions: eu-central (Frankfurt), "
                  "us-east (Virginia) and ap-south (Mumbai). Data never leaves the selected region."),
            ("h2", "3. Retention"),
            ("p", "Audit logs are retained for 400 days. After a contract ends, customer data is deleted "
                  "within 60 days."),
            ("h2", "4. Assurance"),
            ("p", "Kestrel holds a SOC 2 Type II report, renewed annually, and commissions independent "
                  "penetration tests twice a year."),
            ("h2", "5. Incident notification"),
            ("p", "Affected customers are notified of a confirmed security incident within 72 hours."),
            ("table", "Table 3: Incident severity targets",
             ["Severity", "Definition", "Initial response (min)", "Update cadence (min)"],
             [
                 ["Sev1", "Full outage or confirmed data exposure", "15", "30"],
                 ["Sev2", "Major feature degraded", "60", "120"],
                 ["Sev3", "Minor defect with a workaround", "480", "1440"],
             ]),
        ],
    },
    "kestrel_incident_runbook.pdf": {
        "title": "Runbook RUNBOOK-SEC-114: Suspected API Key Leak",
        "blocks": [
            ("h1", "Runbook RUNBOOK-SEC-114: Suspected API Key Leak"),
            ("p", "Use this runbook when a customer API key may have been exposed, for example in a public "
                  "repository."),
            ("h2", "Procedure"),
            ("numbered", [
                "Confirm the leak by checking the audit log for an event of type KEY_EXPOSED.",
                "Page the psec-oncall pager group.",
                "Revoke the key in the console under Settings > API Keys > Revoke, or run "
                "kestrelctl keys revoke --id KEY_ID.",
                "Issue a replacement key with a 90-day expiry.",
                "Search the audit log for requests made with the old key after the exposure time.",
                "Notify the customer within 72 hours of confirming the leak.",
                "File a postmortem within 5 business days.",
            ]),
            ("h2", "Error codes seen during rotation"),
            ("table", "Table 4: API error codes",
             ["Code", "Meaning", "Action"],
             [
                 ["ERR_KQ_4031", "Key revoked or expired", "Issue a replacement key"],
                 ["ERR_KQ_4290", "Rate limit exceeded", "Retry after the Retry-After header"],
                 ["ERR_KQ_5003", "Upstream ingestion timeout", "Retry with exponential backoff"],
             ]),
        ],
    },
    "kestrel_org_directory.docx": {
        "title": "Kestrel Analytics Organisation Directory",
        "blocks": [
            ("h1", "Kestrel Analytics Organisation Directory"),
            ("p", "The Platform Security team operates the psec-oncall pager group and owns key rotation."),
            ("table", "Table 5: Teams",
             ["Team", "Lead", "Location", "Headcount"],
             [
                 ["Platform Security", "Mira Okonkwo", "Pune", "14"],
                 ["Customer Finance", "Daniel Reyes", "Lisbon", "9"],
                 ["Developer Experience", "Aiko Tanaka", "Remote", "11"],
                 ["Data Platform", "Samuel Adeyemi", "Berlin", "22"],
             ]),
            ("p", "The Customer Finance team owns every refund policy and answers refund escalations."),
        ],
    },
    "quillon_stream_datasheet.pdf": {
        "title": "Quillon Stream Datasheet",
        "blocks": [
            ("h1", "Quillon Stream Datasheet"),
            ("p", "Quillon Stream is Kestrel's real-time event pipeline."),
            ("bullets", [
                "Maximum throughput: 120,000 events per second.",
                "p99 latency: 45 milliseconds.",
                "Delivery guarantee: at-least-once.",
                "Supported regions: eu-central and us-east.",
                "Price: 0.18 USD per million events.",
                "Event retention: 7 days.",
            ]),
        ],
    },
    "vessel_batch_datasheet.pdf": {
        "title": "Vessel Batch Datasheet",
        "blocks": [
            ("h1", "Vessel Batch Datasheet"),
            ("p", "Vessel Batch is Kestrel's scheduled bulk-processing product."),
            ("bullets", [
                "Maximum throughput: 2.4 million records per hour.",
                "Job latency: up to 15 minutes from submission to completion.",
                "Delivery guarantee: exactly-once.",
                "Supported regions: us-east and ap-south.",
                "Price: 0.05 USD per GB processed.",
                "Output retention: 30 days.",
            ]),
        ],
    },
    "harbor_sync_datasheet.pdf": {
        "title": "Harbor Sync Datasheet",
        "blocks": [
            ("h1", "Harbor Sync Datasheet"),
            ("p", "Harbor Sync is Kestrel's connector service for copying data between systems."),
            ("bullets", [
                "Maximum throughput: 20,000 rows per second.",
                "Replication lag: 2 seconds.",
                "Delivery guarantee: at-least-once.",
                "Supported regions: eu-central, us-east and ap-south.",
                "Price: 0.30 USD per million rows.",
            ]),
        ],
    },
}


# ---------------------------------------------------------------------------
# Distractors. A retrieval benchmark over ~10 documents is a benchmark of
# nothing: every chunk fits in the candidate pool. These documents exist to be
# CONFUSED with the gold ones -- sibling products with the same datasheet
# schema, similar-sounding policies, look-alike error codes, an older pricing
# sheet. None of them states anything a benchmark question asks for; the
# questions name Quillon / Vessel / Harbor, the 2024 sheet, the refund policy.
# Deterministic: a fixed seed, no clock.
# ---------------------------------------------------------------------------

def _distractors() -> dict[str, dict]:
    import random

    rng = random.Random(20241013)
    out: dict[str, dict] = {}

    regions = ["eu-central", "us-east", "ap-south", "eu-west", "us-west", "ap-northeast"]
    products = [
        ("Falcon Cache", "in-memory cache"), ("Merlin Auth", "identity service"),
        ("Osprey Queue", "message queue"), ("Heron Search", "search index"),
        ("Plover Metrics", "metrics store"), ("Swift Edge", "edge gateway"),
        ("Lark Notebook", "notebook service"), ("Tern Vault", "secrets vault"),
        ("Wren Forms", "form builder"), ("Egret Mailer", "email relay"),
        ("Kite Scheduler", "job scheduler"), ("Ibis Ledger", "audit ledger"),
    ]
    for name, what in products:
        rs = rng.sample(regions, rng.choice([1, 2, 3]))
        guarantee = rng.choice(["at-least-once", "at-most-once", "exactly-once", "best-effort"])
        out[f"{name.lower().replace(' ', '_')}_datasheet.pdf"] = {
            "title": f"{name} Datasheet",
            "blocks": [
                ("h1", f"{name} Datasheet"),
                ("p", f"{name} is Kestrel's {what}."),
                ("bullets", [
                    f"Maximum throughput: {rng.randrange(2, 90) * 1000:,} operations per second.",
                    f"p99 latency: {rng.randrange(3, 400)} milliseconds.",
                    f"Delivery guarantee: {guarantee}.",
                    f"Supported regions: {', '.join(rs)}.",
                    f"Price: {rng.randrange(4, 60) / 100:.2f} USD per million operations.",
                    f"Data retention: {rng.choice([3, 5, 14, 21, 45, 90])} days.",
                ]),
            ],
        }

    # Policies that talk about 14 / 30 day windows, fees and owners in other contexts.
    policies = [
        ("expense_reimbursement_policy_v1.docx", "Expense Reimbursement Policy - Version 1.0", "EXP-2022-04",
         "Employees may submit travel expenses within 14 days of the trip. A 2% handling fee applies to late claims.",
         "Reimbursements are paid within 12 business days."),
        ("expense_reimbursement_policy_v2.docx", "Expense Reimbursement Policy - Version 2.0", "EXP-2024-01",
         "Employees may submit travel expenses within 30 days of the trip. Late claims no longer carry a fee.",
         "Reimbursements are paid within 5 business days."),
        ("equipment_return_policy.docx", "Equipment Return Policy", "HR-EQ-2023-11",
         "Laptops and accessories must be returned within 14 days of the last working day.",
         "Unreturned equipment is invoiced at the book value."),
        ("reseller_credit_policy.docx", "Reseller Credit Policy", "PRT-CR-2023-02",
         "Resellers may request account credits within 21 days of a disputed invoice.",
         "Credits are applied to the next invoice and are never paid out in cash."),
        ("annual_leave_policy.docx", "Annual Leave Policy", "HR-LV-2024-02",
         "Full-time employees accrue 24 days of paid leave per year. Unused leave carries over for 60 days.",
         "Leave requests need manager approval at least 14 days ahead for periods longer than a week."),
        ("vendor_payment_policy.docx", "Vendor Payment Policy", "FIN-VP-2023-09",
         "Approved vendor invoices are paid within 30 days of receipt. Early payment discounts are not offered.",
         "Disputed invoices are escalated to Accounts Payable within 7 business days."),
        ("incident_communication_guidelines.docx", "Incident Communication Guidelines", "COM-IC-2024-05",
         "Status page updates are posted by the incident commander. Internal channels are updated every 15 minutes during Sev1.",
         "Customer-facing wording is approved by Communications before publication."),
        ("data_classification_standard.docx", "Data Classification Standard", "SEC-DC-2023-06",
         "Data is classified as Public, Internal, Confidential or Restricted. Restricted data requires encryption with AES-128 or stronger in lab environments.",
         "Classification reviews happen once a year."),
    ]
    for fname, title, code, p1, p2 in policies:
        out[fname] = {
            "title": title,
            "blocks": [("h1", title), ("p", f"Policy code: {code}. Owner: Operations."),
                       ("h2", "1. Rules"), ("p", p1), ("h2", "2. Processing"), ("p", p2)],
        }

    # Look-alike error codes: ERR_GW_* shares numeric suffixes with the gold ERR_KQ_* codes.
    gw = [("ERR_GW_4031", "Gateway token malformed", "Reissue the gateway token"),
          ("ERR_GW_4290", "Gateway burst limit hit", "Back off for 60 seconds"),
          ("ERR_GW_5003", "Gateway upstream refused connection", "Check the upstream health page"),
          ("ERR_GW_4013", "Gateway route not found", "Verify the route table"),
          ("ERR_GW_4301", "Gateway TLS version unsupported", "Upgrade the client TLS stack"),
          ("ERR_KQ_4013", "Partition key missing", "Supply a partition key"),
          ("ERR_KQ_4301", "Payload too large", "Split the payload"),
          ("ERR_KQ_4093", "Schema mismatch", "Re-register the schema"),
          ("ERR_KQ_5030", "Consumer group rebalancing", "Retry after the rebalance"),
          ("ERR_KQ_5300", "Checkpoint store unavailable", "Retry with exponential jitter")]
    out["legacy_gateway_error_catalog.pdf"] = {
        "title": "Legacy Gateway and Stream Error Catalog",
        "blocks": [("h1", "Legacy Gateway and Stream Error Catalog"),
                   ("p", "Codes emitted by the legacy gateway and by the stream partition layer."),
                   ("table", "Table 6: Legacy error codes", ["Code", "Meaning", "Action"], [list(r) for r in gw])],
    }

    # Release notes: lots of "Version 2.0" and dates, none of it about refunds.
    out["kestrel_release_notes_2024.docx"] = {
        "title": "Kestrel Platform Release Notes 2024",
        "blocks": [
            ("h1", "Kestrel Platform Release Notes 2024"),
            ("h2", "Version 2.0 - 12 February 2024"),
            ("bullets", ["Quillon Stream 2.0 adds a second delivery worker pool.",
                         "The console gains a dark theme.", "API keys now show their last-used time."]),
            ("h2", "Version 2.1 - 9 April 2024"),
            ("bullets", ["Harbor Sync supports incremental snapshots.",
                         "The audit log viewer can export CSV.", "Deprecated the v1 webhook signature."]),
            ("h2", "Version 2.2 - 18 June 2024"),
            ("bullets", ["Vessel Batch jobs can be scheduled with cron expressions.",
                         "Added a billing usage page.", "Fixed a pagination bug in the invoice list."]),
        ],
    }

    # An older pricing sheet: same schema, DIFFERENT numbers. Version discrimination.
    out["kestrel_pricing_2023.docx"] = {
        "title": "Kestrel Analytics Pricing and Plan Limits (2023)",
        "blocks": [
            ("h1", "Kestrel Analytics Pricing and Plan Limits (2023)"),
            ("p", "This sheet lists the 2023 list prices and the limits included in each self-serve plan. "
                  "All prices are in US dollars (USD) per month, billed monthly, unless stated otherwise."),
            ("table", "Table 1: Plan limits and pricing (2023)",
             ["Plan", "Monthly price (USD)", "Included seats", "API calls per month (millions)",
              "Storage (GB)", "Support response SLA (hours)"],
             [["Starter", "39", "2", "0.25", "50", "72"], ["Team", "169", "8", "2", "250", "24"],
              ["Business", "549", "25", "20", "1,000", "8"],
              ["Enterprise", "Custom", "Unlimited", "Custom", "Custom", "2"]]),
            ("h2", "Billing notes"),
            ("bullets", ["Annual billing: 10% is deducted from the monthly price when a plan is billed annually.",
                         "Overage: API calls above the plan allowance are billed at 0.55 USD per additional million calls."]),
        ],
    }
    return out


DOCS.update(_distractors())


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------

def _write_docx(path: Path, spec: dict) -> None:
    from docx import Document

    doc = Document()
    doc.core_properties.title = spec["title"]
    # Fixed core properties keep the .docx byte-stable across builds.
    import datetime as _dt
    fixed = _dt.datetime(2024, 1, 1)
    doc.core_properties.created = fixed
    doc.core_properties.modified = fixed
    doc.core_properties.author = "Kestrel Analytics"
    doc.core_properties.last_modified_by = "Kestrel Analytics"
    for block in spec["blocks"]:
        kind = block[0]
        if kind == "h1":
            doc.add_heading(block[1], level=1)
        elif kind == "h2":
            doc.add_heading(block[1], level=2)
        elif kind == "p":
            doc.add_paragraph(block[1])
        elif kind == "bullets":
            for item in block[1]:
                doc.add_paragraph(item, style="List Bullet")
        elif kind == "numbered":
            for item in block[1]:
                doc.add_paragraph(item, style="List Number")
        elif kind == "table":
            _, caption, header, rows = block
            doc.add_paragraph(caption)
            table = doc.add_table(rows=1 + len(rows), cols=len(header))
            table.style = "Table Grid"
            for c, text in enumerate(header):
                table.rows[0].cells[c].text = text
            for r, row in enumerate(rows, start=1):
                for c, text in enumerate(row):
                    table.rows[r].cells[c].text = text
    doc.save(str(path))


def _write_pdf(path: Path, spec: dict) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    story = []
    for block in spec["blocks"]:
        kind = block[0]
        if kind == "h1":
            story.append(Paragraph(block[1], styles["Heading1"]))
        elif kind == "h2":
            story.append(Paragraph(block[1], styles["Heading2"]))
        elif kind == "p":
            story.append(Paragraph(block[1], styles["BodyText"]))
        elif kind == "bullets":
            for item in block[1]:
                story.append(Paragraph(f"&bull; {item}", styles["BodyText"]))
        elif kind == "numbered":
            for i, item in enumerate(block[1], start=1):
                story.append(Paragraph(f"{i}. {item}", styles["BodyText"]))
        elif kind == "table":
            _, caption, header, rows = block
            story.append(Paragraph(caption, styles["BodyText"]))
            cells = [[Paragraph(f"<b>{h}</b>", styles["BodyText"]) for h in header]]
            cells += [[Paragraph(str(v), styles["BodyText"]) for v in row] for row in rows]
            table = Table(cells, repeatRows=1)
            table.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.8, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            story.append(Spacer(1, 3 * mm))
            story.append(table)
        story.append(Spacer(1, 2 * mm))
    SimpleDocTemplate(
        str(path), pagesize=A4, title=spec["title"], author="Kestrel Analytics",
        invariant=1,  # deterministic output: no creation date / random ids
    ).build(story)


def build(out_dir: Path = CORPUS_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, spec in DOCS.items():
        path = out_dir / name
        if name.endswith(".docx"):
            _write_docx(path, spec)
        else:
            _write_pdf(path, spec)
        written.append(path)
    return written


def plain_text(name: str) -> str:
    """The text a reader of `name` sees, flattened. The benchmark's anchors are
    verified against this (not against a parse of the rendered file), so the
    gold facts do not depend on any parser's behaviour."""
    spec = DOCS[name]
    parts: list[str] = [spec["title"]]
    for block in spec["blocks"]:
        kind = block[0]
        if kind in ("h1", "h2", "p"):
            parts.append(block[1])
        elif kind in ("bullets", "numbered"):
            parts.extend(block[1])
        elif kind == "table":
            _, caption, header, rows = block
            parts.append(caption)
            parts.append(" | ".join(header))
            parts.extend(" | ".join(r) for r in rows)
    return "\n".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the corpus on disk is missing")
    args = parser.parse_args()
    if args.check:
        missing = [n for n in DOCS if not (CORPUS_DIR / n).exists()]
        if missing:
            print("missing:", ", ".join(missing))
            return 1
        print(f"{len(DOCS)} corpus files present in {CORPUS_DIR}")
        return 0
    for path in build():
        print("wrote", path.relative_to(BACKEND))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
