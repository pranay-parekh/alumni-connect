# Gemini Decisions API Prototype Evaluation

- Mode: **`hybrid`** | Stage-1 top-`20` union | `k = 5` | Model: `gemini-decision-2` | Reasons: `True`
- Test students: **5** | Alumni pool: **372** (non-rejected, synthetic sample rows excluded)
- Consensus labeled pairs (>=2 raters): **50**
- Relevance: mean human label >= 1.0 (0=no, 1=somewhat, 2=very); baselines use full-pool IDF before rerank filtering.

## Aggregate metrics (k = 5)

| Method | P@5 | nDCG@5 | MRR | Unlabeled@5 |
|---|---:|---:|---:|---:|
| Weighted recommender | 0.720 | 0.755 | 1.000 | 28% |
| Token-overlap baseline | 0.840 | 0.794 | 1.000 | 8% |
| Keyword search (app today) | 0.640 | 0.554 | 0.650 | 12% |
| Gemini Decisions (hybrid) | 0.800 | 0.777 | 0.900 | 20% |

## Paired delta: Gemini Decisions minus baseline

| Baseline | Delta P@5 | Delta nDCG@5 | Delta MRR |
|---|---:|---:|---:|
| Weighted recommender | +0.080 | +0.022 | -0.100 |
| Token-overlap baseline | -0.040 | -0.016 | -0.100 |
| Keyword search (app today) | +0.160 | +0.223 | +0.250 |

## API usage & cost

- Batches / HTTP calls: **5**
- Candidates scored: **162**
- Total input tokens: **67,710**
- Total output tokens: **0**
- Total latency: **3423 ms** (avg 685 ms/student)
- Estimated Paid-tier cost: **$0.006771**

## Per-student metrics (k = 5)

| Student | Method | P@5 | nDCG@5 | MRR | Unlabeled@5 |
|---|---|---:|---:|---:|---:|
| S01 | recommender | 0.600 | 0.629 | 1.000 | 40% |
| S01 | token_overlap | 0.800 | 0.719 | 1.000 | 20% |
| S01 | keyword_search | 0.600 | 0.518 | 0.500 | 20% |
| S01 | decisions_hybrid | 0.600 | 0.595 | 1.000 | 40% |
| S02 | recommender | 0.600 | 0.687 | 1.000 | 40% |
| S02 | token_overlap | 0.800 | 0.761 | 1.000 | 0% |
| S02 | keyword_search | 0.400 | 0.382 | 0.250 | 20% |
| S02 | decisions_hybrid | 0.800 | 0.809 | 1.000 | 20% |
| S03 | recommender | 0.400 | 0.592 | 1.000 | 60% |
| S03 | token_overlap | 0.600 | 0.670 | 1.000 | 20% |
| S03 | keyword_search | 0.600 | 0.460 | 0.500 | 20% |
| S03 | decisions_hybrid | 0.800 | 0.707 | 0.500 | 20% |
| S04 | recommender | 1.000 | 0.905 | 1.000 | 0% |
| S04 | token_overlap | 1.000 | 0.865 | 1.000 | 0% |
| S04 | keyword_search | 0.600 | 0.577 | 1.000 | 0% |
| S04 | decisions_hybrid | 0.800 | 0.799 | 1.000 | 20% |
| S05 | recommender | 1.000 | 0.960 | 1.000 | 0% |
| S05 | token_overlap | 1.000 | 0.952 | 1.000 | 0% |
| S05 | keyword_search | 1.000 | 0.834 | 1.000 | 0% |
| S05 | decisions_hybrid | 1.000 | 0.975 | 1.000 | 0% |

## Stage-1 recall & candidate counts

| Student | Stage-1 cands | Labeled in Stage-1 | Relevant (label>=1) recalled | Recall |
|---|---:|---:|---:|---:|
| S01 | 31 | 9/9 | 7/7 | 100% |
| S02 | 42 | 14/14 | 10/10 | 100% |
| S03 | 29 | 8/8 | 6/6 | 100% |
| S04 | 32 | 11/11 | 9/9 | 100% |
| S05 | 28 | 8/8 | 7/7 | 100% |
| **Total** | — | — | **39/39** | **100%** |

## Hybrid overlap & newly surfaced unlabeled top-5 candidates

| Student | Labeled in pool | Decisions top-5 labeled | Unlabeled top-5 IDs |
|---|---:|---:|---|
| S01 | 9 | 3/5 | 464, 479 |
| S02 | 14 | 4/5 | 360 |
| S03 | 8 | 4/5 | 473 |
| S04 | 11 | 4/5 | 375 |
| S05 | 8 | 5/5 | (none) |

### Non-PII details of unlabeled top-5 picks

| Student | Rank | ID | Score | Conf | Role | Company | Dept | Skills | Reasons |
|---|---:|---:|---:|---:|---|---|---|---|---|
| S01 | 2 | 464 | 85 | 0.73 | Sr. Machine Learning Engineer | Apple |  | Machine Learning, Software Engineering | Strong role or company alignment with your interests; Relevant technical or domain skill overlap; Matches your broader domain or academic background |
| S01 | 5 | 479 | 71 | 0.77 | Data Analyst | Mili |  | Data Analysis, Artificial Intelligence | Strong role or company alignment with your interests; Relevant technical or domain skill overlap; Matches your broader domain or academic background; Recent graduate (batch of 2026) |
| S02 | 3 | 360 | 80 | 0.75 | React Developer |  |  |  | Strong role or company alignment with your interests; Relevant technical or domain skill overlap; Matches your broader domain or academic background |
| S03 | 1 | 473 | 91 | 0.76 | Business Analyst | Regions Bank |  | SQL, Tableau, Python, Business Analysis, Data-Driven Insights | Strong role or company alignment with your interests; Relevant technical or domain skill overlap; Matches your broader domain or academic background |
| S04 | 4 | 375 | 88 | 0.73 | Group Product Manager | PayPal |  | Product Management, Program Management, Project Management, Cloud Security | Strong role or company alignment with your interests; Relevant technical or domain skill overlap; Matches your broader domain or academic background |

## Caveats

- Small test set (n = 5 students, 50 labeled pairs); treat deltas as directional, not statistically decisive.
- `hybrid` mode scores the union of Stage-1 heuristic top-K candidates per student; unlabeled top-k candidates count as 0 in P@k/nDCG@k, so interpret metrics alongside `Unlabeled@k` and inspect the unlabeled table above.
