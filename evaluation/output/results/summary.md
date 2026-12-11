# Recommender evaluation results

- Test students: **5**; alumni pool: **343** (all non-rejected scraped profiles, synthetic sample rows excluded)
- Labelers: **3**; labeled pairs with >= 2 ratings: **50**
- Relevance: mean label >= 1.0 (scale 0 = not useful, 1 = somewhat, 2 = very); k = 5

## Inter-labeler agreement

| Pair | Cohen's kappa | % agree | Pairs compared |
|---|---|---|---|
| labels_pranay.csv vs labels_adipta.csv | 0.35 | 58% | 50 |
| labels_pranay.csv vs labels_pathikrit.csv | 0.59 | 74% | 50 |
| labels_adipta.csv vs labels_pathikrit.csv | 0.62 | 78% | 50 |

(Rough guide: 0.41-0.60 moderate, 0.61-0.80 substantial, above 0.80 almost perfect.)

## Results at k = 5 (mean, 95% bootstrap CI over students)

| Method | P@5 | nDCG@5 | Hit@5 | Coverage |
|---|---|---|---|---|
| Weighted recommender | 0.76 [0.64, 0.88] | 0.79 [0.70, 0.88] | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] |
| Keyword search (app today) | 0.76 [0.64, 0.88] | 0.71 [0.60, 0.82] | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] |
| Token-overlap baseline | 0.92 [0.84, 1.00] | 0.85 [0.79, 0.90] | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] |

Unlabeled share of top-5 results (counted as not useful): Weighted recommender 0%, Keyword search (app today) 0%, Token-overlap baseline 0%

## Paired difference: recommender minus baseline (95% bootstrap CI)

| Baseline | Metric | Difference | 95% CI | Students |
|---|---|---|---|---|
| Keyword search (app today) | P@5 | +0.00 | [-0.16, +0.20] (CI includes 0) | 5 |
| Keyword search (app today) | nDCG@5 | +0.09 | [-0.02, +0.21] (CI includes 0) | 5 |
| Keyword search (app today) | Hit@5 | +0.00 | [+0.00, +0.00] (CI includes 0) | 5 |
| Token-overlap baseline | P@5 | -0.16 | [-0.20, -0.08] (CI below 0) | 5 |
| Token-overlap baseline | nDCG@5 | -0.05 | [-0.11, +0.00] (CI includes 0) | 5 |
| Token-overlap baseline | Hit@5 | +0.00 | [+0.00, +0.00] (CI includes 0) | 5 |

## Limitations to state in your report

- Small test set and small, mixed-source alumni pool; the CIs show how uncertain the numbers are.
- Relevance is judged by your three team members, not by real students/alumni.
- Only the top candidates from the three methods were labeled (pooling); anything outside the pool counts as not useful.
