"""Chat: only the two people on an accepted request can use it."""
from test_privacy import ALUMNA, ADMIN, STUDENT, client, path, q  # noqa: F401  (path is a fixture)
import sqlite3


def make_request(path, status):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO mentorship_requests (id, student_id, alumni_id, message, status) VALUES (1,?,10,'hi',?)",
                 (STUDENT, status))
    conn.commit()
    conn.close()


def test_chat_closed_until_accepted(path):
    make_request(path, "pending")
    assert client(STUDENT).get("/chat/1").status_code == 403


def test_both_sides_can_talk_and_others_cannot(path):
    make_request(path, "accepted")
    assert client(STUDENT).post("/chat/1/messages", data={"body": "Hello"}).status_code == 201
    got = client(ALUMNA).get("/chat/1/messages").get_json()["messages"]
    assert got[0]["body"] == "Hello" and got[0]["mine"] is False
    assert client(ALUMNA).get(f"/chat/1/messages?after={got[0]['id']}").get_json()["messages"] == []
    assert client(ALUMNA).get("/chat/1").status_code == 200
    assert b"/chat/1" in client(STUDENT).get("/requests").data
    assert client(ADMIN).get("/chat/1/messages").status_code == 403
    assert client(STUDENT).post("/chat/1/messages", data={"body": "  "}).status_code == 400
    assert b"Hello" in client(STUDENT).get("/privacy/export").data


def test_deleting_account_deletes_chat(path):
    make_request(path, "accepted")
    client(STUDENT).post("/chat/1/messages", data={"body": "Hello"})
    client(STUDENT).post("/privacy/delete-account", data={"confirm": "1", "password": "password123"})
    assert q(path, "SELECT * FROM messages") == []


def test_unread_count_clears_after_reading(path):
    make_request(path, "accepted")
    client(STUDENT).post("/chat/1/messages", data={"body": "Hello"})
    assert b"(1 new)" in client(ALUMNA).get("/requests").data
    assert b"new)" not in client(STUDENT).get("/requests").data
    client(ALUMNA).get("/chat/1/messages")
    assert b"new)" not in client(ALUMNA).get("/requests").data


def test_either_side_can_end_the_chat(path):
    make_request(path, "accepted")
    assert client(ADMIN).post("/chat/1/end").status_code == 403
    assert client(ALUMNA).post("/chat/1/end").status_code == 302
    assert client(STUDENT).get("/chat/1/messages").status_code == 403
    page = client(STUDENT).get("/requests").data
    assert b"Ended" in page and b"alum@example.com" not in page


def test_only_the_sender_can_withdraw_a_pending_request(path):
    make_request(path, "pending")
    client(ALUMNA).post("/requests/1/withdraw")
    assert len(q(path, "SELECT * FROM mentorship_requests")) == 1
    client(STUDENT).post("/requests/1/withdraw")
    assert q(path, "SELECT * FROM mentorship_requests") == []
