"""Part of the alumni scraper (moved out of scrape_alumni.py)."""
import re
import time
from typing import Optional
from scraper_common import (_text, clean_record)


# ==============================================================================
# Discovery: LinkedIn X-Ray Snippets via Serper (google.serper.dev)
# ==============================================================================
_STAFF_ROLE_WORDS = (
    "professor", "lecturer", "vice chancellor", "vice-chancellor", "pro vice",
    "dean", "registrar", "faculty", "librarian", "lab assistant", "teaching assistant",
    "head of department", "director of admissions", "placement officer",
    "controller of examinations", "exam cell",
)
_STUDENT_ROLE_WORDS = (
    "student", "undergraduate", "postgraduate", "pursuing", "aspiring", "fresher", "intern at",
)
_ORG_NAME_WORDS = (
    "university", "college", "school of", "department of", "institute of", "faculty of",
    "alumni association", "placement cell", "club", "official",
)


def _has_word(words, text: str) -> bool:
    """True if any word/phrase appears as a WHOLE word ('hod' must not match 'methodology')."""
    return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words)


def _norm_tokens(text: str) -> set[str]:
    stop = {"of", "and", "the", "in", "at", "for", "m", "s"}
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1 and w not in stop}


def _acronym(university: str) -> str:
    """'Sri Krishna College of Engineering and Technology' -> 'skcet' (needs 3+ real words)."""
    words = [w for w in re.findall(r"[A-Za-z]+", university or "") if w.lower() not in {"of", "and", "the", "for", "in"}]
    return "".join(w[0] for w in words).lower() if len(words) >= 3 else ""


def _mentions_university(text: str, university: str) -> bool:
    """True if the text names this exact university (or its acronym), not a similar-sounding one
    such as 'Sri Krishna College of TECHNOLOGY' when we asked for '... of ENGINEERING and Technology'."""
    norm = lambda t: " ".join(re.findall(r"[a-z0-9]+", (t or "").lower().replace("&", " and ")))
    acr = _acronym(university)
    return norm(university) in norm(text) or bool(acr and re.search(rf"\b{acr}\b", norm(text)))


_CURRENT_STUDENT_RE = (
    r"\b\d(?:st|nd|rd|th)\s+year\b|\bfinal[- ]year\b|\bpre-?final\b|"
    r"\bpursuing\s+(?:my\s+|a\s+|an\s+|the\s+)?(?:integrated\s+)?"
    r"(?:m\.?\s?tech|b\.?\s?tech|b\.?\s?e\b|m\.?\s?e\b|mba|master|bachelor|ph\.?d|diploma|degree)"
)


def _same_org(text: Optional[str], university: str) -> bool:
    """True if `text` is basically the university's own name (e.g. working AT the university)."""
    if not text or not university:
        return False
    t_toks, u_toks = _norm_tokens(text), _norm_tokens(university)
    if not t_toks or not u_toks:
        return False
    overlap = len(t_toks & u_toks)
    return overlap >= min(2, len(u_toks)) and (overlap / len(t_toks) >= 0.5 or overlap / len(u_toks) >= 0.6)


_DEPT_PATTERNS = [
    (r"\b(computer science(?:\s+and\s+(?:engineering|networking))?|\bcse\b)", "Computer Science and Engineering"),
    (r"\b(data science(?:s)?(?:\s+and\s+analytics)?)", "Data Science and Analytics"),
    (r"\b(information technology|\bit\b\s+engineering)", "Information Technology"),
    (r"\b(electrical(?:,|\s+and)?\s+electronics(?:\s+and\s+communications?)?(?:\s+engineering)?|\beee\b)", "Electrical and Electronics Engineering"),
    (r"\b(electronics(?:\s+and\s+communication)?(?:\s+engineering)?|\bece\b)", "Electronics and Communication Engineering"),
    (r"\b(mechanical(?:\s+engineering)?)", "Mechanical Engineering"),
    (r"\b(automotive\s+engineering)", "Automotive Engineering"),
    (r"\b(civil\s+engineering)", "Civil Engineering"),
    (r"\b(aerospace\s+engineering)", "Aerospace Engineering"),
    (r"\b(biotechnology)", "Biotechnology"),
    (r"\b(food\s+technology)", "Food Technology"),
    (r"\b(pharmaceutics|pharmacy|pharma\b)", "Pharmacy"),
    (r"\b(mba\b|business\s+administration|management\s+studies)", "Management"),
    # General fields (kept last so the specific patterns above win)
    (r"\b(chemical\s+engineering)", "Chemical Engineering"),
    (r"\b(architecture)", "Architecture"),
    (r"\b(commerce|accounting|accountancy)\b", "Commerce and Finance"),
    (r"\b(law|llb|llm)\b", "Law"),
    (r"\b(medicine|mbbs|nursing)\b", "Medicine and Health Sciences"),
    (r"\b(economics)", "Economics"),
    (r"\b(?:fashion|interior|graphic|industrial|product|ux|ui)\s+design\b|\bdesign\s+(?:school|studies)\b", "Design"),
]

