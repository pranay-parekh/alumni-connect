"""Re-implementations of the two base-paper methods, run on OUR alumni and OUR students.

Base paper 1: Ramadhan et al., bit-Tech 9(1), 2026  -> TF-IDF + cosine similarity, threshold > 0.1
Base paper 2: Sangeetha N et al., arXiv:2502.15223  -> TF-IDF + BERT hybrid

Stated differences from the papers (repeat these in your report):
  * Paper 1: English only, so no Indonesian lemma dictionary; our own short stopword list.
  * Paper 2: we average the two cosine SCORES (their vectors have different sizes), and use
    pretrained bert-large-uncased with mean pooling, with no fine-tuning.
"""
import math
import re
from collections import Counter
from functools import lru_cache

from nltk.stem import PorterStemmer

STOP = set("a an and are as at be by for from has have he her his i in is it its of on or our she "
           "that the their they this to was we were who with you your".split())
_stemmer = PorterStemmer()


def student_text(s):
    return " ".join([s["skills"], s["interests"], s["branch"]])


def alumni_text(a):
    return " ".join(str(a.get(k) or "") for k in ("skills", "role", "company", "department", "bio"))


def tokens(text):
    return [_stemmer.stem(w) for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP]


def tfidf_scores(student, pool):
    """Cosine similarity of the student to every alumnus. TF = count / length, IDF = log(N / df).
    As in paper 1, the vocabulary is fitted on the student and alumni documents together."""
    docs = [tokens(student_text(student))] + [tokens(alumni_text(a)) for a in pool]
    df = Counter(t for d in docs for t in set(d))

    def vector(d):
        v = {t: c / len(d) * math.log(len(docs) / df[t]) for t, c in Counter(d).items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    q = vector(docs[0])
    return {a["id"]: sum(w * q.get(t, 0.0) for t, w in vector(d).items())
            for a, d in zip(pool, docs[1:])}


@lru_cache(maxsize=1)
def _bert():
    import torch
    from transformers import AutoModel, AutoTokenizer
    name = "bert-large-uncased"
    return torch, AutoTokenizer.from_pretrained(name), AutoModel.from_pretrained(name).eval()


@lru_cache(maxsize=None)
def embed(text):
    """One unit-length vector per text (average of BERT's token vectors)."""
    torch, tok, model = _bert()
    batch = tok(text or " ", return_tensors="pt", truncation=True, max_length=256)
    with torch.no_grad():
        v = model(**batch).last_hidden_state[0].mean(dim=0)
    return tuple((v / v.norm()).tolist())


def _top(scores, top_n, minimum=None):
    keep = [(i, s) for i, s in scores.items() if minimum is None or s > minimum]
    return [i for i, _ in sorted(keep, key=lambda x: (-x[1], x[0]))[:top_n]]


def rank_tfidf(student, pool, top_n=20):
    return _top(tfidf_scores(student, pool), top_n, minimum=0.1)


def rank_hybrid(student, pool, top_n=20):
    lexical = tfidf_scores(student, pool)
    q = embed(student_text(student))
    return _top({a["id"]: (lexical[a["id"]] + sum(x * y for x, y in zip(q, embed(alumni_text(a))))) / 2
                 for a in pool}, top_n)


def rank_gemini(student, pool, top_n=20):
    """Proposed method, as the app runs it: local shortlist, then Gemini Decision 2 re-ranking.
    No fallback here, so an API failure stops the run and the two methods are never mixed.
    The alumnus's own name is removed from the bio before anything is sent."""
    from decisions_recommend import score_pool, stage1_candidates

    safe = []
    for a in pool:
        bio = a.get("bio") or ""
        for part in re.findall(r"\w+", a.get("name") or ""):
            if len(part) > 2:
                bio = re.sub(rf"\b{re.escape(part)}\b", "", bio, flags=re.I)
        safe.append({**a, "bio": bio})
    short = stage1_candidates(student, safe)
    results, _ = score_pool(student, short, top_n=top_n, timeout_s=60)
    return [r["alumnus"]["id"] for r in results]
