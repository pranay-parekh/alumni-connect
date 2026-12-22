"""Unit tests for decisions_recommend.py (mocked transport, zero network calls)."""
import json
import os
import sqlite3
import sys

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import decisions_recommend as dr  # noqa: E402


def _sample_student():
    return {
        "id": 99,
        "name": "Secret Student Name",
        "email": "student@example.edu",
        "password_hash": "pbkdf2:sha256:secret",
        "skills": "Python, SQL, Pandas",
        "interests": "Machine Learning, Data Science",
        "branch": "CSE",
    }


def _sample_alumni():
    return [
        {
            "id": 10,
            "name": "Asha Confidential",
            "email": "asha@corp.example",
            "user_id": 42,
            "source_url": "https://linkedin.com/in/asha-secret",
            "raw_designation": "RAW_TITLE_SECRET",
            "password_hash": "hash_should_never_leak",
            "department": "Computer Science and Engineering",
            "batch_year": 2024,
            "company": "Acme AI",
            "job_role": "ML Engineer",
            "skills": "Python, PyTorch, SQL",
            "bio": "Mentors students on machine learning roles.",
        },
        {
            "id": 11,
            "name": "Vikram Private",
            "email": "vikram@corp.example",
            "user_id": 43,
            "source_url": "https://linkedin.com/in/vikram-secret",
            "raw_designation": "RAW_MECHANICAL",
            "department": "Mechanical Engineering",
            "batch_year": 2016,
            "company": "BuildCorp",
            "role": "CAD Engineer",
            "skills": "AutoCAD, SolidWorks",
            "bio": "Works on thermal systems.",
        },
    ]


def _make_mock_transport(score_by_alias=None, noul_by_key=None, block_reason=None):
    calls = []

    def transport(payload):
        calls.append(payload)
        if block_reason:
            return {"prompt_feedback": {"block_reason": block_reason}, "answers": {}, "usage": {}}

        answers = {}
        for qid, spec in payload["questions"].items():
            alias = qid.split("_", 1)[0]
            if spec["type"] == "score":
                val = (score_by_alias or {}).get(alias, 2.0)
                answers[qid] = {
                    "type": "score",
                    "score": val,
                    "probabilities": {"0": 0.1, "1": 0.1, "2": 0.3, "3": 0.3, "4": 0.2},
                    "confidence": 0.85,
                }
            elif spec["type"] == "noul":
                prob = (noul_by_key or {}).get(qid, 0.2)
                answers[qid] = {"type": "noul", "noul": prob, "confidence": max(prob, 1 - prob)}
        return {
            "answers": answers,
            "usage": {"total_input_tokens": 120, "total_output_tokens": 0},
        }

    return transport, calls


def test_pii_stripped_from_payload():
    student = _sample_student()
    alumni = _sample_alumni()
    sanitized_alumni = [dr.sanitize_alumnus(a, f"C{i}") for i, a in enumerate(alumni)]
    payload = dr.build_payload(student, sanitized_alumni, include_reasons=True)
    serialized = json.dumps(payload)

    forbidden_substrings = [
        "Secret Student Name",
        "student@example.edu",
        "pbkdf2:sha256:secret",
        "Asha Confidential",
        "asha@corp.example",
        "linkedin.com/in/asha-secret",
        "RAW_TITLE_SECRET",
        "hash_should_never_leak",
        "Vikram Private",
        "vikram@corp.example",
        "linkedin.com/in/vikram-secret",
        "RAW_MECHANICAL",
        '"email"',
        '"user_id"',
        '"source_url"',
        '"raw_designation"',
        '"password_hash"',
    ]
    for token in forbidden_substrings:
        assert token not in serialized, f"PII leaked into payload: {token}"

    assert '"role":"ML Engineer"' in payload["input"]
    assert '"role":"CAD Engineer"' in payload["input"]
    assert '"candidate_id":"C0"' in payload["input"]
    assert '"candidate_id":"C1"' in payload["input"]


def test_question_keys_and_score_rubric_schema():
    student = _sample_student()
    sanitized = [dr.sanitize_alumnus(a, f"C{i}") for i, a in enumerate(_sample_alumni())]
    payload = dr.build_payload(student, sanitized, include_reasons=True)

    assert payload["model"] == dr.DEFAULT_MODEL
    assert len(payload["questions"]) == 8  # 2 candidates * (1 score + 3 noul)
    for qid, spec in payload["questions"].items():
        assert dr.QUESTION_KEY_RE.match(qid)
        if qid.endswith("_fit"):
            assert spec["type"] == "score"
            assert isinstance(spec["criteria"], list)
            assert len(spec["criteria"]) == 5
            assert all(isinstance(c, str) and c for c in spec["criteria"])
        else:
            assert spec["type"] == "noul"
            assert isinstance(spec["instructions"], str) and spec["instructions"]


