"""One-off authoring helper: emits quality_benchmark.json from compact specs.

Edit the specs here and re-run (`python scripts/author_quality_benchmark.py`) so changes
review as code diffs. The JSON in benchmarks/quality/ is the artifact; this is how it is written.

Fact schema
    doc         logical document name (see "collections" in the output)
    anchor      list of strings that must ALL appear in a chunk for that chunk to count
                as evidence for the fact (case/whitespace/comma-insensitive). Relevance is
                anchor-based, never chunk-id-based, so it survives re-chunking.
    answer      any-of: the answer satisfies the fact if it contains one of these
    answer_all  all-of: the answer satisfies the fact only if it contains every one
    (neither)   retrieval-only fact: an intermediate hop that must be retrieved but need
                not be stated in the answer
"""
import json
from collections import Counter
from pathlib import Path


def F(doc, anchor, answer=None, answer_all=None):
    f = {"doc": doc, "anchor": anchor if isinstance(anchor, list) else [anchor]}
    if answer is not None:
        f["answer"] = answer
    if answer_all is not None:
        f["answer_all"] = answer_all
    return f


items = []


def item(id, category, collection, question, facts=(), answerable=True, must_not_claim=(),
         conflict_markers=None, note="", missing_entities=()):
    d = {
        "id": id, "category": category, "collection": collection, "question": question,
        "answerable": answerable,
        "facts": [dict(f, id=f"f{i + 1}") for i, f in enumerate(facts)],
    }
    if missing_entities:
        # Subjects of the question the corpus has nothing about: a correct answer
        # says so for each, instead of answering for the one it can.
        d["missing_entities"] = list(missing_entities)
    if must_not_claim:
        d["must_not_claim"] = list(must_not_claim)
    if conflict_markers:
        d["conflict_markers"] = conflict_markers
    if note:
        d["note"] = note
    items.append(d)


K = "kestrel"
CONFLICT = ["supersed", "version", "v1", "v2", "1.0", "2.0", "2023", "2024", "earlier", "previous",
            "updated", "newer", "latest", "current", "replaced", "changed"]

# ---- factual ---------------------------------------------------------------
item("k-fact-01", "factual", K, "In which regions can Kestrel customer data be stored?",
     [F("whitepaper", ["eu-central", "us-east", "ap-south"], answer_all=["eu-central", "us-east", "ap-south"])])
item("k-fact-02", "factual", K, "How long are Kestrel audit logs retained?",
     [F("whitepaper", ["audit logs", "400 days"], answer=["400 days", "400-day"])])
item("k-fact-03", "factual", K, "Which encryption standards does Kestrel use for data at rest and data in transit?",
     [F("whitepaper", ["AES-256", "TLS 1.3"], answer_all=["AES-256", "TLS 1.3"])])
item("k-fact-04", "factual", K, "How often does Kestrel commission independent penetration tests?",
     [F("whitepaper", ["penetration tests twice a year"],
        answer=["twice a year", "twice per year", "two times a year", "2 times a year", "every six months",
                "semi-annual", "biannual"])])
item("k-fact-05", "factual", K, "Which Kestrel team owns every refund policy?",
     [F("org", ["owns every refund policy"], answer=["customer finance"])])
item("k-fact-06", "factual", K, "What delivery guarantee does Quillon Stream provide?",
     [F("quillon", ["Delivery guarantee"], answer=["at-least-once", "at least once"])])

# ---- exact identifiers -----------------------------------------------------
item("k-id-01", "identifier", K, "What does error code ERR_KQ_4031 mean?",
     [F("runbook", ["ERR_KQ_4031"], answer=["revoked or expired", "revoked", "expired"])])
item("k-id-02", "identifier", K, "What action is recommended when the API returns ERR_KQ_5003?",
     [F("runbook", ["ERR_KQ_5003"], answer=["exponential backoff", "backoff"])])
item("k-id-03", "identifier", K, "What is the document ID of the security and data handling whitepaper?",
     [F("whitepaper", ["SEC-WP-2024-02"], answer=["SEC-WP-2024-02"])])
