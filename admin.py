"""Admin pages: review scraped alumni, fix them, approve or reject them, discover
by university name, import JSON/CSV, and start a scrape from the website.

Hook it up in the main app (already done in app.py):

    from admin import bp as admin_bp
    app.register_blueprint(admin_bp)

Needs: Flask-Login set up with `login_manager.login_view = "auth.login"`, and
users that have a `.role` of "student", "alumni" or "admin".

Database: reads app.config["DATABASE"] if set, otherwise alumni.db next to the
app. Reads use the `alumni` view; the edit page writes to `alumni_profiles`
(the view cannot change name, department or batch year).
"""
import hmac
import os
import sqlite3
import threading
from contextlib import closing
from datetime import date
from functools import wraps
from urllib.parse import parse_qs, urlencode, urlparse

import requests
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

bp = Blueprint("admin", __name__, url_prefix="/admin")

# Values stored in alumni.verified. Search should only show APPROVED (1).
# Rejected rows are kept (not deleted) so a scraped name is not re-reviewed.
PENDING = 0
APPROVED = 1
REJECTED = -1
VIEWS = {"pending": PENDING, "approved": APPROVED, "rejected": REJECTED}

# A scrape that has been "running" this long was cut off (server restarted).
STALE_JOB_MINUTES = 15


def _db_path():
    return current_app.config.get("DATABASE") or os.path.join(current_app.root_path, "alumni.db")


