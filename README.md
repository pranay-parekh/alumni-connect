# Alumni Connect

Alumni Connect is a Flask web app that helps students find alumni, explore career paths, and request mentorship. Alumni can claim and update profiles, while admins review profiles before they appear in search.

## Features

- Search approved alumni by name, company, role, skills, department, and graduation year.
- Get explainable alumni recommendations based on a student's skills, interests, and branch.
- Send mentorship requests and let alumni accept or reject them.
- Let alumni claim a profile and submit updates for review.
- Give admins tools to review profiles and manage alumni data.
- Store users, profiles, and requests in SQLite.

## Requirements

- Python 3.10 or newer
- pip

## Run locally

From the project folder, create and activate a virtual environment:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

On macOS or Linux, use:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install the packages:

```bash
python -m pip install -r requirements.txt
```

Create a `.env` file in the project folder and add a private Flask secret key. Generate a key with:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Put the generated value in `.env`:

```dotenv
SECRET_KEY=paste-your-generated-value-here
```

Keep `.env` private and do not commit it. The app requires `SECRET_KEY` to start. When `alumni.db` is missing, startup restores it from `alumni_demo_backup.db` if that backup is available; otherwise it creates an empty database.

Start the app:

```bash
python app.py
```

Then open <http://127.0.0.1:5000> in your browser. Use **Create account** to register as a student or alumnus. New alumni profiles need admin approval before appearing in search.

## Admin account

Create or reset an admin account after the database has been initialized:

```bash
python make_admin.py
```

The script asks for an email and password in the terminal. Keep admin credentials private.

## Alumni data and scraping

The app can run without scraping API keys. To use the scraper's Gemini mode, add `GEMINI_API_KEY` to `.env`. To use alumni discovery with `--xray`, add `SERPER_API_KEY`. Scraping may contact external websites and services.

Examples:

```bash
python scrape_alumni.py --help
python scrape_alumni.py --local https://example.edu/alumni
python scrape_alumni.py --gemini https://example.edu/alumni
python scrape_alumni.py --xray "Example University" --dept "Computer Science"
```

Review and approve imported profiles in the admin area before they are visible to users. `seed_demo_data.py` can add clearly labeled sample profiles for a local demo.

## Tests

Run the automated tests with:

```bash
python -m pytest -q
```

The recommender can also be run on its own:

```bash
python recommend.py
```

## Evaluation toolkit

The `evaluation/` folder contains scripts for recommendation evaluation, scraper checks, and exploratory data analysis. See [evaluation/README.md](evaluation/README.md) for instructions.

## Deployment

The repository includes a `Procfile` for Gunicorn and `requirements-deploy.txt` for deployment dependencies. Set `SECRET_KEY` in the hosting environment. Since the app uses SQLite, configure persistent storage for `alumni.db` if the host's filesystem is temporary.
