"""Scrape every Bellhaven Senior Living community from the public website.

Sources (both are needed):
  - /communities directory, paginated (?page=2, ?page=3, ...)
  - the homepage, which features at least one community that the directory omits

Output: locations.json  (one record per community)
Run:    python scrape.py
"""
import json
import re
import sys
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE = "https://analyst-assessment-production.up.railway.app"
OUT_FILE = "locations.json"
SLUG_RE = re.compile(r"^/communities/([a-z0-9-]+)/?$")

session = requests.Session()
session.headers["User-Agent"] = "bellhaven-sync/1.0 (take-home assessment)"


def get_soup(url):
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def community_slugs(soup):
    """Return detail-page slugs linked from a page, in page order."""
    slugs = []
    for a in soup.find_all("a", href=True):
        path = urlparse(urljoin(BASE, a["href"])).path
        m = SLUG_RE.match(path)
        if m and m.group(1) not in slugs:
            slugs.append(m.group(1))
    return slugs


def directory_slugs():
    """Walk /communities?page=N until a page adds no new communities."""
    found, page = [], 1
    while page <= 50:  # hard stop, in case pagination ever loops
        url = f"{BASE}/communities" + (f"?page={page}" if page > 1 else "")
        new = [s for s in community_slugs(get_soup(url)) if s not in found]
        if not new:
            break
        found += new
        page += 1
    return found


def parse_address(dd):
    """'street<br>City, ST ZIP' -> (street, city, state, zip)."""
    lines = [t.strip() for t in dd.get_text("\n").split("\n") if t.strip()]
    street = lines[0] if lines else ""
    last = lines[-1] if len(lines) > 1 else ""
    m = re.match(r"^(.*?),\s*([A-Z]{2})\s+(\d{5})(?:-\d{4})?$", last)
    if m:
        return street, m.group(1).strip(), m.group(2), m.group(3)
    return street, last, "", ""


def parse_detail(slug):
    url = f"{BASE}/communities/{slug}"
    soup = get_soup(url)
    rec = {"slug": slug, "url": url,
           "name": soup.find("h1").get_text(strip=True) if soup.find("h1") else ""}

    dl = soup.find("dl", class_="detail") or soup.find("dl")
    fields = {}
    if dl:
        for dt in dl.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            if dd is not None:
                fields[dt.get_text(strip=True).lower()] = dd

    addr = fields.get("address")
    rec["street"], rec["city"], rec["state"], rec["zip"] = (
        parse_address(addr) if addr is not None else ("", "", "", ""))

    care = fields.get("care offerings")
    if care is not None:
        badges = [b.get_text(strip=True) for b in care.find_all("span", class_="badge")]
        rec["care_offerings"] = badges or [care.get_text(" ", strip=True)]
    else:
        rec["care_offerings"] = []

    for key in ("administrator", "phone"):
        rec[key] = fields[key].get_text(" ", strip=True) if key in fields else ""
    return rec


def main():
    directory = directory_slugs()
    homepage = community_slugs(get_soup(BASE + "/"))
    homepage_only = [s for s in homepage if s not in directory]

    locations = []
    for slug in directory + homepage_only:
        rec = parse_detail(slug)
        rec["found_on"] = "directory" if slug in directory else "homepage_only"
        locations.append(rec)

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(locations, f, indent=2, ensure_ascii=False)

    print(f"Directory communities: {len(directory)}")
    print(f"Homepage-only communities: {len(homepage_only)} {homepage_only}")
    print(f"Total written to {OUT_FILE}: {len(locations)}")
    bad = [r["slug"] for r in locations if not (r["street"] and r["zip"])]
    if bad:
        print(f"WARNING: address not parsed for {bad}", file=sys.stderr)


if __name__ == "__main__":
    main()
