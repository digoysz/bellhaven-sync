"""Match website locations to CRM accounts and generate change proposals.

Input : locations.json (from scrape.py) + live CRM accounts (API, read only)
Output: new pending proposals in state.db (nothing is written to the CRM here)
Run   : python match.py

Matching
  1. Normalize addresses (case, punctuation, Street->ST, West->W, ...).
     Key = normalized street + 5-digit zip.
  2. A location's candidates = all live (not yet retired) facility accounts with the same key.
     Fallback when no address hit: same city/state and name similarity >= 0.85.
  3. Name similarity is evidence, not the key: renamed facilities keep their address.

Proposal types (each needs human approval in app.py)
  RENAME           survivor's name / address text differs from the website
  REPARENT         survivor is under the wrong (or no) parent and SOP allows a direct move
  CHOW_SPLIT       survivor is under the wrong parent with revenue history AND AR > 0:
                   leave it untouched, create a new account under Bellhaven,
                   set chow_current_account on the old one (SOP)
  MARK_DUPLICATE   extra copy of the same facility: duplicate_of_account = survivor, Inactive
  LINK_CHOW        extra copy under a former owner with revenue AND AR > 0: keep it as the
                   historical account, set chow_current_account = survivor (never re-parented)
  CREATE_ACCOUNT   location on the website with no CRM account
  NOT_ON_WEBSITE   live account under the Bellhaven parent with no website location:
                   status Needs Review + note (the API has no delete)
"""
import hashlib
import json
import re
from difflib import SequenceMatcher

import crm
import state

BELLHAVEN_PARENT_NAME = "bellhaven senior living"
TAG = "[bellhaven-sync]"

# ---------- normalization ----------------------------------------------------
WORD_MAP = {
    "STREET": "ST", "ROAD": "RD", "AVENUE": "AVE", "AV": "AVE", "BOULEVARD": "BLVD",
    "DRIVE": "DR", "LANE": "LN", "COURT": "CT", "PLACE": "PL", "PARKWAY": "PKWY",
    "HIGHWAY": "HWY", "PIKE": "PK", "TERRACE": "TER", "CIRCLE": "CIR", "TRAIL": "TRL",
    "SQUARE": "SQ", "WAY": "WAY",
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
    "NORTHEAST": "NE", "NORTHWEST": "NW", "SOUTHEAST": "SE", "SOUTHWEST": "SW",
    "SUITE": "STE", "APARTMENT": "APT",
}


def norm_street(s):
    s = re.sub(r"[^\w\s]", " ", (s or "").upper())
    return " ".join(WORD_MAP.get(w, w) for w in s.split())


def norm_zip(z):
    m = re.search(r"\d{5}", z or "")
    return m.group(0) if m else ""


def addr_key(street, zip_):
    return f"{norm_street(street)}|{norm_zip(zip_)}"


def norm_name(s):
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"\brehab\b", "rehabilitation", s)
    return " ".join(re.sub(r"[^\w\s]", " ", s).split())


def name_sim(a, b):
    return round(SequenceMatcher(None, norm_name(a), norm_name(b)).ratio(), 3)


def money(x):
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def make_key(*parts):
    raw = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


# ---------- account helpers --------------------------------------------------
def is_parent(acc, child_parent_ids):
    return acc["account_id"] in child_parent_ids


def is_retired(acc):
    """Already handled: a losing duplicate or an old CHOW account."""
    return bool(acc.get("duplicate_of_account")) or bool(acc.get("chow_current_account"))


def locked_by_sop(acc):
    """SOP: revenue history AND outstanding AR -> parent must not change."""
    return money(acc.get("lifetime_revenue")) > 0 and money(acc.get("outstanding_ar")) > 0


def acc_summary(acc):
    return {k: acc.get(k) for k in (
        "account_id", "name", "parent_name", "billing_street", "billing_city", "billing_state",
        "billing_zip", "care_type", "status", "lifetime_revenue", "outstanding_ar",
        "chow_current_account", "duplicate_of_account", "note")}


def loc_summary(loc):
    return {k: loc.get(k) for k in ("name", "street", "city", "state", "zip",
                                    "care_offerings", "phone", "url", "found_on")}


def add_note(acc, text):
    old = (acc.get("note") or "").strip()
    new = f"{TAG} {text}"
    return f"{old}\n{new}" if old else new