_SKILL_KEYWORDS = [
    ("Python", r"\bpython\b"),
    ("Java", r"\bjava\b"),
    ("JavaScript", r"\bjavascript\b"),
    ("Node.js", r"\bnode\.?\s*js\b"),
    ("React", r"\breact(?:\.?js)?\b"),
    ("SQL", r"\b(?:oracle\s+sql|mysql|postgresql|sql)\b"),
    ("C++", r"c\+\+"),
    ("DevOps", r"\bdevops\b"),
    ("Machine Learning", r"\bmachine\s+learning\b|\bml\b"),
    ("Data Science", r"\bdata\s+science\b"),
    ("Data Analysis", r"\bdata\s+analy(?:sis|tics|st)\b"),
    ("AI", r"\bai\b|artificial\s+intelligence"),
    ("Cloud", r"\b(?:aws|azure|gcp|cloud)\b"),
    ("Docker", r"\bdocker\b"),
    ("Product Management", r"\bproduct\s+(?:manager|management|owner)\b"),
    ("Cybersecurity", r"\bcyber\s*security\b"),
    ("VLSI", r"\bvlsi\b"),
    ("R&D", r"\br&d\b"),
    ("Marketing", r"\bmarketing\b"),
    ("Finance", r"\bfinance\b|\bfinancial\b"),
    ("Sales", r"\bsales\b"),
    ("QA", r"\bquality\s+assurance\b|\bqa\b"),
]


_EDU_WORDS = (
    r"\b(?:education|b\.?\s?tech|b\.?\s?e|m\.?\s?tech|bachelor\w*|master\w*|b\.?\s?sc|m\.?\s?sc|mba|phd|"
    r"diploma|degree|graduat\w*|class\s+of|batch\s+of|alumn\w*|university|college|institute)\b"
)


def _education_windows(text: str) -> list[str]:
    """Pieces of text that start at an education word (B.Tech, University, 'Class of'...).
    Departments and years are only trusted here, so a job title like 'Mechanical Design
    Engineer' or a job date like 'Since 2019' is not mistaken for the degree."""
    text = text or ""
    return [text[m.start(): m.start() + 140] for m in re.finditer(_EDU_WORDS, text, flags=re.I)]


_DEPT_ALIASES = {
    "cse": "Computer Science and Engineering", "cs": "Computer Science and Engineering",
    "computer science": "Computer Science and Engineering",
    "computer science engineering": "Computer Science and Engineering",
    "it": "Information Technology", "ece": "Electronics and Communication Engineering",
    "eee": "Electrical and Electronics Engineering", "mech": "Mechanical Engineering",
    "mechanical": "Mechanical Engineering", "civil": "Civil Engineering", "mba": "Management",
}
for _pat, _label in _DEPT_PATTERNS:
    _DEPT_ALIASES[_label.lower()] = _label


def canonical_department(value) -> Optional[str]:
    """'CSE', 'Dept. of Computer Science & Engineering' -> one spelling, so the search filter
    does not show the same department three times. Unknown names are kept exactly as written."""
    text = _text(value)
    if not text:
        return None
    key = text.lower().replace("&", " and ").replace(".", "").replace(",", " ")
    key = re.sub(r"\b(?:department|dept)\s+of\b", " ", key)
    key = re.sub(r"\s+", " ", key).strip()
    return _DEPT_ALIASES.get(key, text)


def _extract_department(text: str) -> Optional[str]:
    for window in _education_windows(text):
        low = window.lower()
        for pat, label in _DEPT_PATTERNS:
            if re.search(pat, low):
                return label
    return None


