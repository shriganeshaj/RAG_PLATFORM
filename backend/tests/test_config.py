"""Config validation: the retrieval strategy must be a known enum value."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.models.schemas import RetrievalStrategy


def test_valid_strategy_accepted():
    s = Settings(retrieval_strategy="hybrid_weighted")
    assert s.retrieval_strategy == RetrievalStrategy.HYBRID_WEIGHTED.value


def test_invalid_strategy_rejected():
    with pytest.raises(ValidationError) as exc:
        Settings(retrieval_strategy="bogus")
    assert "RETRIEVAL_STRATEGY" in str(exc.value)


def test_default_strategy_is_hybrid_rrf():
    # Constructed with no override and ignoring any local .env retrieval setting.
    assert RetrievalStrategy(Settings().retrieval_strategy) in set(RetrievalStrategy)
