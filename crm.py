"""Thin client for the Bellhaven CRM sandbox API (Bearer token from .env)."""
import os

import requests
from dotenv import load_dotenv

load_dotenv()
API_BASE = os.environ.get(
    "CRM_API_BASE", "https://analyst-assessment-production.up.railway.app/api/v1").rstrip("/")
TOKEN = os.environ.get("CRM_API_TOKEN", "")

_session = requests.Session()
_session.headers.update({"Authorization": f"Bearer {TOKEN}",
                         "Content-Type": "application/json"})


def _check(resp):
    if not resp.ok:
        raise RuntimeError(f"{resp.request.method} {resp.url} -> {resp.status_code}: {resp.text[:500]}")
    return resp.json() if resp.content else {}


def list_accounts():
    """Every account in the CRM (follows pagination)."""
    accounts, page = [], 1
    while True:
        body = _check(_session.get(f"{API_BASE}/accounts",
                                   params={"page": page, "page_size": 200}, timeout=30))
        accounts += body.get("data", [])
        if len(accounts) >= body.get("total", 0) or not body.get("data"):
            return accounts
        page += 1


def get_account(account_id):
    return _check(_session.get(f"{API_BASE}/accounts/{account_id}", timeout=30))


def update_account(account_id, fields):
    return _check(_session.patch(f"{API_BASE}/accounts/{account_id}", json=fields, timeout=30))


def create_account(fields):
    return _check(_session.post(f"{API_BASE}/accounts", json=fields, timeout=30))


def whoami():
    return _check(_session.get(f"{API_BASE}/me", timeout=30))