def _extract_skills(text: str) -> Optional[str]:
    low = (text or "").lower()
    found = []
    for label, pat in _SKILL_KEYWORDS:
        if re.search(pat, low) and label not in found:
            found.append(label)
            if len(found) >= 5:
                break
    return ", ".join(found) if found else None


def _extract_grad_year(text: str) -> Optional[str]:
    """Prefer the end year of a degree range ('2021 - 2025' -> '2025'), only near education words."""
    windows = _education_windows(text)
    for window in windows:
        rng = re.search(r"\b(19[89]\d|20[0-3]\d)\s*[-\u2013\u2014]\s*(19[89]\d|20[0-3]\d)\b", window)
        if rng:
            return rng.group(2)
    for window in windows:
        single = re.search(r"\b(19[89]\d|20[0-3]\d)\b", window)
        if single:
            return single.group(1)
    for window in windows:            # "... College of Engineering '27" = class of 2027
        short = re.search(r"['\u2019]((?:0\d|[123]\d))\b", window)
        if short:
            return str(2000 + int(short.group(1)))
    return None


def _is_university_employee_in_snippet(snippet: str, university: str) -> bool:
    """Detect current/primary employment AT the university inside the snippet text."""
    if not snippet or not university:
        return False
    u_toks = _norm_tokens(university)
    if not u_toks:
        return False
    # Check "Experience: <University>" or "<University> ... Present"
    exp_match = re.search(r"Experience\s*[:;]\s*([^·\n]{3,90})", snippet, flags=re.I)
    if exp_match and _same_org(exp_match.group(1), university):
        return True
    # Check "<University> ... Present" (current staff at the university)
    for m in re.finditer(r"([^·\n]{5,90})\bPresent\b", snippet, flags=re.I):
        if _same_org(m.group(1), university):
            return True
    acr = _acronym(university)
    if acr and re.search(rf"(?:\bat\b|@)\s*{acr}\b", snippet, flags=re.I):
        return True
    # Check "Consultant to ... <University>" or "Professor. <University>"
    for m in re.finditer(r"\b(associate\s+professor|assistant\s+professor|professor|lecturer|legal\s+consultant\s+to|academician)\b", snippet, flags=re.I):
        window = snippet[max(0, m.start() - 60): m.end() + 90]
        if _same_org(window, university):
            return True
    return False


def _supported_department(gemini_dept: Optional[str], snippet: str, default: Optional[str]) -> Optional[str]:
    """Gemini sometimes GUESSES a department (e.g. 'Computer Science' from 'College of Engineering').
    Use a department only if the snippet really says it; otherwise the department the admin searched for."""
    found = _extract_department(snippet)
    if found:
        return found
    if gemini_dept:
        generic = {"engineering", "science", "sciences", "technology", "department", "studies"}
        words = _norm_tokens(gemini_dept) - generic
        if words and all(w in snippet.lower() for w in words):
            return gemini_dept
    return default


def _reject_reason(person: dict, university: str, raw_snippet: str = "") -> Optional[str]:
    """Why this person is NOT a working alumnus (None = looks like a real alumnus).
    Filters out current students, university staff/faculty, and official department/club pages."""
    name = (person.get("name") or "").strip()
    role = (person.get("role") or "").strip()
    company = (person.get("company") or "").strip()
    bio = f"{person.get('bio') or ''} {raw_snippet or ''}".strip()

    name_l, role_l, bio_l = name.lower(), role.lower(), bio.lower()

    # 1. Official school/club/university pages posing as profiles
    if _has_word(_ORG_NAME_WORDS, name_l) or _same_org(name, university):
        return "official page"

    # 2. Current students: role or snippet says "Student at ...", "4th year", "pursuing ...",
    #    or the graduation year (2027, '27) is still in the future
    if _has_word(_STUDENT_ROLE_WORDS, role_l):
        return "student"
    if re.search(r"\bstudent\s+at\b", bio_l):
        return "student"
    if re.search(_CURRENT_STUDENT_RE, f"{role_l} {bio_l}"):
        return "student"
    this_year = time.localtime().tm_year
    for y in (str(person.get("batch_year") or ""), _extract_grad_year(bio) or ""):
        if y.isdigit() and int(y) > this_year:
            return "student (not graduated yet)"

    # 3. Faculty / university administration / academicians
    if _has_word(_STAFF_ROLE_WORDS, role_l) or "academician" in (company or "").lower():
        return "university staff"
    if re.search(r"\b(professor|vice[ -]chancellor|assistant professor|associate professor|lecturer|dean)\s+(at|in|·|\.)", bio_l):
        return "university staff"

    # 4. Current employer (or parsed role) is the university itself
    acr = _acronym(university)
    if _same_org(company, university) or _same_org(role, university) or (acr and company.lower() == acr):
        return "works at the university"
    if _is_university_employee_in_snippet(bio, university):
        return "works at the university"

    # 5. Need at least a real role or an external company
    if not role and not company:
        return "no job details"
    return None


