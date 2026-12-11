"""Alumni recommender (v2): explainable, IDF-weighted score with sparse-field fallback (no ML).

Each alumnus earns points across four transparent components (0-100 scale), and we
show the top N together with human-readable reasons:

    skills           up to 40   shared skills (full credit on alumnus.skills; 0.7x fallback on role/bio)
    career interests up to 35   IDF-weighted match across combined role/company/skills/bio text
    branch           up to 15   same department / branch (capped when no skill/interest matches)
    batch recency    up to 10   recent graduates score higher (only added when skill/interest matches)

Design improvements over v1:
  1. Sparse-skills fallback: when an alumnus has no populated skills field (common in scraped
     records), student skills are matched against role + bio at 0.7x credit.
  2. Cross-field interest matching: interests match against combined role + company + skills + bio
     tokens with partial credit for multi-word phrases, rather than all-or-nothing per single field.
  3. Lightweight IDF weighting: rare/domain-specific tokens (e.g. clinical, embedded, cybersecurity)
     carry more weight than generic tokens (e.g. data, engineer), reducing cross-domain noise.
  4. Branch/recency cap: a branch-only match is capped below skill/interest matches so an
     unrelated same-branch alumnus cannot outrank a true career-role match.

This file has no Flask code, so you can test it on its own:  python recommend.py
"""
import math
import re
from collections import Counter
from datetime import date

WEIGHTS = {"skills": 40, "interests": 35, "branch": 15, "batch": 10}
SKILL_CAP = 3                # sharing this many skills earns the full skills score
SKILL_FALLBACK_FACTOR = 0.7  # credit multiplier when a skill is matched in role/bio instead of skills
PARTIAL_IDF_THRESHOLD = 0.45 # minimum IDF share of a multi-word interest required for partial credit
BRANCH_ONLY_CAP = 15         # branch-only matches never outrank a genuine skill/interest match
RECENT_YEARS = 10            # batch recency fades to 0 after this many years

# Short forms students type  ->  words found in a department name
BRANCH_ALIASES = {
    "cse": "computer science", "cs": "computer science", "it": "information technology",
    "ece": "electronics communication", "eee": "electrical electronics",
    "me": "mechanical", "mech": "mechanical", "civil": "civil",
}
STOPWORDS = {"and", "the", "for", "with", "of", "in", "at", "an", "to", "or"}

# Abbreviations spelled out before matching, on BOTH the student and the alumnus side, so
# "ML" in a student's interests matches "Machine Learning Engineer" (and the other way round).
ABBREVIATIONS = {
    "ml": "machine learning", "ai": "artificial intelligence", "dl": "deep learning",
    "nlp": "natural language processing", "sde": "software engineer", "swe": "software engineer",
    "js": "javascript", "hr": "human resources", "qa": "quality assurance",
}


# ------------------------------------------------------------------ helpers
def _stem(word):
    """Crude stemmer: keep the first 5 letters, so developer ~ development,
    analyst ~ analytics, engineer ~ engineering, security ~ secure.
    Short words (java, sql, react) are left alone, so java != javascript."""
    return word[:5] if len(word) > 5 else word


def _words(text, stem=True):
    """'Data Analyst at Acme' -> {'data', 'analy', 'acme'}"""
    found = re.findall(r"[a-z0-9+#]+", (text or "").lower())
    if stem:   # spell out abbreviations (not for department names, which have BRANCH_ALIASES)
        found = [part for w in found for part in ABBREVIATIONS.get(w, w).split()]
    return {(_stem(w) if stem else w) for w in found if w not in STOPWORDS}


def _items(text):
    """'Python, SQL; Data analysis' -> [('Python', {'pytho'}), ('SQL', {'sql'}), ...]"""
    out = []
    for part in re.split(r"[,;/\n]", text or ""):
        part = part.strip()
        if part and _words(part):
            out.append((part, _words(part)))
    return out


def _phrase_match(a, b):
    """True if one phrase's words are all inside the other's ('react' ~ 'react.js').
    'java' does NOT match 'javascript' because we compare whole words."""
    return bool(a) and bool(b) and (a <= b or b <= a)


def _dept_words(text):
    cleaned = (text or "").strip().lower()
    if cleaned in BRANCH_ALIASES:
        return _words(BRANCH_ALIASES[cleaned], stem=False)
    return _words(cleaned, stem=False)   # no stemming: electronics must not match electrical


def _get(row, key):
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def _profile_words(alumnus):
    """Combined stemmed token set across role, company, skills and bio."""
    combined = set()
    for k in ("role", "company", "skills", "bio"):
        combined |= _words(str(_get(alumnus, k) or ""))
    return combined


def compute_idf(alumni):
    """Compute smoothed IDF weights log((N + 1) / (df + 1)) + 1.0 over the alumni pool.
    Rare domain terms score higher than ubiquitous generic words like 'engineer' or 'data'."""
    n = len(alumni)
    if n == 0:
        return {}
    df = Counter()
    for a in alumni:
        tokens = _profile_words(a) | _words(str(_get(a, "department") or ""))
        for tok in tokens:
            df[tok] += 1
    return {tok: math.log((n + 1) / (cnt + 1)) + 1.0 for tok, cnt in df.items()}


def _idf_weight(tok, idf):
    if not idf:
        return 1.0
    # Unseen query tokens get the maximum IDF in the corpus (rare/specific)
    return idf.get(tok, max(idf.values(), default=1.0))


