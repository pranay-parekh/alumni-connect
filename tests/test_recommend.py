"""Unit tests for recommend.py (pure functions: no Flask, no database).  Run:  pytest -q"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from recommend import recommend, score_one  # noqa: E402

CSE = "Computer Science and Engineering"


def alum(**kw):
    base = {"name": "A", "role": "", "company": "", "skills": "", "department": "", "batch_year": 2022, "bio": ""}
    return {**base, **kw}


def test_shared_skills_and_branch_alias():
    me = {"skills": "Python, SQL", "interests": "", "branch": "CSE"}
    score, reasons, ok = score_one(me, alum(skills="Python, SQL, Excel", department=CSE), this_year=2026)
    assert ok and score >= 60
    assert any("Shares skills" in r for r in reasons) and any("Same branch" in r for r in reasons)


def test_recent_batch_alone_is_never_a_match():
    me = {"skills": "", "interests": "", "branch": ""}
    assert score_one(me, alum(batch_year=2025), this_year=2026)[2] is False


def test_java_does_not_match_javascript():
    me = {"skills": "Java", "interests": "", "branch": ""}
    assert score_one(me, alum(skills="JavaScript, React"), this_year=2026)[2] is False


def test_abbreviation_ml_matches_ml_engineer_both_ways():
    ml_alum = alum(role="ML Engineer")
    long_alum = alum(role="Machine Learning Engineer")
    for interest in ("ML", "machine learning"):
        me = {"skills": "", "interests": interest, "branch": ""}
        assert score_one(me, ml_alum, this_year=2026)[2], interest
        assert score_one(me, long_alum, this_year=2026)[2], interest


def test_electronics_does_not_match_electrical():
    me = {"skills": "", "interests": "", "branch": "ECE"}
    assert score_one(me, alum(department="Electrical and Electronics Engineering"), this_year=2026)[2] is False


def test_recommend_orders_best_first_and_limits_to_top_n():
    me = {"skills": "Python, SQL", "interests": "data analyst", "branch": "CSE"}
    people = [alum(name="weak", skills="Python"),
              alum(name="strong", role="Data Analyst", skills="Python, SQL", department=CSE)]
    people += [alum(name=f"x{i}", skills="Python") for i in range(10)]
    top = recommend(me, people, top_n=3, this_year=2026)
    assert len(top) == 3 and top[0]["alumnus"]["name"] == "strong"


def test_sparse_skills_fallback_matches_role_and_bio_at_reduced_credit():
    me = {"skills": "Python, SQL", "interests": "", "branch": ""}
    exact = alum(name="Exact", skills="Python, SQL")
    fallback = alum(name="Fallback", role="Python Developer", bio="Writes SQL pipelines", skills="")
    s_exact, r_exact, ok1 = score_one(me, exact, this_year=2026)
    s_fb, r_fb, ok2 = score_one(me, fallback, this_year=2026)
    assert ok1 and ok2
    assert s_exact > s_fb > 0
    assert any("Role/bio mentions skills" in r for r in r_fb)


def test_cross_field_interest_match_and_partial_credit():
    me = {"skills": "", "interests": "machine learning engineer", "branch": ""}
    split_alum = alum(name="Split", role="Software Engineer", bio="Works on machine learning models")
    score, reasons, ok = score_one(me, split_alum, this_year=2026)
    assert ok and score >= 30
    assert any("Matches your interest" in r for r in reasons)


def test_idf_downweights_generic_terms_vs_domain_terms():
    me = {"skills": "", "interests": "clinical research, data analysis", "branch": ""}
    # Build a pool where "data" and "analysis" are common, while "clinical" and "research" are rare
    pool = [alum(name=f"Data{i}", role="Data Analyst", bio="data analysis") for i in range(12)]
    clinical = alum(name="ClinicalPro", role="Clinical Research Associate", bio="trials")
    pool.append(clinical)
    ranked = recommend(me, pool, top_n=5, this_year=2026)
    assert ranked[0]["alumnus"]["name"] == "ClinicalPro"


def test_branch_and_recency_never_outrank_career_role_match():
    me = {"skills": "Python", "interests": "machine learning", "branch": "CSE"}
    same_branch_only = alum(name="SameBranch", role="Associate Consultant", company="EY",
                            department=CSE, batch_year=2025, skills="")
    role_match_no_dept = alum(name="MLMatch", role="Machine Learning Engineer", company="Acme",
                              department="", batch_year=2019, skills="")
    ranked = recommend(me, [same_branch_only, role_match_no_dept], top_n=2, this_year=2026)
    assert ranked[0]["alumnus"]["name"] == "MLMatch"
    assert ranked[0]["score"] > ranked[1]["score"]