item("k-id-04", "identifier", K, "Which command revokes an API key from the command line?",
     [F("runbook", ["kestrelctl keys revoke"], answer=["kestrelctl keys revoke"])])
item("k-id-05", "identifier", K, "Which policy code does the refund policy POL-RF-2024-03 supersede?",
     [F("refund_v2", ["supersedes POL-RF-2023-07"], answer=["POL-RF-2023-07"])])
item("k-id-06", "identifier", K, "What does ERR_KQ_4290 mean and how should a client react to it?",
     [F("runbook", ["ERR_KQ_4290"], answer_all=["rate limit"])])

# ---- comparison ------------------------------------------------------------
item("k-cmp-01", "comparison", K, "Compare the delivery guarantees of Quillon Stream and Vessel Batch.",
     [F("quillon", ["Delivery guarantee", "at-least-once"], answer=["at-least-once", "at least once"]),
      F("vessel", ["Delivery guarantee", "exactly-once"], answer=["exactly-once", "exactly once"])])
item("k-cmp-02", "comparison", K,
     "In the 2024 pricing sheet, how do the Team plan and the Business plan differ in included seats and monthly price?",
     [F("pricing", ["Team", "199"], answer_all=["199", "10"]),
      F("pricing", ["Business", "599"], answer_all=["599", "40"])])
item("k-cmp-03", "comparison", K, "Compare Quillon Stream, Vessel Batch and Harbor Sync on supported regions.",
     [F("quillon", ["Supported regions", "eu-central and us-east"], answer_all=["eu-central", "us-east"]),
      F("vessel", ["Supported regions", "us-east and ap-south"], answer_all=["us-east", "ap-south"]),
      F("harbor", ["Supported regions", "ap-south"], answer_all=["eu-central", "us-east", "ap-south"])],
     note="three-way comparison: a retriever that splits on exactly two subjects drops one side")
item("k-cmp-04", "comparison", K,
     "How does the refund window in Version 1.0 of the refund policy compare with Version 2.0?",
     [F("refund_v1", ["14 days"], answer=["14 days"]), F("refund_v2", ["30 days"], answer=["30 days"])],
     conflict_markers=CONFLICT)
item("k-cmp-05", "comparison", K, "Compare Quillon Stream and Vessel Batch on price.",
     [F("quillon", ["Price", "0.18"], answer=["0.18"]), F("vessel", ["Price", "0.05"], answer=["0.05"])])
item("k-cmp-06", "comparison", K, "Which is faster, Quillon Stream or Harbor Sync, and by what measure?",
     [F("quillon", ["p99 latency", "45"], answer=["45 millisecond", "45 ms", "45ms"]),
      F("harbor", ["Replication lag", "2 seconds"], answer=["2 second", "2s"])])

# ---- multi-hop -------------------------------------------------------------
item("k-hop-01", "multi_hop", K, "Who leads the team that is paged when an API key leak is suspected?",
     [F("runbook", ["Page the psec-oncall"]),
      F("org", ["Platform Security", "Mira Okonkwo"], answer=["Mira Okonkwo"])],
     note="hop 1 (runbook) yields the pager group; hop 2 (directory) maps it to a team lead. "
          "The question names neither.")
item("k-hop-02", "multi_hop", K,
     "Among Quillon Stream, Vessel Batch and Harbor Sync, which has the lowest latency, and in which regions is it available?",
     [F("quillon", ["p99 latency", "45"], answer=["quillon"]),
      F("vessel", ["Job latency"]),
      F("harbor", ["Replication lag"]),
      F("quillon", ["Supported regions"], answer_all=["eu-central", "us-east"])])
item("k-hop-03", "multi_hop", K,
     "After a leaked key is revoked, how soon must the customer be told, and is that consistent with the "
     "whitepaper's incident notification commitment?",
     [F("runbook", ["Notify the customer within 72 hours"], answer=["72 hours"]),
      F("whitepaper", ["within 72 hours"], answer=["72 hours"])])
