"""
Meridian Core -- a small, deliberately "legacy enterprise" mock back-office
banking app used as the proxy target for the computer-use automation system.

Design choices that mirror the real environment described in the assignment:
  - Server-rendered HTML, table-based layout, no data-testid/data-qa attributes.
  - Ambiguous, repeated control text ("Submit" appears on more than one form).
  - A real (if trivial) session/auth model, so "session expired" is a genuine
    runtime condition, not a simulated one.
  - Built-in business rules that produce the three outcome classes the replay
    engine has to distinguish:
      1. expected business outcome  -> member not found
      2. recoverable / validation   -> deposit below minimum
      3. hard failure needing a human -> restricted member (permission denial)

This app is intentionally small. It is NOT the system under test -- it exists
to give the agent and the replay engine something real to act on.
"""
from __future__ import annotations

import time
import uuid
from functools import wraps

from flask import Flask, redirect, render_template, request, session, url_for

app = Flask(__name__)
app.secret_key = "dev-only-not-a-real-secret"  # fine for a local demo app

VALID_LOGIN = {"operator1": "demo-pass"}

MEMBERS = {
    "55021": {"name": "Dana Whitfield", "savings": 4820.13, "checking": 1190.44, "subaccounts": []},
    "10042": {"name": "Marcus Lee", "savings": 250.00, "checking": 75.10, "subaccounts": []},
    "99999": {"name": "Restricted Holdings LLC", "savings": 1_204_500.00, "checking": 0.0,
              "subaccounts": [], "restricted": True},
}

MIN_INITIAL_DEPOSIT = 25.00


def require_login(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("authed"):
            return redirect(url_for("login", next=request.path))
        if session.get("supervisor_expires_at") and time.time() > session["supervisor_expires_at"]:
            session.pop("supervisor", None)
        return fn(*args, **kwargs)
    return wrapper


@app.get("/")
def index():
    if session.get("authed"):
        return redirect(url_for("search"))
    return redirect(url_for("login"))


@app.get("/login")
def login():
    return render_template("login.html", error=request.args.get("error"))


@app.post("/login")
def login_post():
    u, p = request.form.get("username", ""), request.form.get("password", "")
    if VALID_LOGIN.get(u) == p:
        session["authed"] = True
        session["operator"] = u
        session["session_started"] = time.time()
        nxt = request.args.get("next") or url_for("search")
        return redirect(nxt)
    return redirect(url_for("login", error="Invalid operator credentials."))


@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/members/search")
@require_login
def search():
    return render_template("search.html")


@app.post("/members/search")
@require_login
def search_post():
    member_id = request.form.get("member_id", "").strip()
    if member_id in MEMBERS:
        return redirect(url_for("member_detail", member_id=member_id))
    return render_template("search.html", not_found_id=member_id)


@app.get("/members/<member_id>")
@require_login
def member_detail(member_id):
    if request.args.get("simulate") == "slow":
        time.sleep(1.6)
    m = MEMBERS.get(member_id)
    if not m:
        return render_template("search.html", not_found_id=member_id), 404
    return render_template("member_detail.html", member_id=member_id, member=m)


@app.get("/members/<member_id>/new-subaccount")
@require_login
def new_subaccount(member_id):
    m = MEMBERS.get(member_id)
    if not m:
        return render_template("search.html", not_found_id=member_id), 404
    if m.get("restricted") and not session.get("supervisor"):
        return render_template("restricted.html", member_id=member_id, member=m)
    return render_template("new_subaccount.html", member_id=member_id, member=m, form_error=None)


@app.post("/members/<member_id>/new-subaccount")
@require_login
def new_subaccount_post(member_id):
    m = MEMBERS.get(member_id)
    if not m:
        return render_template("search.html", not_found_id=member_id), 404
    if m.get("restricted") and not session.get("supervisor"):
        return render_template("restricted.html", member_id=member_id, member=m)

    acct_type = request.form.get("account_type", "")
    try:
        deposit = float(request.form.get("initial_deposit", "0") or 0)
    except ValueError:
        deposit = -1

    if deposit < MIN_INITIAL_DEPOSIT:
        return render_template(
            "new_subaccount.html", member_id=member_id, member=m,
            form_error=f"Initial deposit must be at least ${MIN_INITIAL_DEPOSIT:.2f}.",
            prefill_type=acct_type, prefill_deposit=request.form.get("initial_deposit", ""),
        )

    session["pending_subaccount"] = {"account_type": acct_type, "deposit": deposit}
    return redirect(url_for("confirm_subaccount", member_id=member_id))


@app.get("/members/<member_id>/new-subaccount/confirm")
@require_login
def confirm_subaccount(member_id):
    m = MEMBERS.get(member_id)
    pending = session.get("pending_subaccount")
    if not m or not pending:
        return redirect(url_for("member_detail", member_id=member_id))
    return render_template("confirm_subaccount.html", member_id=member_id, member=m, pending=pending)


@app.post("/members/<member_id>/new-subaccount/confirm")
@require_login
def confirm_subaccount_post(member_id):
    m = MEMBERS.get(member_id)
    pending = session.pop("pending_subaccount", None)
    if not m or not pending:
        return redirect(url_for("member_detail", member_id=member_id))

    confirmation_number = f"SA-{uuid.uuid4().hex[:8].upper()}"
    m["subaccounts"].append({
        "type": pending["account_type"], "balance": pending["deposit"],
        "confirmation": confirmation_number,
    })
    return render_template(
        "subaccount_success.html", member_id=member_id, member=m,
        confirmation_number=confirmation_number, pending=pending,
    )


@app.post("/members/<member_id>/request-supervisor-override")
@require_login
def request_supervisor_override(member_id):
    """A real human supervisor action: grants a short-lived 'supervisor' flag
    on the session. This route deliberately requires a *separate* privileged
    action -- it's the thing the escalation/operator handoff exercises."""
    session["supervisor"] = True
    session["supervisor_expires_at"] = time.time() + 300
    return redirect(url_for("new_subaccount", member_id=member_id))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5055, debug=False)