def _connect():
    conn = sqlite3.connect(_db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def admin_required(view):
    """Log in first, then require the admin role."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if getattr(current_user, "role", None) != "admin":
            flash("That page is for admins only.", "error")
            return redirect(url_for("search.index"))
        return view(*args, **kwargs)

    return login_required(wrapped)


def _view_from(value):
    return value if value in VIEWS else "pending"


def _stats(conn):
    def one(sql):
        return conn.execute(sql).fetchone()[0]

    totals = {r["state"]: r["n"] for r in conn.execute(
        "SELECT COALESCE(verified, 0) AS state, COUNT(*) AS n FROM alumni GROUP BY state")}
    requests = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM mentorship_requests GROUP BY status")}
    return {
        "pending": totals.get(PENDING, 0),
        "approved": totals.get(APPROVED, 0),
        "rejected": totals.get(REJECTED, 0),
        "students": one("SELECT COUNT(*) FROM users WHERE role = 'student'"),
        "alumni_accounts": one("SELECT COUNT(*) FROM users WHERE role = 'alumni'"),
        "claimed": one("SELECT COUNT(*) FROM alumni_profiles WHERE user_id IS NOT NULL"),
        "req_pending": requests.get("pending", 0),
        "req_accepted": requests.get("accepted", 0),
        "req_rejected": requests.get("rejected", 0),
    }


def _expire_stale_jobs(conn):
    with conn:
        conn.execute(
            "UPDATE scrape_jobs SET status = 'failed', finished_at = datetime('now'), "
            "message = 'Interrupted (the server restarted or it took too long). Try again.' "
            "WHERE status IN ('queued', 'running') AND created_at < datetime('now', ?)",
            (f"-{STALE_JOB_MINUTES} minutes",))


def _format_job(row):
    """Add a human-readable label and is_web_url flag for display in admin.html."""
    item = dict(row)
    raw = item["url"] or ""
    if raw.startswith(("discover://", "xray://")):
        parsed = urlparse(raw)
        params = parse_qs(parsed.query)
        univ = (params.get("university") or [""])[0]
        parts = [univ]
        if params.get("department"):
            parts.append(params["department"][0])
        if params.get("company"):
            parts.append(params["company"][0])
        prefix = "LinkedIn X-Ray" if raw.startswith("xray://") else "Google Search"
        item["label"] = f"{prefix}: {' / '.join(p for p in parts if p)}"
        item["is_web_url"] = False
    else:
        item["label"] = raw
        item["is_web_url"] = raw.startswith(("http://", "https://"))
    return item


SORT_OPTIONS = {
    "name": "a.name COLLATE NOCASE",
    "newest": "a.id DESC",
    "completeness_desc": "COALESCE(a.confidence, 0) DESC, a.name COLLATE NOCASE",
    "completeness_asc": "COALESCE(a.confidence, 0) ASC, a.name COLLATE NOCASE",
    "batch_desc": "COALESCE(a.batch_year, 0) DESC, a.name COLLATE NOCASE",
    "batch_asc": "COALESCE(a.batch_year, 9999) ASC, a.name COLLATE NOCASE",
}

FILTER_OPTIONS = {
    "all": None,
    "claimed": "a.user_id IS NOT NULL",
    "linkedin": "(a.source_url LIKE '%linkedin.com%' OR a.source_url LIKE 'xray:%')",
    "uploaded": "(a.source_url LIKE 'upload:%' OR a.source_url = 'admin_upload')",
    "missing_dept": "COALESCE(a.department, '') = ''",
    "missing_year": "a.batch_year IS NULL",
}


# ---------------------------------------------------------------- dashboard
@bp.route("/")
@admin_required
def dashboard():
    view = _view_from(request.args.get("view"))
    q = request.args.get("q", "").strip()
    sort = request.args.get("sort", "name")
    if sort not in SORT_OPTIONS:
        sort = "name"
    source_filter = request.args.get("filter", "all")
    if source_filter not in FILTER_OPTIONS:
        source_filter = "all"
    order_by = SORT_OPTIONS[sort]

    where, args = "WHERE COALESCE(a.verified, 0) = ?", [VIEWS[view]]
    if FILTER_OPTIONS[source_filter]:
        where += f" AND {FILTER_OPTIONS[source_filter]}"
    if q:
        where += " AND (a.name LIKE ? OR a.company LIKE ? OR a.role LIKE ? OR a.department LIKE ?)"
        args += [f"%{q}%"] * 4
    page = max(request.args.get("page", 1, type=int), 1)

    with closing(_connect()) as conn:
        _expire_stale_jobs(conn)
        total = conn.execute(f"SELECT COUNT(*) FROM alumni a {where}", args).fetchone()[0]
        pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
        page = min(page, pages)
        rows = conn.execute(
            f"SELECT a.*, u.email AS claimant_email FROM alumni a "
            f"LEFT JOIN users u ON u.id = a.user_id {where} "
            f"ORDER BY {order_by} LIMIT ? OFFSET ?",
            args + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
        stats = _stats(conn)
        raw_jobs = conn.execute("SELECT * FROM scrape_jobs ORDER BY id DESC LIMIT 5").fetchall()

    jobs = [_format_job(j) for j in raw_jobs]
    scrape_active = any(j["status"] in ("queued", "running") for j in jobs)
    qargs = {
        "view": view,
        **({"q": q} if q else {}),
        **({"sort": sort} if sort != "name" else {}),
        **({"filter": source_filter} if source_filter != "all" else {}),
    }
    return render_template("admin.html", rows=rows, view=view, q=q, sort=sort, source_filter=source_filter,
                           stats=stats, jobs=jobs, scrape_active=scrape_active, total=total, page=page,
                           pages=pages, page_size=PAGE_SIZE, qargs=qargs)


PAGE_SIZE = 50   # profiles per page in the review lists


def _back(view):
    """Back to the review list, on the same page, sort, and filter the admin was on."""
    sort = request.form.get("sort", "name")
    source_filter = request.form.get("filter", "all")
    extra = {}
    if sort in SORT_OPTIONS and sort != "name":
        extra["sort"] = sort
    if source_filter in FILTER_OPTIONS and source_filter != "all":
        extra["filter"] = source_filter
    return redirect(url_for("admin.dashboard", view=view, page=request.form.get("page", type=int), **extra))


# ------------------------------------------------- approve / reject (one row)
@bp.route("/<int:alumni_id>/verify", methods=["POST"])
@admin_required
def verify(alumni_id):
    action = request.form.get("action")
    view = _view_from(request.form.get("view"))
    states = {"approve": APPROVED, "reject": REJECTED, "pending": PENDING}
    if action not in states:
        flash("Choose Approve, Reject or Move back to waiting.", "error")
        return _back(view)

    with closing(_connect()) as conn:
        person = conn.execute("SELECT id, name FROM alumni WHERE id = ?", (alumni_id,)).fetchone()
        if person is None:
            flash("That profile no longer exists.", "error")
            return _back(view)
        with conn:  # commits on success, rolls back on error
            conn.execute("UPDATE alumni SET verified = ? WHERE id = ?", (states[action], alumni_id))

    verb = {"approve": "Approved", "reject": "Rejected", "pending": "Moved back to waiting:"}[action]
    flash(f"{verb} {person['name']}.", "success")
    return _back(view)


# ------------------------------------------------------------ bulk actions
@bp.route("/bulk", methods=["POST"])
@admin_required
def bulk():
    action = request.form.get("action")
    view = _view_from(request.form.get("view"))
    states = {"approve": APPROVED, "reject": REJECTED, "pending": PENDING}
    ids = sorted({int(i) for i in request.form.getlist("ids") if i.isdigit()})

    if action not in states:
        flash("Choose an action first.", "error")
    elif not ids:
        flash("Tick at least one profile first.", "error")
    else:
        marks = ",".join("?" * len(ids))
        with closing(_connect()) as conn, conn:
            # Count first: SQLite reports 0 changed rows for updates that go through the view's trigger.
            count = conn.execute(f"SELECT COUNT(*) FROM alumni WHERE id IN ({marks})", ids).fetchone()[0]
            conn.execute(f"UPDATE alumni SET verified = ? WHERE id IN ({marks})", [states[action]] + ids)
        verb = {"approve": "Approved", "reject": "Rejected", "pending": "Moved back to waiting:"}[action]
        flash(f"{verb} {count} profile{'s' if count != 1 else ''}.", "success")
    return _back(view)


# ------------------------------------------------------------- edit a profile
FIELD_LIMITS = {"name": 120, "department": 120, "company": 120, "role": 120, "skills": 300, "bio": 600}


@bp.route("/<int:alumni_id>/edit", methods=["GET", "POST"])
@admin_required
def edit(alumni_id):
    view = _view_from(request.values.get("view"))
    with closing(_connect()) as conn:
        person = conn.execute("SELECT * FROM alumni_profiles WHERE id = ?", (alumni_id,)).fetchone()
        owner = (conn.execute("SELECT name, email FROM users WHERE id = ?", (person["user_id"],)).fetchone()
                 if person and person["user_id"] else None)
    if person is None:
        abort(404)

    form = {
        "name": person["name"] or (owner["name"] if owner else ""),
        "department": person["department"] or "",
        "batch_year": person["batch_year"] or "",
        "company": person["company"] or "",
        "role": person["job_role"] or "",
        "skills": person["skills"] or "",
        "bio": person["bio"] or "",
    }

    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in
                ("name", "department", "batch_year", "company", "role", "skills", "bio")}
        year = form["batch_year"]
        if not form["name"]:
            flash("A profile needs a name.", "error")
        elif any(len(form[k]) > limit for k, limit in FIELD_LIMITS.items()):
            flash("One of the fields is too long.", "error")
        elif year and not (year.isdigit() and len(year) == 4 and 1950 <= int(year) <= date.today().year + 6):
            flash("Batch year should be a 4-digit year like 2022 (or leave it empty).", "error")
        else:
            approve = request.form.get("action") == "save_approve"
            with closing(_connect()) as conn, conn:
                conn.execute(
                    "UPDATE alumni_profiles SET name = ?, department = ?, batch_year = ?, company = ?, "
                    "job_role = ?, skills = ?, bio = ?" + (", verified = 1" if approve else "") +
                    " WHERE id = ?",
                    (form["name"], form["department"] or None, int(year) if year else None,
                     form["company"] or None, form["role"] or None, form["skills"] or None,
                     form["bio"] or None, alumni_id))
            flash(f"Saved and approved {form['name']}." if approve else f"Saved {form['name']}.", "success")
            return redirect(url_for("admin.dashboard", view="approved" if approve else view))

    return render_template("admin_edit.html", person=person, form=form, view=view, owner=owner)


# --------------------------------- background worker (scrape / discover / xray)
def _mark_failed(db_path, job_id, message):
    with closing(sqlite3.connect(db_path, timeout=30)) as conn, conn:
        conn.execute("UPDATE scrape_jobs SET status = 'failed', message = ?, finished_at = datetime('now') "
                     "WHERE id = ?", (message[:500], job_id))


def _start_worker(db_path, job_id):
    """Run the job in a background thread so the page answers straight away."""

    def work():
        try:
            import scrape_alumni
            scrape_alumni.run_job(job_id, db_path)
        except Exception as exc:  # e.g. the scraper file could not be imported
            _mark_failed(db_path, job_id, f"Could not start the scraper: {exc}")

    threading.Thread(target=work, name=f"scrape-job-{job_id}", daemon=True).start()


def _dispatch_github_action(job_id: int, target_url: str) -> None:
    """Trigger .github/workflows/scrape.yml via GitHub workflow_dispatch."""
    repo = os.getenv("GITHUB_REPO", "").strip()
    token = os.getenv("GITHUB_TOKEN", "").strip()
    ref = os.getenv("GITHUB_REF", "main").strip()
    workflow = os.getenv("GITHUB_WORKFLOW_FILE", "scrape.yml").strip()

    resp = requests.post(
        f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"ref": ref, "inputs": {"job_id": str(job_id), "target": target_url}},
        timeout=15,
    )
    if resp.status_code not in (200, 201, 204):
        raise RuntimeError(f"GitHub dispatch failed ({resp.status_code}): {resp.text[:200]}")


def _queue_job(target_url, start_message):
    db_path = _db_path()
    with closing(_connect()) as conn:
        _expire_stale_jobs(conn)
        with conn:
            busy = conn.execute("SELECT 1 FROM scrape_jobs WHERE status IN ('queued', 'running')").fetchone()
            if busy:
                flash("A scrape or discovery job is already running. Wait for it to finish, then try again.", "error")
                return redirect(url_for("admin.dashboard"))
            job_id = conn.execute("INSERT INTO scrape_jobs (url) VALUES (?)", (target_url,)).lastrowid

    if os.getenv("GITHUB_REPO") and os.getenv("GITHUB_TOKEN"):
        try:
            _dispatch_github_action(job_id, target_url)
            with closing(sqlite3.connect(db_path, timeout=30)) as conn, conn:
                conn.execute("UPDATE scrape_jobs SET status = 'running' WHERE id = ?", (job_id,))
        except Exception as exc:
            _mark_failed(db_path, job_id, str(exc))
            flash(f"Could not start remote scrape: {exc}", "error")
            return redirect(url_for("admin.dashboard"))
    else:
        _start_worker(db_path, job_id)
    flash(start_message, "success")
    return redirect(url_for("admin.dashboard"))


@bp.route("/jobs/<int:job_id>/cancel", methods=["POST"])
@admin_required
def cancel_job(job_id):
    """Mark a stuck queued/running scrape job as failed so a new job can be started."""
    with closing(_connect()) as conn, conn:
        changed = conn.execute(
            "UPDATE scrape_jobs SET status = 'failed', message = 'Cancelled by admin.', "
            "finished_at = datetime('now') WHERE id = ? AND status IN ('queued', 'running')",
            (job_id,),
        ).rowcount
    if changed:
        flash("Job marked as failed. You can start a new scrape or discovery now.", "info")
    else:
        flash("That job is no longer running.", "info")
    return redirect(url_for("admin.dashboard"))


@bp.route("/api/scrape-callback", methods=["POST"])
def scrape_callback():
    """Receive scraped records from GitHub Actions and save them as pending profiles."""
    expected = os.getenv("SCRAPER_CALLBACK_TOKEN", "")
    auth = request.headers.get("Authorization", "")
    supplied = auth[7:].strip() if auth.startswith("Bearer ") else ""
    if not expected or not hmac.compare_digest(supplied, expected):
        abort(401)

    data = request.get_json(silent=True) or {}
    try:
        job_id = int(data["job_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "Invalid job_id"}), 400

    status = data.get("status")
    if status not in ("done", "failed"):
        return jsonify({"error": "Invalid status"}), 400

    pages = int(data.get("pages") or 0)
    found = int(data.get("found") or 0)
    message = str(data.get("message") or "")[:500]
    saved = 0

    if status == "done":
        import scrape_alumni
        raw_records = data.get("alumni") or []
        source_url = str(data.get("source_url") or "github_actions")
        cleaned = [p for p in (scrape_alumni.clean_record(r) for r in raw_records) if p]
        if cleaned:
            saved = scrape_alumni.save(cleaned, source_url, db_path=_db_path())
        if not message:
            message = f"Remote scrape finished: {pages} page(s), found {found}, saved {saved} new."

    with closing(_connect()) as conn, conn:
        conn.execute(
            "UPDATE scrape_jobs SET status = ?, pages = ?, found = ?, saved = ?, "
            "message = ?, finished_at = datetime('now') WHERE id = ?",
            (status, pages, found, saved, message, job_id),
        )
    return jsonify({"ok": True, "saved": saved})


@bp.route("/scrape", methods=["POST"])
@admin_required
def scrape():
    url = request.form.get("url", "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or len(url) > 500:
        flash("Paste a full web address, starting with https://", "error")
        return redirect(url_for("admin.dashboard"))
    return _queue_job(url, "Scrape started. New people will appear under Waiting when it finishes.")


@bp.route("/discover", methods=["POST"])
@admin_required
def discover():
    university = request.form.get("university", "").strip()
    department = request.form.get("department", "").strip()
    company = request.form.get("company", "").strip()

    if not university or len(university) > 160:
        flash("Enter a university or college name.", "error")
        return redirect(url_for("admin.dashboard"))

    params = {"university": university}
    if department:
        params["department"] = department[:120]
    if company:
        params["company"] = company[:120]

    try:
        pages = max(1, min(5, int(request.form.get("pages", 3))))
    except ValueError:
        pages = 3
    params["pages"] = str(pages)
    target = f"xray://?{urlencode(params)}"   # LinkedIn X-Ray is the only discovery method now
    return _queue_job(target, f"Searching for '{university}' alumni. New people will appear under Waiting when it finishes.")


@bp.route("/import", methods=["POST"])
@admin_required
def import_file():
    upload = request.files.get("file")
    if not upload or not upload.filename:
        flash("Choose a .json or .csv file to upload.", "error")
        return redirect(url_for("admin.dashboard"))

    try:
        import scrape_alumni
        added, skipped = scrape_alumni.import_from_file_content(
            upload.read(), upload.filename, db_path=_db_path(), source_label=f"upload:{upload.filename}"
        )
        flash(
            f"Imported {added} pending profile{'s' if added != 1 else ''} from {upload.filename} "
            f"(skipped {skipped} duplicate or invalid row{'s' if skipped != 1 else ''}).",
            "success",
        )
    except Exception as e:
        flash(f"Import failed: {e}", "error")
    return redirect(url_for("admin.dashboard"))