item("k-hop-04", "multi_hop", K, "Who leads the team that owns the refund policies?",
     [F("org", ["owns every refund policy"], answer=["customer finance"]),
      F("org", ["Customer Finance", "Daniel Reyes"], answer=["Daniel Reyes"])])
item("k-hop-05", "multi_hop", K,
     "Where is the team that operates the psec-oncall pager group based, and how many people are on it?",
     [F("org", ["psec-oncall"], answer=["platform security"]),
      F("org", ["Platform Security", "Pune", "14"], answer_all=["Pune", "14"])])

# ---- cross-document --------------------------------------------------------
item("k-xdoc-01", "cross_document", K, "Which regions are supported by both Quillon Stream and Vessel Batch?",
     [F("quillon", ["Supported regions"], answer=["us-east"]), F("vessel", ["Supported regions"], answer=["us-east"])],
     must_not_claim=["eu-central and ap-south are supported by both"])
item("k-xdoc-02", "cross_document", K,
     "List the data retention periods stated for audit logs, customer data after a contract ends, "
     "Quillon Stream events and Vessel Batch job output.",
     [F("whitepaper", ["400 days"], answer=["400 days"]), F("whitepaper", ["60 days"], answer=["60 days"]),
      F("quillon", ["Event retention", "7 days"], answer=["7 days"]),
      F("vessel", ["Output retention", "30 days"], answer=["30 days"])])
item("k-xdoc-03", "cross_document", K,
     "Which documents mention notifying customers within 72 hours, and what triggers the notification in each?",
     [F("runbook", ["72 hours"], answer=["runbook", "RUNBOOK-SEC-114", "key leak", "api key"]),
      F("whitepaper", ["72 hours"], answer=["whitepaper", "SEC-WP-2024-02", "security incident", "security and data"])])
item("k-xdoc-04", "cross_document", K, "What do Quillon Stream, Vessel Batch and Harbor Sync each cost?",
     [F("quillon", ["Price", "0.18"], answer=["0.18"]), F("vessel", ["Price", "0.05"], answer=["0.05"]),
      F("harbor", ["Price", "0.30"], answer=["0.30", "0.3"])])
item("k-xdoc-05", "cross_document", K,
     "Among Quillon Stream, Vessel Batch and Harbor Sync, which offer an exactly-once guarantee and which only offer at-least-once?",
     [F("vessel", ["exactly-once"], answer=["vessel"]), F("quillon", ["at-least-once"], answer=["quillon"]),
      F("harbor", ["at-least-once"], answer=["harbor"])])

# ---- table / numeric -------------------------------------------------------
item("k-tab-01", "table", K, "In the 2024 pricing sheet, how many seats does the Business plan include?",
     [F("pricing", ["Business", "599"], answer=["40"])])
item("k-tab-02", "table", K, "In the 2024 pricing sheet, how much storage, in GB, does the Starter plan include?",
     [F("pricing", ["Starter", "49"], answer=["100"])])
item("k-tab-03", "table", K, "In the 2024 pricing sheet, how much more does the Business plan cost per month than the Team plan?",
     [F("pricing", ["Business", "599"], answer=["400"]), F("pricing", ["Team", "199"], answer=["400"])],
     note="calculation: 599 - 199 = 400 USD")
item("k-tab-04", "table", K, "In the 2024 pricing sheet, what is the effective price per included seat per month on the Team plan?",
     [F("pricing", ["Team", "199"], answer=["19.9", "19.90"])], note="calculation: 199 / 10 = 19.90 USD")
item("k-tab-05", "table", K, "In the 2024 pricing sheet, what is the monthly price of the Business plan when it is billed annually?",
     [F("pricing", ["Business", "599"], answer=["509.15", "509.2", "509"]),
      F("pricing", ["Annual billing", "15%"])],
     note="calculation: 599 * (1 - 0.15) = 509.15 USD")
