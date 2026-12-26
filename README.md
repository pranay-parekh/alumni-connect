# Alumni Connect

A Flask web application that helps university students discover relevant alumni, explore career paths, and request mentorship. Alumni can claim and manage their profiles, while administrators review imported and updated profiles before they appear to students.

## Features

- **Alumni search** — Filter approved alumni by name, company, role, skills, department, and batch year.
- **Two-stage recommendations** — Combines local candidate shortlisting (`recommend.py`) with **Gemini Decision 2** re-ranking (`decisions_recommend.py`) to surface explainable matches tailored to a student's skills, interests, and branch.
- **Mentorship workflow** — Students send mentorship requests; alumni can accept, reject, or pause incoming requests.
- **Profile claiming & admin moderation** — Alumni claim existing profiles and submit updates for approval. Admins approve, edit, reject, or erase profiles and review removal requests.
- **Alumni discovery & scraping** — `scrape_alumni.py` supports local HTML parsing, Gemini extraction, and Serper X-Ray discovery with mandatory admin review before publishing.
- **Privacy controls** — Built-in privacy notice, JSON personal-data export, password-confirmed account deletion, profile visibility toggles, and a public profile-removal request form.

## Tech Stack

- **Backend:** Python 3.10+, Flask, Flask-Login, Flask-WTF, SQLite
- **AI / Recommendations:** Google Gemini Decisions API (`gemini-decision-2`), weighted local recommender
- **Scraping:** Playwright, BeautifulSoup, Requests, Google GenAI SDK (`google-genai`), Pydantic
- **Frontend:** Jinja2 templates, vanilla CSS & JavaScript
- **Testing & Evaluation:** pytest, NumPy, Matplotlib, NLTK, PyTorch, Hugging Face Transformers (`bert-large-uncased` baseline)

## Project Structure

```text
alumni-connect/
├── app.py                   # Flask app factory, routes, startup wiring
├── recommend.py             # Local weighted recommender & shortlist builder
├── decisions_recommend.py   # Two-stage Gemini Decision 2 re-ranker
├── admin.py                 # Admin moderation blueprint
├── privacy.py               # Privacy notice, export, deletion, removal requests
├── rate_limit.py            # Simple request rate limiting
├── bootstrap_db.py          # SQLite schema initialization
├── make_admin.py            # CLI to create or reset an admin account
├── scrape_alumni.py         # Alumni discovery and extraction CLI
├── templates/               # Jinja2 HTML templates
├── static/                  # CSS (style.css, privacy.css) and JS (main.js)
├── tests/                   # Automated pytest suite (60 tests)
├── evaluation/              # 6-method offline evaluation toolkit & outputs
│   ├── baselines.py         # TF-IDF, TF-IDF + BERT, and Gemini rankers
│   ├── common.py            # Shared pool loader & ranking wrappers
│   ├── make_label_sheet.py  # Generates pooled student–alumni label sheets
│   ├── evaluate.py          # Computes P@k, nDCG@k, MAP@k, Hit@k, CIs, charts
│   ├── students_eval_v2.csv # 20-student cross-branch evaluation set
│   └── output/              # Label sheets, judge labels, results & charts
├── Procfile                 # Gunicorn entrypoint
├── requirements.txt         # Core app dependencies
└── requirements-dev.txt     # App + dev/test/plot dependencies
```

## Quick Start

### 1. Create a virtual environment and install dependencies

**Windows (PowerShell):**
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**macOS / Linux:**
```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
```

### 2. Configure environment variables

Create a `.env` file in the project root (never commit it). Generate a secret key with:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `SECRET_KEY` | Yes | — | Flask session & CSRF signing key |
| `GEMINI_API_KEY` | For Gemini features | — | Enables Decision 2 re-ranking and Gemini scraping |
| `DECISIONS_MODEL` | No | `gemini-decision-2` | Model used by `decisions_recommend.py` |
| `SERPER_API_KEY` | For `--xray` | — | Enables Serper search discovery in `scrape_alumni.py` |
| `PRIVACY_CONTACT` | No | `""` | Contact email shown on the privacy notice |
| `BEHIND_PROXY` | No | unset | Set when deployed behind a reverse proxy (e.g., Render) |

Optional scraper tuning variables: `SCRAPE_MODE` (`auto`), `GEMINI_MODEL` (`gemini-4-hydrogen`), `GEMINI_FALLBACK_MODEL`, `XRAY_ROLES`, `XRAY_EXCLUDE`, `XRAY_BATCH` (`10`), `XRAY_TIMEOUT_SECONDS` (`150`), and `GEMINI_TRIES` (`2`).

### 3. Run the app

```bash
python app.py
```

Open <http://127.0.0.1:5000>. On first start, `bootstrap_db.py` initializes `alumni.db` if it does not already exist. Register as a student or alumnus, or create an admin account:

```bash
python make_admin.py
```

## Scraping & Importing Alumni

All imported profiles start unapproved and must be reviewed in the Admin dashboard before becoming visible to students.

```bash
python scrape_alumni.py --help
python scrape_alumni.py --local https://example.edu/alumni
python scrape_alumni.py --gemini https://example.edu/alumni
python scrape_alumni.py --xray "Example University" --dept "Computer Science"
```

## Privacy Controls