@pytest.mark.parametrize(
    "raw,expected",
    [
        (-0.5, 0),
        (0.0, 0),
        (2.0, 50),
        (3.6, 90),
        (4.0, 100),
        (4.7, 100),
    ],
)
def test_score_normalization(raw, expected):
    assert dr._normalize_score(raw) == expected


def test_noul_reasons_and_recent_batch_reason():
    transport, _ = _make_mock_transport(
        score_by_alias={"C0": 3.6, "C1": 0.8},
        noul_by_key={
            "C0_role": 0.91,
            "C0_skills": 0.82,
            "C0_domain": 0.71,
            "C1_role": 0.10,
            "C1_skills": 0.05,
            "C1_domain": 0.20,
        },
    )
    results, meta = dr.score_pool(
        _sample_student(),
        _sample_alumni(),
        include_reasons=True,
        transport=transport,
        this_year=2026,
    )
    assert len(results) == 2
    top = results[0]
    assert top["score"] == 90
    assert top["raw_score"] == 3.6
    assert top["source"] == "decisions"
    assert "Strong role or company alignment with your interests" in top["reasons"]
    assert "Relevant technical or domain skill overlap" in top["reasons"]
    assert "Matches your broader domain or academic background" in top["reasons"]
    assert "Recent graduate (batch of 2024)" in top["reasons"]

    bottom = results[1]
    assert bottom["score"] == 20
    assert bottom["reasons"] == []
    assert meta["batches"] == 1
    assert meta["total_input_tokens"] == 120
    assert meta["total_output_tokens"] == 0
    assert meta["candidates_scored"] == 2
    assert meta["estimated_cost_usd"] == pytest.approx(120 * 0.10 / 1_000_000)


def test_fallback_reason_when_high_score_no_noul_triggers():
    transport, _ = _make_mock_transport(score_by_alias={"C0": 3.0})
    results, _ = dr.score_pool(
        _sample_student(),
        [_sample_alumni()[1]],  # batch_year 2016 (not recent)
        include_reasons=True,
        transport=transport,
        this_year=2026,
    )
    assert results[0]["score"] == 75
    assert results[0]["reasons"] == ["Strong overall profile fit for mentorship"]


def test_batch_chunking_splits_205_candidates():
    pool = [
        {
            "id": i,
            "name": f"Alumni {i}",
            "department": "CSE",
            "batch_year": 2022,
            "company": "Corp",
            "role": "Engineer",
            "skills": "Python",
            "bio": "",
        }
        for i in range(205)
    ]

    seen_batches = []

    def transport(payload):
        fit_keys = [k for k in payload["questions"] if k.endswith("_fit")]
        seen_batches.append(len(fit_keys))
        answers = {}
        for qid, spec in payload["questions"].items():
            alias = qid.split("_", 1)[0]
            if spec["type"] == "score":
                # Give higher score to later items in batch 2 to confirm cross-batch sorting
                idx = int(alias[1:])
                val = 4.0 if (len(seen_batches) == 2 and idx == 4) else 1.5
                answers[qid] = {"type": "score", "score": val, "confidence": 0.9, "probabilities": {}}
            else:
                answers[qid] = {"type": "noul", "noul": 0.3, "confidence": 0.7}
        return {"answers": answers, "usage": {"total_input_tokens": 500, "total_output_tokens": 0}}

    results, meta = dr.score_pool(
        _sample_student(),
        pool,
        include_reasons=True,
        transport=transport,
        this_year=2026,
    )
    assert seen_batches == [200, 5]
    assert meta["batches"] == 2
    assert meta["total_input_tokens"] == 1000
    assert meta["candidates_scored"] == 205
    assert len(results) == 205
    assert results[0]["alumnus"]["id"] == 204
    assert results[0]["score"] == 100


def test_safety_block_raises_decisions_api_error():
    transport, _ = _make_mock_transport(block_reason="SAFETY")
    with pytest.raises(dr.DecisionsAPIError, match="SAFETY"):
        dr.score_pool(_sample_student(), _sample_alumni(), transport=transport)


def test_fallback_to_heuristic_on_error_and_missing_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # Missing key triggers DecisionsAPIError when fallback=False
    with pytest.raises(dr.DecisionsAPIError, match="GEMINI_API_KEY"):
        dr.recommend_decisions(_sample_student(), _sample_alumni(), fallback=False)

    # Missing key falls back cleanly to heuristic recommend.recommend
    fb = dr.recommend_decisions(_sample_student(), _sample_alumni(), top_n=5, fallback=True)
    assert fb
    assert all(item["source"] == "fallback" for item in fb)
    assert fb[0]["alumnus"]["id"] == 10

    # Transport error also triggers fallback
    def failing_transport(_payload):
        raise dr.DecisionsAPIError("HTTP 429 rate limited")

    fb2 = dr.recommend_decisions(
        _sample_student(),
        _sample_alumni(),
        top_n=5,
        fallback=True,
        transport=failing_transport,
    )
    assert fb2
    assert all(item["source"] == "fallback" for item in fb2)