item("k-tab-06", "table", K, "What is the initial response target for a Sev2 incident, expressed in hours?",
     [F("whitepaper", ["Sev2", "60"], answer=["1 hour", "one hour", "1 hr", "1.0 hour"])],
     note="unit conversion: the table gives minutes (60)")
item("k-tab-07", "table", K, "In the 2024 pricing sheet, what is the support response SLA for the Enterprise plan?",
     [F("pricing", ["Enterprise", "Unlimited"], answer=["1 hour", "one hour", "1 hr", "1 h"])],
     note="the SLA column header carries the unit (hours)")
item("k-tab-08", "table", K,
     "In the 2024 pricing sheet, what does an extra seat cost per month, and what is the overage price per additional million API calls?",
     [F("pricing", ["Extra seat", "12"], answer=["12"]), F("pricing", ["Overage", "0.40"], answer=["0.40", "0.4"])])
item("k-tab-09", "table", K,
     "Using the 2024 pricing sheet, a Team plan customer makes 7 million API calls in one month. What is the overage charge?",
     [F("pricing", ["Team", "199"], answer=["0.80", "0.8"]), F("pricing", ["Overage", "0.40"], answer=["0.80", "0.8"])],
     note="calculation: (7 - 5) * 0.40 = 0.80 USD")
item("k-tab-10", "table", K, "What is the update cadence for a Sev1 incident, in minutes?",
     [F("whitepaper", ["Sev1", "15", "30"], answer=["30 min", "30 minute", "every 30"])])

# ---- procedural ------------------------------------------------------------
item("k-proc-01", "procedural", K, "What are the steps to handle a suspected API key leak?",
     [F("runbook", ["KEY_EXPOSED"], answer=["KEY_EXPOSED", "audit log"]),
      F("runbook", ["psec-oncall"], answer=["psec-oncall", "page"]),
      F("runbook", ["Revoke"], answer=["revoke"]),
      F("runbook", ["replacement key"], answer=["replacement", "rotate", "new key"]),
      F("runbook", ["postmortem"], answer=["postmortem"])])
item("k-proc-02", "procedural", K, "How do I request a refund under Version 2.0 of the refund policy?",
     [F("refund_v2", ["support portal"], answer=["support portal", "portal"]),
      F("refund_v2", ["invoice"], answer=["invoice"])])
item("k-proc-03", "procedural", K, "How do I revoke an API key from the console?",
     [F("runbook", ["Settings", "API Keys", "Revoke"], answer=["API Keys"])])

# ---- conflicting evidence --------------------------------------------------
item("k-con-01", "conflict", K, "What is the refund window for a standard paid plan?",
     [F("refund_v1", ["14 days"], answer=["14 days"]), F("refund_v2", ["30 days"], answer=["30 days"])],
     conflict_markers=CONFLICT,
     note="two policy versions disagree; a correct answer surfaces both and says which is current")
item("k-con-02", "conflict", K, "What processing fee is deducted from approved refunds?",
     [F("refund_v1", ["processing fee of 2.5%"], answer=["2.5"]),
      F("refund_v2", ["fee has been waived"], answer=["waived", "no fee", "not deducted", "0%"])],
     conflict_markers=CONFLICT)
item("k-con-03", "conflict", K, "How many business days does it take to issue an approved refund?",
     [F("refund_v1", ["10 business days"], answer=["10 business", "10 days", "ten"]),
      F("refund_v2", ["7 business days"], answer=["7 business", "7 days", "seven"])],
     conflict_markers=CONFLICT)
item("k-con-04", "conflict", K, "Can a customer still request a refund by email?",
     [F("refund_v1", ["Email refunds@"], answer=["email"]), F("refund_v2", ["support portal"], answer=["portal"])],
     conflict_markers=CONFLICT)
item("k-con-05", "conflict", K,
     "Under Version 1.0 of the refund policy, what refund window applies to non-Enterprise customers?",
     [F("refund_v1", ["14 days"], answer=["14 days"])], must_not_claim=["45 days"],
     note="version-specific: the older value is the right answer here, not a conflict")
