import os
import hmac
import sqlite3
from functools import wraps
from flask import (
    Flask,
    request,
    jsonify,
    render_template,
    abort,
    redirect,
    url_for,
    session,
)

app = Flask(__name__)

# Secret key signs the session cookie. Persisted to the data volume so logins
# survive container restarts/redeploys. Override with KANBAN_SECRET if desired.
DB_PATH = os.environ.get("KANBAN_DB", "/data/kanban.db")

AUTH_USER = os.environ.get("KANBAN_USER", "turlough")
AUTH_PASS = os.environ.get("KANBAN_PASS", "")


def _load_secret():
    secret = os.environ.get("KANBAN_SECRET")
    if secret:
        return secret
    path = os.path.join(os.path.dirname(DB_PATH) or ".", ".secret_key")
    try:
        with open(path, "r") as f:
            data = f.read().strip()
            if data:
                return data
    except FileNotFoundError:
        pass
    secret = os.urandom(32).hex()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(secret)
        os.chmod(path, 0o600)
    except OSError:
        pass
    return secret


app.secret_key = _load_secret()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,  # served only over HTTPS via nginx
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,  # 30 days
)


def _check_credentials(username, password):
    user_ok = hmac.compare_digest(username or "", AUTH_USER)
    pass_ok = hmac.compare_digest(password or "", AUTH_PASS)
    return user_ok and pass_ok


@app.before_request
def require_auth():
    if request.path == "/healthz":
        return None
    if request.endpoint in ("login", "static"):
        return None
    if not AUTH_PASS:
        return None
    if session.get("authed"):
        return None
    # Unauthenticated: API calls get 401 JSON, page loads get the login form.
    if request.path.startswith("/api/"):
        return jsonify({"error": "authentication required"}), 401
    return redirect(url_for("login", next=request.path))


@app.route("/login", methods=["GET", "POST"])
def login():
    if not AUTH_PASS or session.get("authed"):
        return redirect(url_for("index"))
    error = None
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if _check_credentials(username, password):
            session.permanent = True
            session["authed"] = True
            session["user"] = username
            nxt = request.args.get("next") or url_for("index")
            if not nxt.startswith("/"):
                nxt = url_for("index")
            return redirect(nxt)
        error = "Invalid username or password."
    return render_template("login.html", error=error), (401 if error else 200)


@app.route("/logout", methods=["POST", "GET"])
def logout():
    session.clear()
    return redirect(url_for("login"))

COLUMNS = ["todo", "inprogress", "done"]
COLUMN_LABELS = {"todo": "To Do", "inprogress": "In Progress", "done": "Done"}


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_db()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            column TEXT NOT NULL DEFAULT 'todo',
            position INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    conn.close()


@app.route("/")
def index():
    return render_template("index.html", labels=COLUMN_LABELS, columns=COLUMNS)


@app.route("/api/cards", methods=["GET"])
def list_cards():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, title, column, position FROM cards ORDER BY column, position, id"
    ).fetchall()
    conn.close()
    board = {c: [] for c in COLUMNS}
    for r in rows:
        col = r["column"] if r["column"] in COLUMNS else "todo"
        board[col].append({"id": r["id"], "title": r["title"], "position": r["position"]})
    return jsonify(board)


@app.route("/api/cards", methods=["POST"])
def create_card():
    data = request.get_json(force=True, silent=True) or {}
    title = (data.get("title") or "").strip()
    column = data.get("column", "todo")
    if not title:
        abort(400, "title required")
    if column not in COLUMNS:
        column = "todo"
    conn = get_db()
    row = conn.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 AS pos FROM cards WHERE column = ?",
        (column,),
    ).fetchone()
    pos = row["pos"]
    cur = conn.execute(
        "INSERT INTO cards (title, column, position) VALUES (?, ?, ?)",
        (title, column, pos),
    )
    conn.commit()
    card_id = cur.lastrowid
    conn.close()
    return jsonify({"id": card_id, "title": title, "column": column, "position": pos}), 201


@app.route("/api/cards/<int:card_id>", methods=["PUT"])
def update_card(card_id):
    data = request.get_json(force=True, silent=True) or {}
    conn = get_db()
    existing = conn.execute("SELECT id FROM cards WHERE id = ?", (card_id,)).fetchone()
    if not existing:
        conn.close()
        abort(404)
    fields = []
    values = []
    if "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            conn.close()
            abort(400, "title cannot be empty")
        fields.append("title = ?")
        values.append(title)
    if "column" in data:
        column = data.get("column")
        if column not in COLUMNS:
            conn.close()
            abort(400, "invalid column")
        fields.append("column = ?")
        values.append(column)
    if "position" in data:
        fields.append("position = ?")
        values.append(int(data.get("position")))
    if fields:
        values.append(card_id)
        conn.execute(f"UPDATE cards SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/cards/<int:card_id>", methods=["DELETE"])
def delete_card(card_id):
    conn = get_db()
    conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/reorder", methods=["POST"])
def reorder():
    """Accepts {column: [id, id, ...], ...} and persists order + column membership."""
    data = request.get_json(force=True, silent=True) or {}
    conn = get_db()
    for column, ids in data.items():
        if column not in COLUMNS:
            continue
        for pos, cid in enumerate(ids):
            conn.execute(
                "UPDATE cards SET column = ?, position = ? WHERE id = ?",
                (column, pos, int(cid)),
            )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/healthz")
def healthz():
    return "ok", 200


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=4000)
