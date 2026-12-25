# Recommender evaluation results

- Test students: **20**; alumni pool: **77** (admin-approved only, synthetic sample rows excluded)
- Labelers: **3**; labeled pairs with >= 2 ratings: **189**
- Relevance: mean label >= 1.0 (scale 0 = not useful, 1 = somewhat, 2 = very); k = 5

## Inter-labeler agreement

| Pair | Cohen's kappa | % agree | Pairs compared |
|---|---|---|---|
| labels_judge_a.csv vs labels_judge_b.csv | 0.83 | 92% | 189 |
| labels_judge_a.csv vs labels_judge_c.csv | 0.80 | 90% | 189 |
| labels_judge_b.csv vs labels_judge_c.csv | 0.79 | 90% | 189 |

(Rough guide: 0.41-0.60 moderate, 0.61-0.80 substantial, above 0.80 almost perfect.)

## Results at k = 5 (mean, 95% bootstrap CI over students)

| Method | P@5 | nDCG@5 | MAP@5 | Hit@5 | Coverage |
|---|---|---|---|---|---|
| Weighted recommender | 0.29 [0.15, 0.44] | 0.63 [0.46, 0.78] | 0.64 [0.43, 0.83] | 0.55 [0.35, 0.75] | 0.85 [0.65, 1.00] |
| Keyword search (app today) | 0.07 [0.00, 0.15] | 0.13 [0.00, 0.28] | 0.11 [0.00, 0.23] | 0.15 [0.00, 0.30] | 0.15 [0.00, 0.30] |
| Token-overlap baseline | 0.29 [0.15, 0.44] | 0.51 [0.33, 0.67] | 0.51 [0.31, 0.73] | 0.55 [0.35, 0.75] | 1.00 [1.00, 1.00] |
| TF-IDF (base paper 1) | 0.24 [0.11, 0.39] | 0.45 [0.29, 0.60] | 0.41 [0.22, 0.61] | 0.55 [0.30, 0.75] | 0.90 [0.75, 1.00] |
| TF-IDF + BERT (base paper 2) | 0.32 [0.18, 0.46] | 0.65 [0.51, 0.77] | 0.63 [0.45, 0.80] | 0.65 [0.45, 0.85] | 1.00 [1.00, 1.00] |
| Two-stage with Gemini (proposed) | 0.37 [0.21, 0.53] | 0.86 [0.71, 0.96] | 0.86 [0.68, 1.00] | 0.65 [0.45, 0.85] | 1.00 [1.00, 1.00] |

Unlabeled share of top-5 results (counted as not useful): Weighted recommender 0%, Keyword search (app today) 0%, Token-overlap baseline 0%, TF-IDF (base paper 1) 0%, TF-IDF + BERT (base paper 2) 0%, Two-stage with Gemini (proposed) 0%

## Paired difference: proposed (Gemini) minus baseline (95% bootstrap CI)

| Baseline | Metric | Difference | 95% CI | Students |
|---|---|---|---|---|
| Weighted recommender | P@5 | +0.08 | [+0.02, +0.15] (CI above 0) | 20 |
| Weighted recommender | nDCG@5 | +0.23 | [+0.10, +0.37] (CI above 0) | 15 |
| Weighted recommender | MAP@5 | +0.22 | [+0.06, +0.39] (CI above 0) | 14 |
| Weighted recommender | Hit@5 | +0.10 | [+0.00, +0.25] (CI includes 0) | 20 |
| Keyword search (app today) | P@5 | +0.30 | [+0.18, +0.43] (CI above 0) | 20 |
| Keyword search (app today) | nDCG@5 | +0.72 | [+0.53, +0.90] (CI above 0) | 15 |
| Keyword search (app today) | MAP@5 | +0.75 | [+0.57, +0.90] (CI above 0) | 14 |
| Keyword search (app today) | Hit@5 | +0.50 | [+0.30, +0.70] (CI above 0) | 20 |
| Token-overlap baseline | P@5 | +0.08 | [+0.01, +0.16] (CI above 0) | 20 |
| Token-overlap baseline | nDCG@5 | +0.35 | [+0.18, +0.54] (CI above 0) | 15 |
| Token-overlap baseline | MAP@5 | +0.34 | [+0.13, +0.57] (CI above 0) | 14 |
| Token-overlap baseline | Hit@5 | +0.10 | [+0.00, +0.25] (CI includes 0) | 20 |
| TF-IDF (base paper 1) | P@5 | +0.13 | [+0.04, +0.24] (CI above 0) | 20 |
| TF-IDF (base paper 1) | nDCG@5 | +0.41 | [+0.25, +0.58] (CI above 0) | 15 |
| TF-IDF (base paper 1) | MAP@5 | +0.45 | [+0.24, +0.66] (CI above 0) | 14 |
| TF-IDF (base paper 1) | Hit@5 | +0.10 | [+0.00, +0.25] (CI includes 0) | 20 |
| TF-IDF + BERT (base paper 2) | P@5 | +0.05 | [-0.02, +0.12] (CI includes 0) | 20 |
| TF-IDF + BERT (base paper 2) | nDCG@5 | +0.21 | [-0.02, +0.42] (CI includes 0) | 15 |
| TF-IDF + BERT (base paper 2) | MAP@5 | +0.23 | [-0.05, +0.49] (CI includes 0) | 14 |
| TF-IDF + BERT (base paper 2) | Hit@5 | +0.00 | [-0.15, +0.15] (CI includes 0) | 20 |

## Limitations to state in your report

- Small test set and small, mixed-source alumni pool; the CIs show how uncertain the numbers are.
- Relevance is judged by your three team members, not by real students/alumni.
- Only the top candidates from the compared methods were labeled (pooling); anything outside the pool counts as not useful.