- **Signed-in users (`/privacy`):** export their account, profile, and mentorship requests as JSON, or delete their account after password confirmation. Deleting a student account deletes their sent requests; deleting an alumnus account removes their login and clears profile details.
- **Alumni visibility:** hide profiles from search/recommendations or pause incoming mentorship requests.
- **Public removal requests:** anyone can request removal of a profile from the site footer without an account. Pending removal requests immediately hide the profile from students until an admin erases the profile or declines the request.

## Testing

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Current test suite: **60 passing tests** covering claiming, privacy controls, recommendations, Decision 2 re-ranking, and UI routes.

You can also run the local weighted recommender standalone:

```bash
python recommend.py
```

## Evaluation

See [evaluation/README.md](evaluation/README.md) for the full workflow. The evaluation toolkit compares 6 methods on **20 cross-branch students** (`students_eval_v2.csv`) and **77 admin-approved alumni** (189 pooled pairs, `k = 5`).

Evaluation dependencies (in addition to `requirements-dev.txt`):

```bash
python -m pip install nltk transformers torch --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple
```

### Summary of results at `k = 5`

From [evaluation/output/results/summary.md](evaluation/output/results/summary.md):

| Method | P@5 | nDCG@5 | MAP@5 | Hit@5 | Coverage |
| --- | --- | --- | --- | --- | --- |
| Keyword search (app today) | 0.07 [0.00, 0.15] | 0.13 [0.00, 0.28] | 0.11 [0.00, 0.23] | 0.15 [0.00, 0.30] | 0.15 [0.00, 0.30] |
| TF-IDF (base paper 1) | 0.24 [0.11, 0.39] | 0.45 [0.29, 0.60] | 0.41 [0.22, 0.61] | 0.55 [0.30, 0.75] | 0.90 [0.75, 1.00] |
| Token-overlap baseline | 0.29 [0.15, 0.44] | 0.51 [0.33, 0.67] | 0.51 [0.31, 0.73] | 0.55 [0.35, 0.75] | 1.00 [1.00, 1.00] |
| Weighted recommender | 0.29 [0.15, 0.44] | 0.63 [0.46, 0.78] | 0.64 [0.43, 0.83] | 0.55 [0.35, 0.75] | 0.85 [0.65, 1.00] |
| TF-IDF + BERT (base paper 2) | 0.32 [0.18, 0.46] | 0.65 [0.51, 0.77] | 0.63 [0.45, 0.80] | 0.65 [0.45, 0.85] | 1.00 [1.00, 1.00] |
| **Two-stage with Gemini (proposed)** | **0.37 [0.21, 0.53]** | **0.86 [0.71, 0.96]** | **0.86 [0.68, 1.00]** | **0.65 [0.45, 0.85]** | **1.00 [1.00, 1.00]** |

*Notes:*
- Several underrepresented branches in the 20-student stress test had no matching approved alumni in the 77-alumni pool, capping `P@5` across all methods while `nDCG@5` and `MAP@5` reflect ranking quality where matches exist.
- The 189 pooled pairs were scored blind by three AI judges calibrated against the authors' 50-pair majority labels (Cohen's kappa `0.44` on the original rubric, `0.48` on the tightened rubric; inter-judge mean kappa `0.81`). Because both the judges and the proposed re-ranker use Google Gemini models, inter-judge agreement is not independent human agreement.

## Deployment

A `Procfile` is included for Gunicorn (`web: gunicorn app:app`). Set `SECRET_KEY` (and `BEHIND_PROXY=1` behind a reverse proxy) in your hosting environment. Install `gunicorn` alongside `requirements.txt` (it is listed in `requirements-dev.txt`), and attach persistent storage for `alumni.db` if the host filesystem is ephemeral.

### Optional: Offload Scraping to GitHub Actions

When `GITHUB_REPO` and `GITHUB_TOKEN` are set on the web server, clicking **Scrape** (`/admin/scrape`) or **Discover** (`/admin/discover`) dispatches `.github/workflows/scrape.yml` via GitHub's `workflow_dispatch` API instead of running a local background thread. The workflow runs `scripts/gh_scrape_runner.py` (with Playwright/Chromium) and POSTs scraped records back to `/admin/api/scrape-callback`. If either variable is unset, the app falls back to the local worker thread.

**Web host environment variables:**

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `GITHUB_REPO` | Yes (for remote) | — | Target repository in `owner/repo` format |
| `GITHUB_TOKEN` | Yes (for remote) | — | Fine-grained PAT with **Actions: Read and write** |
| `GITHUB_REF` | No | `main` | Branch or ref used when dispatching the workflow |
| `GITHUB_WORKFLOW_FILE` | No | `scrape.yml` | Workflow filename under `.github/workflows/` |
| `SCRAPER_CALLBACK_TOKEN` | Yes (for remote) | — | Shared Bearer token verifying callback POSTs |

**GitHub Actions repository secrets:**

- `APP_BASE_URL` — Public base URL of the deployed web app (e.g., `https://alumni-connect.onrender.com`)
- `SCRAPER_CALLBACK_TOKEN` — Must match the web host's `SCRAPER_CALLBACK_TOKEN`
- `GEMINI_API_KEY` — Enables Gemini extraction in the remote runner
- `SERPER_API_KEY` — Enables LinkedIn X-Ray discovery in the remote runner
