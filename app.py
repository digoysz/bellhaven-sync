"""Review app: approve or reject each proposed CRM change.

Nothing is written to the CRM until a reviewer clicks Approve.
Run: streamlit run app.py
"""
import json
import subprocess
import sys

import streamlit as st

import crm
import state

st.set_page_config(page_title="Bellhaven CRM sync - review", layout="wide")
conn = state.connect()

TYPE_HELP = {
    "CREATE_ACCOUNT": "Location on the website with no CRM account -> create it under Bellhaven.",
    "REPARENT": "Account under the wrong/no parent; SOP allows a direct move (no revenue or AR = 0).",
    "CHOW_SPLIT": "Wrong parent but revenue AND AR > 0 -> SOP: leave old account, create new one, link via chow_current_account.",
    "RENAME": "Name or address on the account differs from the website.",
    "MARK_DUPLICATE": "Second copy of the same facility -> duplicate_of_account = survivor, Inactive.",
    "LINK_CHOW": "Old-owner account with revenue AND AR > 0 -> keep as history, point chow_current_account at the current account.",
    "NOT_ON_WEBSITE": "Under the Bellhaven parent but not on the website -> Needs Review + note (no delete in API).",
}
ORDER = ["CHOW_SPLIT", "REPARENT", "CREATE_ACCOUNT", "RENAME", "MARK_DUPLICATE", "LINK_CHOW", "NOT_ON_WEBSITE"]


def new_id_of(key):
    """Account id created by an applied proposal (CREATE_ACCOUNT or CHOW_SPLIT)."""
    row = state.get(conn, key)
    if row and row["result"]:
        return json.loads(row["result"]).get("new_account_id")
    return None


def resolve(value, row):
    """Replace '@new:<key>' placeholders with the id created by that proposal."""
    if isinstance(value, str) and value.startswith("@new:"):
        nid = new_id_of(value[5:])
        if not nid:
            raise RuntimeError("Depends on a proposal that has not been applied yet.")
        return nid
    return value


def extract_id(resp):
    body = resp.get("data", resp) if isinstance(resp, dict) else {}
    return body.get("account_id") or body.get("id")


def apply(row):
    payload = json.loads(row["payload"])
    t, acc_id = row["type"], row["account_id"]

    if t == "CREATE_ACCOUNT":
        resp = crm.create_account(payload)
        return {"new_account_id": extract_id(resp), "response": resp}

    if t == "CHOW_SPLIT":
        prev = json.loads(row["result"]) if row["result"] else {}
        nid = prev.get("new_account_id")
        if not nid:  # don't create twice if a previous attempt got halfway
            created = crm.create_account(payload["create"])
            nid = extract_id(created)
            state.decide(conn, row["key"], "failed", {"new_account_id": nid, "step": "created"})
        resp = crm.update_account(acc_id, {"chow_current_account": nid})
        return {"new_account_id": nid, "response": resp}

    # Plain PATCH on an existing account. Re-check the SOP against live data first.
    live = crm.get_account(acc_id)
    live = live.get("data", live)
    if t == "REPARENT" and float(live.get("lifetime_revenue") or 0) > 0 and float(live.get("outstanding_ar") or 0) > 0:
        raise RuntimeError("SOP guard: account now has revenue AND AR > 0; re-parent refused. Re-run match.py.")
    fields = {k: resolve(v, row) for k, v in payload.items()}
    resp = crm.update_account(acc_id, fields)
    return {"response": resp, "before": {k: live.get(k) for k in fields}}


# ---------------- sidebar ----------------
st.sidebar.title("Bellhaven CRM sync")
if st.sidebar.button("Run sync now (scrape + match)"):
    with st.spinner("Scraping website and matching..."):
        out = subprocess.run([sys.executable, "scrape.py"], capture_output=True, text=True)
        out2 = subprocess.run([sys.executable, "match.py"], capture_output=True, text=True)
    st.sidebar.code((out.stdout + out.stderr + out2.stdout + out2.stderr)[-1500:])

rows = state.all_rows(conn)
counts = {}
for r in rows:
    counts[r["status"]] = counts.get(r["status"], 0) + 1
st.sidebar.write({s: counts.get(s, 0) for s in ("pending", "applied", "rejected", "failed")})
show = st.sidebar.radio("Show", ["pending", "failed", "applied", "rejected"])

# ---------------- main list ----------------
st.title(f"Proposals: {show}")
items = sorted(state.all_rows(conn, show), key=lambda r: (ORDER.index(r["type"]) if r["type"] in ORDER else 99, r["title"]))
if not items:
    st.info("Nothing here.")

current_type = None
for r in items:
    if r["type"] != current_type:
        current_type = r["type"]
        st.subheader(current_type)
        st.caption(TYPE_HELP.get(current_type, ""))

    payload, ev = json.loads(r["payload"]), json.loads(r["evidence"])
    blocked = r["depends_on"] and (state.get(conn, r["depends_on"]) or {"status": ""})["status"] != "applied"

    with st.expander(r["title"] + ("   (waiting on another approval)" if blocked and show == "pending" else "")):
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Proposed change (sent to the API)**")
            st.json(payload)
            if "changes" in ev:
                st.markdown("**Before -> after**")
                st.table([{"field": k, "CRM now": v[0], "website": v[1]} for k, v in ev["changes"].items()])
            for k in ("sop", "reason", "survivor_rule", "matched_by"):
                if k in ev:
                    st.markdown(f"**{k}:** {ev[k]}")
        with c2:
            st.markdown("**Evidence**")
            if "website" in ev:
                st.markdown("Website listing")
                st.json(ev["website"], expanded=False)
            for k in ("candidates", "near_misses", "account", "new_owner_account"):
                if ev.get(k):
                    st.markdown(k.replace("_", " ").capitalize())
                    st.json(ev[k], expanded=False)

        if r["result"]:
            st.markdown("**Result**")
            st.json(json.loads(r["result"]), expanded=False)

        if show in ("pending", "failed"):
            b1, b2, _ = st.columns([1, 1, 4])
            if b1.button("Approve", key="a" + r["key"], disabled=bool(blocked), type="primary"):
                try:
                    result = apply(r)
                    state.decide(conn, r["key"], "applied", result)
                    st.success("Applied to CRM.")
                except Exception as e:  # noqa: BLE001 -- show any API error to the reviewer
                    fresh = state.get(conn, r["key"])  # keeps a new_account_id from a half-done split
                    prev = json.loads(fresh["result"]) if fresh["result"] else {}
                    state.decide(conn, r["key"], "failed", dict(prev, error=str(e)))
                    st.error(str(e))
                st.rerun()
            if b2.button("Reject", key="r" + r["key"]):
                state.decide(conn, r["key"], "rejected")
                st.rerun()
        elif show == "rejected":
            # A rejection is remembered so daily runs never re-propose it;
            # a reviewer can still reopen it if the call was wrong.
            if st.button("Reopen (move back to pending)", key="o" + r["key"]):
                state.decide(conn, r["key"], "pending")
                st.rerun()