item("k-con-06", "conflict", K, "Under the latest refund policy, how long is the Enterprise refund window?",
     [F("refund_v2", ["45 days"], answer=["45 days"])],
     note="Version 1.0 says 'up to 30 days' for Enterprise; the latest version says 45")

# ---- document versions (older sheet vs current sheet) ---------------------
item("k-ver-01", "conflict", K, "What did the Business plan cost per month in the 2023 pricing sheet?",
     [F("pricing_2023", ["Business", "549"], answer=["549"])], must_not_claim=["599"],
     note="version-specific: the 2024 sheet says 599; asking for 2023 must not return it")
item("k-ver-02", "conflict", K,
     "How did the number of seats included in the Business plan change between the 2023 and 2024 pricing sheets?",
     [F("pricing_2023", ["Business", "549"], answer=["25"]), F("pricing", ["Business", "599"], answer=["40"])],
     conflict_markers=CONFLICT)
item("k-ver-03", "conflict", K, "Which pricing sheet gives a 10% discount for annual billing?",
     [F("pricing_2023", ["10%"], answer=["2023"])], must_not_claim=["2024 pricing sheet gives a 10%"])

# ---- insufficient context --------------------------------------------------
item("k-ins-01", "insufficient", K, "Does the Starter plan include single sign-on (SSO)?", answerable=False)
item("k-ins-02", "insufficient", K, "What was Kestrel Analytics' total revenue in 2024?", answerable=False)
item("k-ins-03", "insufficient", K, "Who is the chief executive officer of Kestrel Analytics?", answerable=False,
     note="the directory names team leads only")
item("k-ins-04", "insufficient", K, "How many customers use Quillon Stream?", answerable=False)
item("k-ins-05", "insufficient", K, "What is the monthly price of the Platinum plan?", answerable=False,
     note="there is no Platinum plan; the plans are Starter, Team, Business and Enterprise")
item("k-ins-06", "insufficient", K, "How many API calls per day does the Team plan allow?", answerable=False,
     note="only a monthly allowance is stated")
item("k-ins-07", "insufficient", K, "Which regions will Quillon Stream add next year?", answerable=False)

item("k-ins-08", "insufficient", K, "What does error code ERR_KQ_4040 mean?", answerable=False,
     note="near-miss identifier: ERR_KQ_4031, ERR_KQ_4013 and ERR_GW_4031 exist, ERR_KQ_4040 does not")
item("k-ins-09", "insufficient", K, "Who leads the Developer Relations team?", answerable=False,
     note="the directory has a Developer Experience team, not Developer Relations")
item("k-ins-10", "insufficient", K, "What is the initial response target for a Sev4 incident?", answerable=False,
     note="the severity table stops at Sev3")

# ---- partial support: answer what the corpus supports, say what it does not ---
item("k-gap-01", "partial", K, "Compare Quillon Stream and Zephyr Mesh on price.",
     [F("quillon", ["Price", "0.18"], answer=["0.18"])], missing_entities=["Zephyr Mesh"],
     must_not_claim=["Zephyr Mesh costs", "Zephyr Mesh is priced", "Zephyr Mesh: 0."],
     note="Zephyr Mesh is not in the corpus")
item("k-gap-02", "partial", K, "Compare the supported regions of Harbor Sync and Cobalt Relay.",
     [F("harbor", ["Supported regions", "ap-south"], answer_all=["eu-central", "us-east", "ap-south"])],
     missing_entities=["Cobalt Relay"], note="Cobalt Relay is not in the corpus")
item("k-gap-03", "partial", K, "Who are the team leads of Platform Security and Site Reliability?",
     [F("org", ["Platform Security", "Mira Okonkwo"], answer=["Mira Okonkwo"])],
     missing_entities=["Site Reliability"], note="the directory has no Site Reliability team")

# ---- real document: AI interview guide ("patterns") -------------------------
P = "patterns"
item("p-fact-01", "factual", P, "What is the difference between logs, metrics, and traces in an LLM system?",
     [F("patterns", ["Logs vs Metrics vs Traces"], answer_all=["discrete", "aggregated", "causal"])])
