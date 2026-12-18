"""
Entity & relation extraction — phase 1 of the knowledge-graph layer.

Runs once per document, after the structural relationship graph is built, over
every TEXT/TABLE node (images are excluded in this phase — vision descriptions
are a small minority of indexed content and can be added later without
changing this module's shape). Batched the same way whole-document
summarization is (`entity_extract_batch_chars`, mirroring
`summarize_batch_chars`), NOT one call per chunk like vision: extraction runs
over TEXT, which vastly outnumbers images, so a per-chunk call would multiply
ingestion's LLM-call count 10-100x on a large document. A batch asks the model
to enumerate every entity/relation across several passages in one structured
JSON response instead.

Off by default (ENTITY_EXTRACTION_ENABLED=false): failure here must never fail
an otherwise-successful ingestion, so every batch is wrapped to degrade to
"nothing extracted" rather than raise — the caller in ingestion_service.py
additionally wraps the whole call, so this belt-and-braces the same guarantee
vision_service.py and summarization_service.py already give their callers.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, NamedTuple, Optional

from app.core.llm_client import chat_completion, embed_texts
from app.core.logger import get_logger
from app.core.prompts import ENTITY_EXTRACT_SYSTEM_PROMPT, ENTITY_EXTRACT_TEMPLATE
from app.db.metadata_store import MetadataStore
from app.models.schemas import Chunk, Entity, NodeType

logger = get_logger(__name__)


class _RawEntity(NamedTuple):
    name: str
    entity_type: str
    passage: int
    context: str


class _RawRelation(NamedTuple):
    subject: str
    predicate: str
    object: str
    passage: int


def extract_entities_for_document(
    node_chunks: list[tuple],
    document_id: str, collection_id: str,
    metadata_store: MetadataStore, settings,
    on_progress: Optional[Callable[[], None]] = None,
    vector_store=None,
) -> tuple[int, int]:
    """Extract entities and relations from a document's text/table content and
    persist them. Returns (distinct_entity_count, relation_count) — the first
    is the number of distinct entity_ids mentioned in THIS document (what
    Document.entity_count means), not the raw mention-row count, which can be
    much higher when the same entity recurs across the document. Never
    raises — every batch's failure is caught and logged; a bad batch simply
    contributes nothing rather than sinking the whole document's extraction.

    `node_chunks` is the same `list[tuple[DocumentNode, list[Chunk]]]` shape
    ingestion_service.py already assembles for graph_builder.build_relations —
    reused as-is rather than re-derived.

    `vector_store`, when given, enables phase 2's semantic cross-document
    dedup (see _resolve_entities): a newly-seen entity name is matched
    against already-indexed entities of the same type/collection before a
    new row is created. When omitted (None), resolution falls back to phase
    1's cheap exact-normalized-name match only.
    """
    ordered = sorted(
        (
            c for _, produced in node_chunks for c in produced
            if c.node_type in (NodeType.TEXT, NodeType.TABLE)
        ),
        key=lambda c: (c.page_number, c.node_index),
    )
    if not ordered:
        return 0, 0

    batches = _batch(ordered, settings.entity_extract_batch_chars)
    logger.info(
        "Extracting entities from %d node(s) in %d batch(es) for document %s.",
        len(ordered), len(batches), document_id,
    )

    concurrency = max(1, min(settings.entity_extract_concurrency, len(batches)))

    def run_batch(batch: list[Chunk]):
        result = _safe_extract_batch(batch, settings)
        if on_progress is not None:
            try:
                on_progress()
            except Exception:  # noqa: BLE001 — never fail extraction on reporting
                pass
        return batch, result

    if concurrency == 1:
        results = [run_batch(b) for b in batches]
    else:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            results = list(pool.map(run_batch, batches))

    mention_rows: list[tuple] = []
    relation_rows: list[tuple] = []
    start = time.time()

    for batch, (raw_entities, raw_relations) in results:
        # name -> entity_id, scoped to THIS batch: a relation only resolves
        # against an entity the SAME LLM call actually emitted, so it can
        # never point at an entity from a different, unrelated batch under a
        # same-name coincidence.
        name_to_entity: dict[str, str] = {}
        valid = [(i, raw) for i, raw in enumerate(raw_entities) if 0 < raw.passage <= len(batch)]
        resolved = _resolve_entities(
            [raw for _, raw in valid], collection_id, metadata_store, vector_store, settings,
        )
        for (_orig_i, raw), entity in zip(valid, resolved):
            chunk = batch[raw.passage - 1]
            name_to_entity[raw.name.strip().lower()] = entity.entity_id
            mention_rows.append((
                entity.entity_id, chunk.chunk_id, document_id, collection_id,
                raw.name, raw.context[:300],
            ))

        for rel in raw_relations:
            if not (0 < rel.passage <= len(batch)):
                continue
            chunk = batch[rel.passage - 1]
            src = name_to_entity.get(rel.subject.strip().lower())
            dst = name_to_entity.get(rel.object.strip().lower())
            if src is None or dst is None or src == dst:
                continue
            relation_rows.append((
                src, dst, rel.predicate.strip()[:100], document_id, chunk.chunk_id, collection_id,
            ))

    if mention_rows:
        metadata_store.add_entity_mentions(mention_rows)
    if relation_rows:
        metadata_store.add_entity_relations(relation_rows)

    distinct_entity_count = len({row[0] for row in mention_rows})
    logger.info(
        "Entity extraction for document %s: %d distinct entit(y/ies), %d mention(s), "
        "%d relation(s) (resolved in %.1fs).",
        document_id, distinct_entity_count, len(mention_rows), len(relation_rows), time.time() - start,
    )
    return distinct_entity_count, len(relation_rows)


def clone_entities_for_document(
    source_document_id: str, target_document_id: str, target_collection_id: str,
    id_map: dict[str, str], metadata_store: MetadataStore, settings,
    vector_store=None,
) -> tuple[int, int]:
    """Reuse a source document's already-extracted entities/relations for a
    CLONED document (see IngestionService.clone_from) instead of re-running
    LLM extraction.

    Re-runs RESOLUTION ONLY: each distinct source entity is matched (Tier
    1/2, same as fresh extraction — see _resolve_entities) against the
    TARGET collection's existing entities, since entities are
    collection-scoped and a clone can land in a DIFFERENT collection than
    its source; a source entity's id is never reused as-is. `id_map` (old
    node_id -> new node_id) is the same map IngestionService.clone_from
    already builds while cloning nodes, reused here to remap mentions/
    relations onto the clone's own node ids.

    Returns (distinct_entity_count, relation_count), the same shape as
    extract_entities_for_document.
    """
    mention_rows_raw = metadata_store.list_entity_mentions_for_document(source_document_id)
    if not mention_rows_raw:
        return 0, 0

    # One _RawEntity per DISTINCT source entity (not per mention) — each is
    # resolved against the target collection exactly once.
    by_source_entity: dict[str, _RawEntity] = {}
    for entity_id, name, entity_type, _node_id, _surface, context in mention_rows_raw:
        if entity_id not in by_source_entity:
            by_source_entity[entity_id] = _RawEntity(
                name=name, entity_type=entity_type, passage=0, context=context,
            )
    source_entity_ids = list(by_source_entity.keys())
    resolved = _resolve_entities(
        [by_source_entity[eid] for eid in source_entity_ids],
        target_collection_id, metadata_store, vector_store, settings,
    )
    entity_id_map = {
        source_id: entity.entity_id for source_id, entity in zip(source_entity_ids, resolved)
    }

    mention_rows: list[tuple] = []
    for entity_id, _name, _type, node_id, surface_form, context in mention_rows_raw:
        new_node_id = id_map.get(node_id)
        if new_node_id is None:
            # A mention on a node that wasn't cloned — shouldn't happen (every
            # source node is cloned), but degrade gracefully rather than raise.
            continue
        mention_rows.append((
            entity_id_map[entity_id], new_node_id, target_document_id, target_collection_id,
            surface_form, context,
        ))
    if mention_rows:
        metadata_store.add_entity_mentions(mention_rows)

    relation_rows: list[tuple] = []
    for src, dst, predicate, node_id in metadata_store.list_entity_relations_for_document(source_document_id):
        new_src = entity_id_map.get(src)
        new_dst = entity_id_map.get(dst)
        new_node_id = id_map.get(node_id) if node_id else None
        if new_src is None or new_dst is None or new_node_id is None:
            continue
        relation_rows.append((new_src, new_dst, predicate, target_document_id, new_node_id, target_collection_id))
    if relation_rows:
        metadata_store.add_entity_relations(relation_rows)

    logger.info(
        "Cloned entity data for document %s from %s: %d distinct entit(y/ies) "
        "resolved, %d mention(s), %d relation(s) — no LLM calls made.",
        target_document_id, source_document_id, len(entity_id_map),
        len(mention_rows), len(relation_rows),
    )
    return len(entity_id_map), len(relation_rows)


def _resolve_entities(
    raw_entities: list[_RawEntity], collection_id: str,
    metadata_store: MetadataStore, vector_store, settings,
) -> list[Entity]:
    """Resolve each raw entity to a canonical Entity, positionally aligned
    with `raw_entities`. Two-tier dedup:

      Tier 1 (free): exact normalized-name+type match within the collection.
      Tier 2 (on a Tier-1 miss, only when vector_store is given): semantic
        match on TWO independent signals — name similarity as the identity
        gate, context similarity as a floor — see _find_semantic_match for
        why a single combined embedding doesn't work.

    A Tier-2 failure (embedding endpoint down, search error) degrades to
    plain creation for the affected entities — dedup quality drops for that
    batch, but extraction never fails because of it.
    """
    resolved: list[Optional[Entity]] = [None] * len(raw_entities)
    tier2_indices: list[int] = []

    for i, raw in enumerate(raw_entities):
        existing = metadata_store.find_entity_by_key(collection_id, raw.entity_type, raw.name)
        if existing:
            resolved[i] = existing
        else:
            tier2_indices.append(i)

    if tier2_indices and vector_store is not None:
        name_texts = [_name_text(raw_entities[i]) for i in tier2_indices]
        context_texts = [_context_text(raw_entities[i], settings) for i in tier2_indices]
        try:
            # One batched call for both signals rather than two round-trips.
            all_embeddings = embed_texts(name_texts + context_texts)
            n = len(tier2_indices)
            name_embeddings, context_embeddings = all_embeddings[:n], all_embeddings[n:]
        except Exception:  # noqa: BLE001 — dedup quality drops, extraction must not fail
            logger.warning(
                "Entity merge embedding failed; creating new entities instead of "
                "semantic-matching this batch.", exc_info=True,
            )
            name_embeddings = [None] * len(tier2_indices)
            context_embeddings = [None] * len(tier2_indices)

        for pos, i in enumerate(tier2_indices):
            raw = raw_entities[i]
            name_embedding, context_embedding = name_embeddings[pos], context_embeddings[pos]
            match = _find_semantic_match(
                name_embedding, context_embedding, collection_id, raw.entity_type,
                metadata_store, vector_store, settings,
            )
            if match is not None:
                metadata_store.touch_entity(match.entity_id)
                resolved[i] = match
                continue
            entity, _created = metadata_store.get_or_create_entity(collection_id, raw.name, raw.entity_type)
            resolved[i] = entity
            if name_embedding is not None and context_embedding is not None:
                try:
                    vector_store.add_entity_embedding(
                        entity.entity_id, collection_id, raw.entity_type,
                        name_texts[pos], name_embedding,
                        context_texts[pos], context_embedding,
                    )
                except Exception:  # noqa: BLE001 — the entity itself is still created correctly
                    logger.warning("Failed to index new entity's merge embeddings.", exc_info=True)
    else:
        for i in tier2_indices:
            raw = raw_entities[i]
            entity, _created = metadata_store.get_or_create_entity(collection_id, raw.name, raw.entity_type)
            resolved[i] = entity

    return resolved  # every index filled: Tier 1, Tier 2 match, or fallback create


def _find_semantic_match(
    name_embedding, context_embedding, collection_id: str, entity_type: str,
    metadata_store: MetadataStore, vector_store, settings,
) -> Optional[Entity]:
    """Two-stage match: NAME similarity gates candidacy (the real identity
    signal), CONTEXT similarity is then a floor that must also clear (to
    catch the rare case of two genuinely different real-world entities that
    happen to share an identical or near-identical name).

    A single combined "name + context" embedding was tried first and
    measured to NOT work: live against BGE-M3, topic similarity in the
    context dominates cosine similarity over name identity — the same real
    company discussed in two different contexts scored LOWER than two
    DIFFERENT companies discussing the same topic. Splitting the signal and
    checking name first, context second, correctly separates both cases.
    """
    if name_embedding is None:
        return None
    try:
        candidates = vector_store.search_entity_names(name_embedding, collection_id, entity_type, top_k=3)
    except Exception:  # noqa: BLE001 — a search failure just means no merge this time
        logger.warning("Entity name search failed.", exc_info=True)
        return None

    name_threshold = getattr(settings, "entity_merge_name_similarity_threshold", 0.85)
    context_floor = getattr(settings, "entity_merge_context_similarity_floor", 0.65)

    for entity_id, name_sim in candidates:
        if name_sim < name_threshold:
            # Candidates are returned best-first; nothing further will pass either.
            break
        if context_embedding is not None:
            try:
                candidate_context = vector_store.get_entity_context_embedding(entity_id)
            except Exception:  # noqa: BLE001 — treat as no context info available
                candidate_context = None
            if candidate_context is not None:
                context_sim = _cosine(context_embedding, candidate_context)
                if context_sim < context_floor:
                    logger.debug(
                        "Entity merge candidate rejected: name_sim=%.3f (ok) but "
                        "context_sim=%.3f < floor=%.2f — likely a different real-world entity.",
                        name_sim, context_sim, context_floor,
                    )
                    continue
        logger.debug("Entity merge match: name_sim=%.3f (threshold=%.2f)", name_sim, name_threshold)
        return metadata_store.get_entity(entity_id)
    return None


def _name_text(raw: _RawEntity) -> str:
    """The identity signal: type + name only, no context — this is what
    catches spelling/wording variants of the SAME entity ("Acme Corp" vs
    "Acme Corporation")."""
    return f"{raw.entity_type}: {raw.name}".strip()


def _context_text(raw: _RawEntity, settings) -> str:
    """The disambiguation signal: type + name + the surrounding context —
    only consulted as a floor once name similarity already passed, to catch
    two different real-world entities that happen to share a name (e.g. two
    different real people both named "John Smith")."""
    context_chars = getattr(settings, "entity_merge_context_chars", 200)
    context = raw.context[:context_chars]
    return f"{raw.entity_type}: {raw.name} — {context}".strip()


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _batch(chunks: list[Chunk], budget: int) -> list[list[Chunk]]:
    """Greedily group consecutive chunks until adding the next would exceed
    the character budget — identical grouping strategy to
    SummarizationService._batch, so a large document doesn't attempt one
    all-at-once extraction call."""
    batches: list[list[Chunk]] = []
    current: list[Chunk] = []
    size = 0
    for c in chunks:
        clen = len(c.display_text)
        if current and size + clen > budget:
            batches.append(current)
            current, size = [], 0
        current.append(c)
        size += clen
    if current:
        batches.append(current)
    return batches


def _safe_extract_batch(
    batch: list[Chunk], settings
) -> tuple[list[_RawEntity], list[_RawRelation]]:
    try:
        return _extract_batch(batch, settings)
    except Exception:  # noqa: BLE001 — one bad batch must not sink the document
        logger.warning("Entity extraction batch failed; skipping this batch.", exc_info=True)
        return [], []


def _extract_batch(batch: list[Chunk], settings) -> tuple[list[_RawEntity], list[_RawRelation]]:
    numbered = "\n\n".join(f"[{i + 1}] {c.display_text}" for i, c in enumerate(batch))
    prompt = ENTITY_EXTRACT_TEMPLATE.format(
        entity_types=", ".join(settings.entity_extract_type_list),
        numbered_blocks=numbered,
    )
    raw = chat_completion(
        messages=[
            {"role": "system", "content": ENTITY_EXTRACT_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        temperature=0.0,
        max_tokens=settings.entity_extract_max_tokens,
    )
    entities, relations = _parse_extraction(raw)

    # Clamp to the configured allowlist so a hallucinated type never reaches
    # the store — EntityType(...) would raise when the row is later read back
    # via the API (e.g. list_entities), and "other" is always a valid member
    # of the Python enum regardless of how this setting is customized.
    allowed = set(settings.entity_extract_type_list)
    entities = [
        e if e.entity_type in allowed else e._replace(entity_type="other")
        for e in entities
    ]
    return entities, relations


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_extraction(raw: str) -> tuple[list[_RawEntity], list[_RawRelation]]:
    """Parse the model's JSON. Unlike vision's degrade-to-prose fallback, an
    unparseable response here has no salvageable meaning (there is no single
    "description" field to fall back to) — it simply yields nothing."""
    text = (raw or "").strip()
    if not text:
        return [], []
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return [], []
    try:
        data = json.loads(match.group(0))
    except (json.JSONDecodeError, TypeError):
        logger.debug("Entity extraction response was not valid JSON; skipping.")
        return [], []
    if not isinstance(data, dict):
        return [], []

    entities: list[_RawEntity] = []
    for item in data.get("entities") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        entities.append(_RawEntity(
            name=name,
            entity_type=str(item.get("type") or "other").strip().lower(),
            passage=_safe_int(item.get("passage")),
            context=str(item.get("context") or "").strip(),
        ))

    relations: list[_RawRelation] = []
    for item in data.get("relations") or []:
        if not isinstance(item, dict):
            continue
        subject = str(item.get("subject") or "").strip()
        predicate = str(item.get("predicate") or "").strip()
        obj = str(item.get("object") or "").strip()
        if not (subject and predicate and obj):
            continue
        relations.append(_RawRelation(
            subject=subject, predicate=predicate, object=obj,
            passage=_safe_int(item.get("passage")),
        ))

    return entities, relations