def test_ranking_order_and_top_n_cap():
    alumni = [
        {"id": 1, "name": "Zed", "department": "CSE", "batch_year": 2020, "company": "A", "role": "R", "skills": "S", "bio": ""},
        {"id": 2, "name": "Amy", "department": "CSE", "batch_year": 2024, "company": "A", "role": "R", "skills": "S", "bio": ""},
        {"id": 3, "name": "Bob", "department": "CSE", "batch_year": 2024, "company": "A", "role": "R", "skills": "S", "bio": ""},
        {"id": 4, "name": "Cal", "department": "CSE", "batch_year": 2025, "company": "A", "role": "R", "skills": "S", "bio": ""},
    ]
    transport, _ = _make_mock_transport(
        score_by_alias={"C0": 2.0, "C1": 3.0, "C2": 3.0, "C3": 4.0}
    )
    results = dr.recommend_decisions(
        _sample_student(),
        alumni,
        top_n=3,
        include_reasons=False,
        transport=transport,
        this_year=2026,
    )
    assert [r["alumnus"]["id"] for r in results] == [4, 2, 3]
    assert [r["score"] for r in results] == [100, 75, 75]


def test_tie_break_prefers_higher_raw_score_over_confidence():
    alumni = [
        {"id": 421, "name": "Lower Raw", "department": "CSE", "batch_year": 2024, "company": "A", "role": "R", "skills": "S", "bio": ""},
        {"id": 337, "name": "Higher Raw", "department": "CSE", "batch_year": 2024, "company": "A", "role": "R", "skills": "S", "bio": ""},
    ]

    def transport(_payload):
        return {
            "answers": {
                "C0_fit": {"type": "score", "score": 3.371, "confidence": 0.73, "probabilities": {}},
                "C1_fit": {"type": "score", "score": 3.379, "confidence": 0.72, "probabilities": {}},
            },
            "usage": {"total_input_tokens": 100, "total_output_tokens": 0},
        }

    results, _ = dr.score_pool(
        _sample_student(),
        alumni,
        include_reasons=False,
        transport=transport,
        this_year=2026,
    )
    assert [r["score"] for r in results] == [84, 84]
    assert [r["alumnus"]["id"] for r in results] == [337, 421]
    assert [r["raw_score"] for r in results] == [3.379, 3.371]


def test_stage1_candidates_small_pool_passthrough():
    alumni = _sample_alumni()
    out = dr.stage1_candidates(_sample_student(), alumni, stage1_k=20)
    assert out == alumni
    assert [r["id"] for r in out] == [10, 11]


def test_stage1_candidates_union_recall_and_dedup():
    pool = [
        {"id": 1, "name": "A1", "department": "CSE", "batch_year": 2024, "company": "MLCo", "role": "ML Engineer", "skills": "Python, SQL", "bio": ""},
        {"id": 2, "name": "A2", "department": "Math", "batch_year": 2023, "company": "DataCo", "role": "Analyst", "skills": "Pandas, Statistics", "bio": ""},
        {"id": 3, "name": "A3", "department": "Mech", "batch_year": 2025, "company": "Other", "role": "CAD", "skills": "AutoCAD", "bio": ""},
        {"id": 4, "name": "A4", "department": "IT", "batch_year": 2022, "company": "WebCo", "role": "Science Lead", "skills": "R", "bio": "Focused on data science pipelines"},
        {"id": 5, "name": "A5", "department": "Civil", "batch_year": 2021, "company": "Build", "role": "Structural", "skills": "STAAD", "bio": ""},
    ]
    selected = dr.stage1_candidates(_sample_student(), pool, stage1_k=2)
    ids = [r["id"] for r in selected]
    # No duplicates, preserves original row objects, includes relevant rows and excludes unrelated ones
    assert len(ids) == len(set(ids))
    assert 1 in ids
    assert 2 in ids or 4 in ids
    assert 5 not in ids


def test_recommend_hybrid_empty_inputs():
    dr.clear_cache()
    transport, calls = _make_mock_transport()
    assert dr.recommend_hybrid(_sample_student(), [], transport=transport) == []
    assert dr.recommend_hybrid({"skills": "", "interests": "", "branch": ""}, _sample_alumni(), transport=transport) == []
    assert calls == []