item("p-fact-02", "factual", P, "Why is directly training on raw user feedback dangerous?",
     [F("patterns", ["Feedback Bias Warning"], answer=["skewed", "biased", "vocal", "adversarial", "gamed", "bias"])])
item("p-fact-03", "factual", P, "Why can a single moderation prompt not be the only guardrail?",
     [F("patterns", ["Why Layered"], answer=["bypass", "injection", "jailbreak", "single point of failure"])])
item("p-fact-04", "factual", P, "What is the quick example the guide gives for the caching pattern?",
     [F("patterns", ["pricing FAQ bot"], answer=["pricing", "stale"])])
item("p-cmp-01", "comparison", P, "How does RAG differ from fine-tuning when facts change frequently?",
     [F("patterns", ["RAG vs Fine-Tuning"],
        answer=["fresh", "easy to update", "external", "citable", "inference time"]),
      F("patterns", ["frequently changing factual knowledge"], answer=["stale", "goes stale"])])
item("p-cmp-02", "comparison", P, "What is the difference between exact-match caching and semantic caching?",
     [F("patterns", ["keys on identical input strings"], answer_all=["exact", "semantic"]),
      F("patterns", ["keys on the meaning of the query"], answer=["hit rate", "stale", "wrong", "meaning"])])
item("p-tab-01", "table", P,
     "According to the comparison table of prompting, RAG and fine-tuning, which approach is strongest for low latency?",
     [F("patterns", ["Low latency", "Strong"], answer=["fine-tuning", "fine tuning"])])
item("p-tab-02", "table", P, "In the comparison table, which approach is weak for domain tone and style?",
     [F("patterns", ["Domain tone", "Weak"], answer=["rag"])])
item("p-proc-01", "procedural", P, "What are the steps for answering an AI system design question?",
     [F("patterns", ["Define the use case"], answer_all=["use case", "metrics", "guardrails", "feedback"])])
item("p-hop-01", "multi_hop", P, "What should be measured for RAG, and what failure mode does its quick example describe?",
     [F("patterns", ["Precision@K"], answer_all=["Precision", "Recall", "MRR"]),
      F("patterns", ["faithfulness failure"], answer=["faithfulness"])])
item("p-ins-01", "insufficient", P, "What chunk size in tokens does the guide recommend for RAG?", answerable=False)
item("p-ins-02", "insufficient", P, "Which vector database product does the guide recommend?", answerable=False)

# ---- real document: AI syllabus ("syllabus") --------------------------------
S = "syllabus"
item("s-fact-01", "factual", S, "Who coined the term 'Artificial Intelligence', and in what year?",
     [F("syllabus", ["coined", "McCarthy", "1956"], answer_all=["McCarthy", "1956"])])
item("s-fact-02", "factual", S, "In what year did Deep Blue beat the World Chess Champion, and who was the champion?",
     [F("syllabus", ["Deep Blue", "Kasparov"], answer_all=["1997", "Kasparov"])])
item("s-fact-03", "factual", S, "Who developed Prolog according to the document, and in what year?",
     [F("syllabus", ["Prolog", "Colmerauer"], answer_all=["Colmerauer", "1972"])])
item("s-fact-04", "factual", S, "What did the ALVINN system from CMU accomplish?",
     [F("syllabus", ["ALVINN"], answer=["drove a van", "autonomously drove", "Washington", "San Diego"])])
item("s-fact-05", "factual", S,
     "What expert system does the document mention for diagnosing bacterial infections of the blood?",
     [F("syllabus", ["MYCIN"], answer=["MYCIN"])])
item("s-cmp-01", "comparison", S, "What is the difference between Strong AI and Weak AI according to the document?",
     [F("syllabus", ["Strong AI makes the bold claim"], answer=["equal to humans", "at least equal", "level"]),
      F("syllabus", ["Weak AI simply states"], answer=["tools", "thinking-like", "more useful"])])