# ---------- main -------------------------------------------------------------
def build_proposals(locations, accounts):
    by_id = {a["account_id"]: a for a in accounts}
    parent_ids = {a["parent_id"] for a in accounts if a.get("parent_id")}
    bellhaven = [a for a in accounts if a["account_id"] in parent_ids
                 and BELLHAVEN_PARENT_NAME in a["name"].lower()]
    if len(bellhaven) != 1:
        raise SystemExit(f"Expected exactly one Bellhaven parent, found {[a['name'] for a in bellhaven]}")
    BH = bellhaven[0]["account_id"]

    facilities = [a for a in accounts if not is_parent(a, parent_ids) and not is_retired(a)]
    by_addr = {}
    for a in facilities:
        by_addr.setdefault(addr_key(a.get("billing_street"), a.get("billing_zip")), []).append(a)

    proposals, matched_ids, report = [], set(), []

    for loc in locations:
        cands = list(by_addr.get(addr_key(loc["street"], loc["zip"]), []))
        how = "address"
        if not cands:  # fallback: same city/state, very similar name
            cands = [a for a in facilities
                     if (a.get("billing_city") or "").lower() == loc["city"].lower()
                     and (a.get("billing_state") or "").upper() == loc["state"]
                     and name_sim(a["name"], loc["name"]) >= 0.85]
            how = "name+city"
        cands = [a for a in cands if a["account_id"] not in matched_ids]

        loc_label = f"{loc['name']} ({loc['city']}, {loc['state']})"
        ev_base = {"website": loc_summary(loc), "matched_by": how,
                   "candidates": [dict(acc_summary(a), name_similarity=name_sim(a["name"], loc["name"]))
                                  for a in cands]}

        if not cands:
            # show near misses so the reviewer can rule them out
            ev_base["near_misses"] = [
                dict(acc_summary(a), name_similarity=name_sim(a["name"], loc["name"]))
                for a in facilities
                if (a.get("billing_city") or "").lower() == loc["city"].lower()
                or name_sim(a["name"], loc["name"]) >= 0.9]
            payload = {"name": loc["name"], "parent_id": BH,
                       "billing_street": loc["street"], "billing_city": loc["city"],
                       "billing_state": loc["state"], "billing_zip": loc["zip"],
                       "phone": loc.get("phone") or None, "status": "Active",
                       "note": f"{TAG} Created from website listing {loc['url']}"}
            proposals.append(dict(type="CREATE_ACCOUNT", account_id=None, location=loc["slug"],
                                  title=f"Create account: {loc_label}", payload=payload,
                                  evidence=ev_base))
            report.append((loc_label, "no CRM account"))
            continue

        for a in cands:
            matched_ids.add(a["account_id"])

        # --- pick the survivor -------------------------------------------------
        # Eligible = can legitimately be the current Bellhaven account
        # (already under Bellhaven, or movable under the SOP).
        def rank(a):
            return (money(a.get("lifetime_revenue")) > 0,       # keeps revenue history
                    a.get("parent_id") == BH,                   # already correct parent
                    name_sim(a["name"], loc["name"]))           # closest name
        eligible = [a for a in cands if a.get("parent_id") == BH or not locked_by_sop(a)]
        survivor = max(eligible, key=rank) if eligible else max(cands, key=rank)
        others = [a for a in cands if a is not survivor]
        sid = survivor["account_id"]
        ev = dict(ev_base, survivor=sid,
                  survivor_rule="eligible copy with revenue history > already under Bellhaven > closest name")

        survivor_ref = sid          # what duplicates should point at
        split_key = None

        # --- parent ----------------------------------------------------------
        if survivor.get("parent_id") != BH:
            if locked_by_sop(survivor):
                new_fields = {"name": loc["name"], "parent_id": BH,
                              "billing_street": loc["street"], "billing_city": loc["city"],
                              "billing_state": loc["state"], "billing_zip": loc["zip"],
                              "phone": loc.get("phone") or survivor.get("phone"),
                              "care_type": survivor.get("care_type"), "status": "Active",
                              "note": f"{TAG} New account after change of ownership; "
                                      f"history stays on {sid}"}
                p = dict(type="CHOW_SPLIT", account_id=sid, location=loc["slug"],
                         title=f"SOP split (new account + CHOW link): {loc_label}",
                         payload={"create": new_fields,
                                  "update_old": {"chow_current_account": "@new"}},
                         evidence=dict(ev, sop="revenue %.0f > 0 and AR %.0f > 0 -> do not re-parent"
                                       % (money(survivor.get("lifetime_revenue")),
                                          money(survivor.get("outstanding_ar")))))
                p["key"] = make_key(p["type"], sid, new_fields["name"], BH)
                split_key = p["key"]
                survivor_ref = f"@new:{split_key}"
                proposals.append(p)
            else:
                proposals.append(dict(
                    type="REPARENT", account_id=sid, location=loc["slug"],
                    title=f"Re-parent to Bellhaven: {survivor['name']}",
                    payload={"parent_id": BH},
                    evidence=dict(ev, sop="revenue %.0f, AR %.0f -> direct re-parent allowed"
                                  % (money(survivor.get("lifetime_revenue")),
                                     money(survivor.get("outstanding_ar"))),
                                  current_parent=survivor.get("parent_name"))))

        # --- name / address text (only if the survivor stays the live account) ---
        if not split_key:
            fix = {}
            if survivor["name"].strip() != loc["name"]:
                fix["name"] = loc["name"]
            # Address: only real differences (PO Box vs street, wrong zip),
            # not spelling variants like "Lane" vs "Ln" -- those are the same address.
            if norm_street(survivor.get("billing_street")) != norm_street(loc["street"]):
                fix["billing_street"] = loc["street"]
            if norm_zip(survivor.get("billing_zip")) != loc["zip"]:
                fix["billing_zip"] = loc["zip"]
            if (survivor.get("billing_city") or "").strip().lower() != loc["city"].lower():
                fix["billing_city"] = loc["city"]
            if (survivor.get("billing_state") or "").strip().upper() != loc["state"]:
                fix["billing_state"] = loc["state"]
            if fix:
                proposals.append(dict(
                    type="RENAME", account_id=sid, location=loc["slug"],
                    title=f"Update name/address to website: {survivor['name']}",
                    payload=fix,
                    evidence=dict(ev, changes={k: [survivor.get(k), v] for k, v in fix.items()})))

        # --- extra copies ------------------------------------------------------
        for o in others:
            if o.get("parent_id") != BH and locked_by_sop(o):
                proposals.append(dict(
                    type="LINK_CHOW", account_id=o["account_id"], location=loc["slug"],
                    title=f"Link former-owner account to current: {o['name']}",
                    payload={"chow_current_account": survivor_ref},
                    depends_on=split_key,
                    evidence=dict(ev, reason="same address, former parent, revenue AND AR > 0 -> "
                                            "keep as history, do not re-parent or deactivate")))
            else:
                proposals.append(dict(
                    type="MARK_DUPLICATE", account_id=o["account_id"], location=loc["slug"],
                    title=f"Mark duplicate: {o['name']}",
                    payload={"duplicate_of_account": survivor_ref, "status": "Inactive",
                             "note": add_note(o, f"Duplicate of {sid if not split_key else 'new Bellhaven account'} "
                                                 f"(same address as website listing {loc['url']})")},
                    depends_on=split_key,
                    evidence=dict(ev, reason="same facility address as the survivor")))
        report.append((loc_label, f"{len(cands)} account(s); survivor {survivor['name']}"))

    # --- Bellhaven accounts that are no longer on the website ---------------
    for a in facilities:
        if a.get("parent_id") == BH and a["account_id"] not in matched_ids:
            if a.get("status") == "Needs Review" and TAG in (a.get("note") or ""):
                continue  # already flagged on a previous run
            # Same building now held by another operator -> it was transferred out.
            new_owner = [b for b in by_addr.get(addr_key(a.get("billing_street"), a.get("billing_zip")), [])
                         if b is not a and b.get("parent_id") != BH]
            if new_owner and locked_by_sop(a):
                nb = max(new_owner, key=lambda b: money(b.get("lifetime_revenue")))
                proposals.append(dict(
                    type="LINK_CHOW", account_id=a["account_id"], location=None,
                    title=f"Transferred out (not on website, now under {nb.get('parent_name')}): {a['name']}",
                    payload={"chow_current_account": nb["account_id"]},
                    evidence={"account": acc_summary(a), "new_owner_account": acc_summary(nb),
                              "reason": "not on Bellhaven website; same address now held under another "
                                        "parent; revenue AND AR > 0 -> SOP: leave the old account as is, "
                                        "point chow_current_account at the current account"}))
                report.append((a["name"], f"transferred out to {nb['name']}"))
                continue
            proposals.append(dict(
                type="NOT_ON_WEBSITE", account_id=a["account_id"], location=None,
                title=f"Not on website: {a['name']}",
                payload={"status": "Needs Review",
                         "note": add_note(a, "Not listed on bellhaven website "
                                             "(homepage + directory) as of last sync; verify before closing")},
                evidence={"account": acc_summary(a),
                          "reason": "no website location shares its address or a similar name in its city"}))
            report.append((a["name"], "under Bellhaven parent, not on website"))

    for p in proposals:
        if "key" not in p:
            p["key"] = make_key(p["type"], p.get("account_id"), p.get("location"),
                                {k: v for k, v in p["payload"].items() if k != "note"})
        if p.get("depends_on") is None:
            p.pop("depends_on", None)
    return proposals, report


def main():
    with open("locations.json", encoding="utf-8") as f:
        locations = json.load(f)
    accounts = crm.list_accounts()
    with open("crm_snapshot.json", "w", encoding="utf-8") as f:
        json.dump(accounts, f, indent=2)

    proposals, report = build_proposals(locations, accounts)

    conn = state.connect()
    new = sum(state.upsert_pending(conn, p) for p in proposals)
    conn.commit()
    with open("proposals.json", "w", encoding="utf-8") as f:
        json.dump(proposals, f, indent=2, default=str)

    counts = {}
    for p in proposals:
        counts[p["type"]] = counts.get(p["type"], 0) + 1
    print(f"Locations: {len(locations)}   CRM accounts: {len(accounts)}")
    print(f"Proposals this run: {len(proposals)}  {counts}")
    print(f"New (not seen before): {new}   Skipped (already pending/decided): {len(proposals) - new}")


if __name__ == "__main__":
    main()
