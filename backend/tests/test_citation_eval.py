from app.models.schemas import SourceAttribution
from app.services.evaluation.citation_eval import citation_accuracy, source_matches


def _src(doc="d1", parva="Adi Parva", sec="LXXX", p=87, pe=88):
    return SourceAttribution(
        document_id=doc, page_number=p, page_end=pe, chunk_id="c", snippet="x",
        parva=parva, section_no=sec,
    )


def test_every_named_key_must_match_and_omitted_keys_are_ignored():
    s = _src()
    assert source_matches(s, {"parva": "adi parva"})                      # case-insensitive
    assert source_matches(s, {"section_no": "LXXX", "page": 88})          # page inside the range
    assert not source_matches(s, {"section_no": "LXXX", "page": 90})
    assert not source_matches(s, {"parva": "Sabha Parva"})
    assert not source_matches(s, {"document_id": "other"})


def test_page_ranges_only_need_to_overlap():
    s = _src(p=87, pe=89)
    assert source_matches(s, {"pages": [89, 95]})
    assert not source_matches(s, {"pages": [90, 95]})


def test_recall_and_precision():
    sources = [_src(sec="LXXX"), _src(sec="C", p=300, pe=300), _src(doc="d2", sec="X", p=5, pe=5)]
    expected = [{"section_no": "LXXX"}, {"section_no": "ZZZ"}]
    r = citation_accuracy(sources, expected)
    assert r["recall"] == 0.5            # one of two expected places is cited
    assert r["precision"] == round(1 / 3, 3)
    assert r["n_expected"] == 2 and r["n_sources"] == 3


def test_dict_sources_from_the_http_api_work_too():
    api_source = {"document_id": "d1", "page_number": 10, "page_end": 0, "parva": "", "section_no": ""}
    assert citation_accuracy([api_source], [{"document_id": "d1", "page": 10}])["recall"] == 1.0


def test_nothing_to_grade_returns_none_and_no_sources_scores_zero():
    assert citation_accuracy([_src()], []) is None
    assert citation_accuracy([], [{"parva": "Adi Parva"}]) == {
        "recall": 0.0, "precision": 0.0, "f1": 0.0, "n_expected": 1, "n_sources": 0,
    }