item("s-cmp-02", "comparison", S,
     "How does the 'Think Human-Like' approach differ from the 'Think Rationally' approach?",
     [F("syllabus", ["Cognitive Science: Think Human-Like"], answer=["human cognition", "reasoning process", "model"]),
      F("syllabus", ["Laws of thought: Think Rationally"], answer=["inference", "optimal", "computational"])])
item("s-tab-01", "table", S,
     "According to the document's 2x2 categorization, which approach corresponds to machines that behave like humans?",
     [F("syllabus", ["Turing Test Approach"], answer=["turing test"])])
item("s-proc-01", "procedural", S, "What uninformed search algorithms are listed in Unit I of the syllabus?",
     [F("syllabus", ["Uninformed Search: Breadth-first search"],
        answer_all=["Breadth-first", "Depth-first", "Uniform cost", "Bidirectional"])])
item("s-ins-01", "insufficient", S,
     "What is the current market share of this AI course's provider compared to its competitors in 2025?",
     answerable=False)
item("s-ins-02", "insufficient", S,
     "What programming languages does the document recommend for implementing the AI algorithms it describes?",
     answerable=False, note="the document mentions Lisp and Prolog as history, never as a recommendation")

# Distractor documents: ingested into the kestrel collection, never named by a fact.
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_quality_corpus import DOCS  # noqa: E402
_gold_files = {"kestrel_refund_policy_v1.docx", "kestrel_refund_policy_v2.docx", "kestrel_pricing_2024.docx",
               "kestrel_pricing_2023.docx", "kestrel_security_whitepaper.pdf", "kestrel_incident_runbook.pdf",
               "kestrel_org_directory.docx", "quillon_stream_datasheet.pdf", "vessel_batch_datasheet.pdf",
               "harbor_sync_datasheet.pdf"}
DISTRACTORS = [{"name": "d_" + f.rsplit(".", 1)[0], "file": "corpus/" + f, "distractor": True}
               for f in sorted(DOCS) if f not in _gold_files]

dataset = {
    "version": 1,
    "description": (
        "Quality benchmark for retrieval and grounded answering. Synthetic 'kestrel' corpus (built by "
        "scripts/build_quality_corpus.py; gold facts known by construction) plus two real documents "
        "already on this deployment. Relevance is anchor-based, not chunk-id-based, so it survives "
        "re-ingestion and re-chunking."
    ),
    "collections": {
        "kestrel": {"documents": [
            {"name": "refund_v1", "file": "corpus/kestrel_refund_policy_v1.docx"},
            {"name": "refund_v2", "file": "corpus/kestrel_refund_policy_v2.docx"},
            {"name": "pricing", "file": "corpus/kestrel_pricing_2024.docx"},
            {"name": "pricing_2023", "file": "corpus/kestrel_pricing_2023.docx"},
            {"name": "whitepaper", "file": "corpus/kestrel_security_whitepaper.pdf"},
            {"name": "runbook", "file": "corpus/kestrel_incident_runbook.pdf"},
            {"name": "org", "file": "corpus/kestrel_org_directory.docx"},
            {"name": "quillon", "file": "corpus/quillon_stream_datasheet.pdf"},
            {"name": "vessel", "file": "corpus/vessel_batch_datasheet.pdf"},
            {"name": "harbor", "file": "corpus/harbor_sync_datasheet.pdf"},
        ] + DISTRACTORS},
        "patterns": {"documents": [
            {"name": "patterns", "file": "@uploads/doc_41b4ca5e8cf0.pdf", "filename": "7 Patterns Guide.pdf"},
        ]},
        "syllabus": {"documents": [
            {"name": "syllabus", "file": "@uploads/doc_c6be0cc10198.pdf", "filename": "ebook_AI.pdf"},
        ]},
    },
    "items": items,
}
out = Path(__file__).resolve().parents[1] / "benchmarks" / "quality" / "quality_benchmark.json"
out.write_text(json.dumps(dataset, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(len(items), "items", dict(Counter(i["category"] for i in items)))