def test_recommend_hybrid_caches_hits_and_busts_on_pool_change():
    dr.clear_cache()
    try:
        transport, calls = _make_mock_transport(
            score_by_alias={"C0": 3.6, "C1": 1.2},
            noul_by_key={"C0_role": 0.9, "C0_skills": 0.8},
        )
        student = _sample_student()
        pool = _sample_alumni()

        first = dr.recommend_hybrid(student, pool, top_n=5, transport=transport, this_year=2026)
        second = dr.recommend_hybrid(student, pool, top_n=5, transport=transport, this_year=2026)
        assert len(calls) == 1
        assert [r["alumnus"]["id"] for r in first] == [10, 11]
        assert [r["alumnus"]["id"] for r in second] == [10, 11]

        # Mutating returned copy must not corrupt cache
        first[0]["score"] = -999
        third = dr.recommend_hybrid(student, pool, top_n=5, transport=transport, this_year=2026)
        assert third[0]["score"] == 90
        assert len(calls) == 1

        # Changing candidate pool busts cache
        changed_pool = [pool[0]]
        fourth = dr.recommend_hybrid(student, changed_pool, top_n=5, transport=transport, this_year=2026)
        assert len(calls) == 2
        assert [r["alumnus"]["id"] for r in fourth] == [10]
    finally:
        dr.clear_cache()


def test_recommend_hybrid_does_not_cache_fallback_errors():
    dr.clear_cache()
    try:
        attempts = {"count": 0}
        good_transport, _ = _make_mock_transport(score_by_alias={"C0": 3.8, "C1": 0.5})

        def flaky_transport(payload):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise dr.DecisionsAPIError("HTTP 429 rate limited")
            return good_transport(payload)

        fb = dr.recommend_hybrid(_sample_student(), _sample_alumni(), top_n=5, transport=flaky_transport, this_year=2026)
        assert attempts["count"] == 1
        assert fb and all(r["source"] == "fallback" for r in fb)

        # Next call retries API because fallback was NOT cached
        ok = dr.recommend_hybrid(_sample_student(), _sample_alumni(), top_n=5, transport=flaky_transport, this_year=2026)
        assert attempts["count"] == 2
        assert ok[0]["source"] == "decisions"
        assert ok[0]["score"] == 95
    finally:
        dr.clear_cache()


def test_app_recommend_route_uses_hybrid_and_falls_back(tmp_path, monkeypatch):
    os.environ.setdefault("SECRET_KEY", "test-secret")
    import app as app_module
    from bootstrap_db import EMPTY_SCHEMA

    dr.clear_cache()
    try:
        db_file = str(tmp_path / "rec_route.db")
        conn = sqlite3.connect(db_file)
        conn.executescript(EMPTY_SCHEMA)
        conn.commit()
        conn.close()

        monkeypatch.setattr(app_module, "DB_PATH", db_file)
        app_module.app.config.update(DATABASE=db_file, WTF_CSRF_ENABLED=False, TESTING=True)
        app_module.ensure_schema()

        conn = sqlite3.connect(db_file)
        pw = generate_password_hash("password123")
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash, role, skills, interests, branch) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "Test Student", "student@test.local", pw, "student", "Python, SQL", "Machine Learning", "CSE"),
        )
        conn.execute(
            "INSERT INTO alumni_profiles (id, name, company, job_role, department, batch_year, skills, bio, verified) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (10, "Demo Mentor", "Acme AI", "ML Engineer", "Computer Science and Engineering", 2024, "Python, SQL, PyTorch", "Mentors ML students"),
        )
        conn.commit()
        conn.close()

        client = app_module.app.test_client()
        with client.session_transaction() as sess:
            sess["_user_id"] = "1"
            sess["_fresh"] = True

        # 1. Mocked live Decisions API success
        mock_transport, calls = _make_mock_transport(
            score_by_alias={"C0": 3.4},
            noul_by_key={"C0_role": 0.92, "C0_skills": 0.88, "C0_domain": 0.80},
        )
        monkeypatch.setattr(dr, "call_decisions_api", lambda payload, **_kw: mock_transport(payload))

        resp = client.get("/recommend")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert len(calls) == 1
        assert "Demo Mentor" in html
        assert "85% match" in html
        assert "Strong role or company alignment with your interests" in html

        # 2. Cached repeat request makes zero extra API calls
        resp_cached = client.get("/recommend")
        assert resp_cached.status_code == 200
        assert len(calls) == 1

        # 3. Clear cache + API failure falls back cleanly with HTTP 200 to recommend.py
        dr.clear_cache()

        def fail_api(_payload, **_kw):
            raise dr.DecisionsAPIError("simulated timeout")

        monkeypatch.setattr(dr, "call_decisions_api", fail_api)
        resp_fb = client.get("/recommend")
        assert resp_fb.status_code == 200
        fb_html = resp_fb.get_data(as_text=True)
        assert "Demo Mentor" in fb_html
        assert "% match" in fb_html
        assert "Shares skills:" in fb_html
    finally:
        dr.clear_cache()