def _is_actual_alumni(person: dict, university: str, raw_snippet: str = "") -> bool:
    return _reject_reason(person, university, raw_snippet) is None


def _count(stats: Optional[dict], reason: str) -> None:
    if stats is not None:
        stats[reason] = stats.get(reason, 0) + 1


def _parse_linkedin_snippets_fallback(
    items: list[dict], university: str, default_dept: Optional[str] = None, stats: Optional[dict] = None
) -> list[dict]:
    """Parse 'Name - Role - Company | LinkedIn' titles & snippets directly if Gemini is unavailable."""
    people = []
    for item in items:
        title = (item.get("title") or "").strip()
        link = (item.get("link") or "").strip()
        snippet = (item.get("snippet") or "").strip()

        clean_title = re.sub(r"\s*[|\u2013\u2014-]\s*LinkedIn\s*$", "", title, flags=re.I).strip()
        # Split title ONLY on dashes (' - ', ' – ', ' — ') so pipe-separated skills don't overwrite company
        dash_parts = [p.strip() for p in re.split(r"\s+[-\u2013\u2014]\s+", clean_title) if p.strip()]
        if not dash_parts:
            continue

        name = dash_parts[0]
        raw_role = dash_parts[1] if len(dash_parts) >= 2 else None
        company = dash_parts[2] if len(dash_parts) >= 3 else None

        # Keep first segment of pipe-separated headline as role (e.g. "Software Engineer | Backend Developer")
        role = raw_role.split("|")[0].strip() if raw_role else None

        # Extract company from "@ Company" or "at Company" inside role/headline
        if role:
            m_at = re.search(r"\s+(?:@|at)\s+([^|·]{2,60})$", role, flags=re.I)
            if m_at:
                cand = m_at.group(1).strip().rstrip(". ")
                if cand and not _same_org(cand, university):
                    company = cand
                    role = role[:m_at.start()].strip()

        # Also check snippet for "Experience: Company" or "at Company" if company is still missing or truncated
        if not company or company.endswith("...") or _same_org(company, university):
            exp_m = re.search(r"Experience\s*[:;]\s*([^·\n|]{2,60})", snippet, flags=re.I)
            if exp_m:
                cand = exp_m.group(1).strip().rstrip(". ")
                if cand and not _same_org(cand, university) and not re.match(r"^(?:executive|intern|student)\b", cand, re.I):
                    company = cand
            if not company or company.endswith("..."):
                at_m = re.search(r"\b(?:at|@)\s+([A-Z][A-Za-z0-9&.,'\- ]{1,50}?)(?:\s*[·\n|]|\.\s|$)", snippet)
                if at_m:
                    cand = at_m.group(1).strip().rstrip(". ")
                    if cand and not _same_org(cand, university):
                        company = cand

        if company and company.endswith("..."):
            company = company.rstrip(". ").strip()

        combined_text = f"{title} {snippet}"
        dept = default_dept or _extract_department(combined_text)
        skills = _extract_skills(combined_text)
        grad_year = _extract_grad_year(snippet)

        rec = clean_record({
            "name": name,
            "role": role,
            "company": company,
            "department": dept,
            "batch_year": grad_year,
            "skills": skills,
            "bio": snippet[:280] if snippet else None,
            "profile_url": link or None,
        })
        if not rec:
            continue
        reason = _reject_reason(rec, university, raw_snippet=snippet)
        if reason:
            _count(stats, reason)
        else:
            people.append(rec)
    return people