def _phrase_idf(words, idf):
    return sum(_idf_weight(w, idf) for w in words)


# ------------------------------------------------------------------ scoring
def score_one(student, alumnus, this_year=None, idf=None):
    """Return (score out of 100, list of reasons, has_real_match)."""
    this_year = this_year or date.today().year
    points, reasons = 0.0, []

    # 1. Shared skills: full credit on alumnus.skills, 0.7x fallback on role + bio
    student_skills = _items(_get(student, "skills"))
    alumni_skills = _items(_get(alumnus, "skills"))
    fallback_words = _words(str(_get(alumnus, "role") or "")) | _words(str(_get(alumnus, "bio") or ""))

    exact_skills, fallback_skills = [], []
    skill_credit = 0.0
    if student_skills:
        skill_idfs = [_phrase_idf(w, idf) for _, w in student_skills]
        # Normalize denominator by the top-SKILL_CAP highest-IDF student skills
        top_denom = sum(sorted(skill_idfs, reverse=True)[:min(len(student_skills), SKILL_CAP)]) or 1.0
        for (name, w), w_idf in zip(student_skills, skill_idfs):
            if any(_phrase_match(w, aw) for _, aw in alumni_skills):
                exact_skills.append(name)
                skill_credit += w_idf
            elif w <= fallback_words:
                fallback_skills.append(name)
                skill_credit += SKILL_FALLBACK_FACTOR * w_idf
        if skill_credit > 0:
            ratio = min(1.0, skill_credit / top_denom)
            points += WEIGHTS["skills"] * ratio
            if exact_skills:
                reasons.append("Shares skills: " + ", ".join(exact_skills))
            if fallback_skills:
                reasons.append("Role/bio mentions skills: " + ", ".join(fallback_skills))

    # 2. Career interests: IDF-weighted match across combined role/company/skills/bio text
    interests = _items(_get(student, "interests"))
    combined_profile = _profile_words(alumnus)
    matched_interests = []
    if interests and combined_profile:
        interest_idfs = [_phrase_idf(w, idf) for _, w in interests]
        total_interest_idf = sum(interest_idfs) or 1.0
        earned_interest_idf = 0.0
        for (name, w), w_idf in zip(interests, interest_idfs):
            overlap = w & combined_profile
            if not overlap:
                continue
            overlap_idf = _phrase_idf(overlap, idf)
            frac = overlap_idf / w_idf if w_idf else 0.0
            if w <= combined_profile:
                matched_interests.append(name)
                earned_interest_idf += w_idf
            elif len(w) > 1 and frac >= PARTIAL_IDF_THRESHOLD:
                matched_interests.append(name)
                earned_interest_idf += overlap_idf
        if earned_interest_idf > 0:
            points += WEIGHTS["interests"] * min(1.0, earned_interest_idf / total_interest_idf)
            reasons.append("Matches your interest in " + ", ".join(matched_interests))

    has_content_match = bool(exact_skills or fallback_skills or matched_interests)

    # 3. Same branch / department
    mine, theirs = _dept_words(_get(student, "branch")), _dept_words(_get(alumnus, "department"))
    branch_match = _phrase_match(mine, theirs)
    if branch_match:
        points += WEIGHTS["branch"]
        reasons.append("Same branch: " + str(_get(alumnus, "department")))

    has_real_match = has_content_match or branch_match

    # 4. Batch recency (only added when a skill or interest matched, so branch+recency
    #    never outranks an alumnus with an actual career-role or skill match)
    year = _get(alumnus, "batch_year")
    if has_content_match and isinstance(year, int) and year > 1900:
        age = max(0, this_year - year)
        points += WEIGHTS["batch"] * max(0.0, 1 - age / RECENT_YEARS)
        if age <= 5:
            reasons.append(f"Recent graduate (batch of {year})")

    if not has_content_match and branch_match:
        points = min(points, BRANCH_ONLY_CAP)

    return round(points), reasons, has_real_match


def recommend(student, alumni, top_n=5, this_year=None):
    """Rank approved alumni for one student. Returns a list of
    {"alumnus": row, "score": int, "reasons": [str, ...]}, best first."""
    idf = compute_idf(alumni)
    results = []
    for a in alumni:
        score, reasons, ok = score_one(student, a, this_year, idf=idf)
        if ok:
            results.append({"alumnus": a, "score": score, "reasons": reasons})
    results.sort(key=lambda r: (-r["score"], -(_get(r["alumnus"], "batch_year") or 0),
                                str(_get(r["alumnus"], "name") or "").lower()))
    return results[:top_n]


# ------------------------------------------------------------------ self-test
if __name__ == "__main__":
    me = {"skills": "Python, SQL, Java", "interests": "data analyst", "branch": "CSE"}
    people = [
        {"name": "Asha", "role": "Data Analyst", "company": "Acme", "skills": "Python, SQL, Excel",
         "department": "Computer Science and Engineering", "batch_year": 2023, "bio": ""},
        {"name": "Ravi", "role": "Python Backend Developer", "company": "Zed", "skills": "",
         "department": "Mechanical", "batch_year": 2024, "bio": "Builds SQL pipelines"},
        {"name": "Meera", "role": "Clinical Coordinator", "company": "IQVIA", "skills": "",
         "department": "Pharmacology", "batch_year": 2022, "bio": ""},
    ]
    for r in recommend(me, people, this_year=2026):
        print(f"{r['alumnus']['name']:6} {r['score']:3}%  {r['reasons']}")