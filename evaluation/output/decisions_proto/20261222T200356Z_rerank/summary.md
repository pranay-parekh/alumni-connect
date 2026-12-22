# Gemini Decisions API Prototype Evaluation

- Mode: **`rerank`** | `k = 5` | Model: `gemini-decision-2` | Reasons: `True`
- Test students: **5** | Alumni pool: **343** (non-rejected, synthetic sample rows excluded)
- Consensus labeled pairs (>=2 raters): **50**
- Relevance: mean human label >= 1.0 (0=no, 1=somewhat, 2=very); baselines use full-pool IDF before rerank filtering.

## Aggregate metrics (k = 5)

| Method | P@5 | nDCG@5 | MRR | Unlabeled@5 |
|---|---:|---:|---:|---:|
| Weighted recommender | 0.840 | 0.854 | 1.000 | 0% |
| Token-overlap baseline | 0.920 | 0.849 | 1.000 | 0% |
| Keyword search (app today) | 0.760 | 0.709 | 0.867 | 0% |
| Gemini Decisions API | 0.960 | 0.941 | 1.000 | 0% |

## Paired delta: Gemini Decisions minus baseline

| Baseline | Delta P@5 | Delta nDCG@5 | Delta MRR |
|---|---:|---:|---:|
| Weighted recommender | +0.120 | +0.088 | +0.000 |
| Token-overlap baseline | +0.040 | +0.093 | +0.000 |
| Keyword search (app today) | +0.200 | +0.233 | +0.133 |

## API usage & cost

- Batches / HTTP calls: **5**
- Candidates scored: **50**
- Total input tokens: **20,925**
- Total output tokens: **0**
- Total latency: **2296 ms** (avg 459 ms/student)
- Estimated Paid-tier cost: **$0.002093**

## Per-student metrics (k = 5)

| Student | Method | P@5 | nDCG@5 | MRR | Unlabeled@5 |
|---|---|---:|---:|---:|---:|
| S01 | recommender | 0.800 | 0.741 | 1.000 | 0% |
| S01 | token_overlap | 1.000 | 0.841 | 1.000 | 0% |
| S01 | keyword_search | 0.800 | 0.834 | 1.000 | 0% |
| S01 | decisions | 1.000 | 0.948 | 1.000 | 0% |
| S02 | recommender | 0.800 | 0.867 | 1.000 | 0% |
| S02 | token_overlap | 0.800 | 0.761 | 1.000 | 0% |
| S02 | keyword_search | 0.600 | 0.525 | 0.333 | 0% |
| S02 | decisions | 1.000 | 0.964 | 1.000 | 0% |
| S03 | recommender | 0.600 | 0.797 | 1.000 | 0% |
| S03 | token_overlap | 0.800 | 0.823 | 1.000 | 0% |
| S03 | keyword_search | 0.800 | 0.774 | 1.000 | 0% |
| S03 | decisions | 0.800 | 0.930 | 1.000 | 0% |
| S04 | recommender | 1.000 | 0.905 | 1.000 | 0% |
| S04 | token_overlap | 1.000 | 0.865 | 1.000 | 0% |
| S04 | keyword_search | 0.600 | 0.577 | 1.000 | 0% |
| S04 | decisions | 1.000 | 0.889 | 1.000 | 0% |
| S05 | recommender | 1.000 | 0.960 | 1.000 | 0% |
| S05 | token_overlap | 1.000 | 0.952 | 1.000 | 0% |
| S05 | keyword_search | 1.000 | 0.834 | 1.000 | 0% |
| S05 | decisions | 1.000 | 0.977 | 1.000 | 0% |

## Caveats

- Small test set (n = 5 students, 50 labeled pairs); treat deltas as directional, not statistically decisive.
- `rerank` mode scores only the 50 pooled labeled pairs; it measures ranking precision/ordering, not recall of unlabeled alumni.
