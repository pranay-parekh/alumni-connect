"""Simple text chat for accepted mentorship requests. The page asks for new messages every 5 seconds."""
import sqlite3
from contextlib import closing

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from rate_limit import is_limited, record_hit

bp = Blueprint("chat", __name__)


def _connect():
    conn = sqlite3.connect(current_app.config["DATABASE"], timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _chat_or_403(conn, request_id):
    """Only the student and the alumnus of an ACCEPTED request get in."""
    uid = int(current_user.id)
    row = conn.execute(
        "SELECT r.id, r.student_id, a.user_id AS alumni_user_id, a.name AS alumni_name, "
        "u.name AS student_name FROM mentorship_requests r "
        "JOIN alumni a ON a.id = r.alumni_id JOIN users u ON u.id = r.student_id "
        "WHERE r.id = ? AND r.status = 'accepted' AND a.verified = 1", (request_id,)).fetchone()
    if row is None or uid not in (row["student_id"], row["alumni_user_id"]):
        abort(403)
    return row


@bp.route("/chat/<int:request_id>")
@login_required
def room(request_id):
    with closing(_connect()) as conn:
        chat = _chat_or_403(conn, request_id)
    is_student = int(current_user.id) == chat["student_id"]
    other = chat["alumni_name"] if is_student else chat["student_name"]
    return render_template("chat.html", request_id=request_id, other=other, is_student=is_student)


@bp.route("/chat/<int:request_id>/messages", methods=["GET", "POST"])
@login_required
def messages(request_id):
    uid = int(current_user.id)
    with closing(_connect()) as conn, conn:
        _chat_or_403(conn, request_id)
        if request.method == "POST":
            body = request.form.get("body", "").strip()[:500]
            if not body:
                return jsonify(error="Write a message first."), 400
            if is_limited("chat", 30, 60, key=uid):
                return jsonify(error="Too many messages. Wait a minute."), 429
            record_hit("chat", 60, key=uid)
            conn.execute("INSERT INTO messages (request_id, sender_id, body) VALUES (?, ?, ?)",
                         (request_id, uid, body))
            return jsonify(ok=True), 201
        rows = conn.execute(
            "SELECT id, sender_id, body, created_at FROM messages "
            "WHERE request_id = ? AND id > ? ORDER BY id LIMIT 200",
            (request_id, request.args.get("after", 0, type=int))).fetchall()
        # The other person's messages that we are about to show count as read
        conn.executemany("UPDATE messages SET seen = 1 WHERE id = ? AND sender_id != ?",
                         [(r["id"], uid) for r in rows])
    return jsonify(messages=[{"id": r["id"], "body": r["body"], "at": r["created_at"],
                              "mine": r["sender_id"] == uid} for r in rows])


@bp.route("/chat/<int:request_id>/end", methods=["POST"])
@login_required
def end(request_id):
    with closing(_connect()) as conn, conn:
        _chat_or_403(conn, request_id)
        conn.execute("UPDATE mentorship_requests SET status = 'ended' WHERE id = ?", (request_id,))
    flash("Connection ended. The chat is closed for both of you.", "success")
    return redirect(url_for("connections.my_requests"))
