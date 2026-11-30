#!/usr/bin/env python3
"""Stahuje tabulky a zapasy lig a uklada je do data.json (cte je nastenka)."""
import json, os, re, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup

PRAGUE = ZoneInfo("Europe/Prague")
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
           "Accept-Language": "cs,en;q=0.8"}
OUT = "data.json"

ESPN_LEAGUES = [("Premier League", "eng.1"), ("Serie A", "ita.1"), ("LaLiga", "esp.1"), ("Ligue 1", "fra.1")]
CZ_LEAGUES = [("Chance Liga", "https://www.chanceliga.cz/tabulka"),
              ("Chance národní liga", "https://www.chnliga.cz/tabulka")]
ORDER = ["Chance Liga", "Chance národní liga", "Premier League", "Serie A", "LaLiga", "Ligue 1"]


def log(*a):
    print(*a, file=sys.stderr)


def get(url, **kw):
    last = None
    for host in (url, url.replace("site.api.espn.com", "site.web.api.espn.com")):
        try:
            r = requests.get(host, headers=HEADERS, timeout=25, **kw)
            if r.status_code == 200:
                return r
            last = "HTTP %s" % r.status_code
        except Exception as e:
            last = str(e)
        time.sleep(2)
    raise RuntimeError("%s: %s" % (url, last))


# ---------- ESPN ----------
def stat(entry, *names):
    for s in entry.get("stats", []):
        if s.get("name") in names:
            v = s.get("value")
            if v is None:
                v = s.get("displayValue")
            return v
    return None


def parse_espn_standings(data):
    entries = []
    def walk(node):
        if isinstance(node, dict):
            st = node.get("standings")
            if isinstance(st, dict) and st.get("entries"):
                entries.extend(st["entries"])
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    rows = []
    for e in entries:
        pts = stat(e, "points")
        gp = stat(e, "gamesPlayed")
        gf = stat(e, "pointsFor")
        ga = stat(e, "pointsAgainst")
        rank = stat(e, "rank")
        rows.append({"poz": int(rank) if rank is not None else None,
                     "tym": e.get("team", {}).get("displayName", "?"),
                     "z": int(gp or 0), "skore": "%d:%d" % (int(gf or 0), int(ga or 0)),
                     "b": int(pts or 0)})
    if all(r["poz"] is not None for r in rows):
        rows.sort(key=lambda r: r["poz"])
    else:
        rows.sort(key=lambda r: (-r["b"]))
        for i, r in enumerate(rows, 1):
            r["poz"] = i
    return rows


def parse_espn_events(data, now):
    done, future = [], []
    for ev in data.get("events", []):
        try:
            comp = ev["competitions"][0]
            home = [c for c in comp["competitors"] if c.get("homeAway") == "home"][0]
            away = [c for c in comp["competitors"] if c.get("homeAway") == "away"][0]
            dt = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone(PRAGUE)
            finished = bool(ev.get("status", {}).get("type", {}).get("completed"))
            hn, an = home["team"]["displayName"], away["team"]["displayName"]
            if finished:
                done.append((dt, {"d": hn, "s": "%s:%s" % (home.get("score", "?"), away.get("score", "?")), "h": an}))
            elif dt >= now - timedelta(hours=3):
                future.append((dt, {"d": "%d. %d. %s" % (dt.day, dt.month, dt.strftime("%H:%M")), "h": "%s – %s" % (hn, an)}))
        except Exception:
            continue
    done.sort(key=lambda x: x[0], reverse=True)
    future.sort(key=lambda x: x[0])
    return [x[1] for x in done[:3]], [x[1] for x in future[:3]]


def fetch_espn(name, code):
    now = datetime.now(PRAGUE)
    base = "https://site.api.espn.com/apis"
    table = parse_espn_standings(get("%s/v2/sports/soccer/%s/standings" % (base, code)).json())
    if not table:
        raise RuntimeError("prazdna tabulka")
    results, upcoming = [], []
    months = {now.strftime("%Y%m"), (now + timedelta(days=30)).strftime("%Y%m"), (now - timedelta(days=30)).strftime("%Y%m")}
    events = {"events": []}
    for m in sorted(months):
        try:
            d = get("%s/site/v2/sports/soccer/%s/scoreboard" % (base, code), params={"dates": m, "limit": 300}).json()
            events["events"].extend(d.get("events", []))
        except Exception as e:
            log("  zapasy %s %s selhaly: %s" % (name, m, e))
    results, upcoming = parse_espn_events(events, now)
    return {"nazev": name, "tabulka": table, "vysledky": results, "zapasy": upcoming}


# ---------- ceske ligy ----------
def clean(t):
    return re.sub(r"\s+", " ", t).strip()


def season_ok(text):
    years = [int(a) for a, b in re.findall(r"(20\d\d)\s*/\s*(20\d\d|\d\d)", text)]
    return (not years) or max(years) >= datetime.now(PRAGUE).year - (0 if datetime.now(PRAGUE).month >= 7 else 1)


def cell_text(td):
    parts = []
    for c in td.children:
        if getattr(c, "name", None) in ("td", "th", "tr"):
            continue
        parts.append(c.get_text(" ") if hasattr(c, "get_text") else str(c))
    t = clean(" ".join(parts))
    if t:
        return t
    for c in td.children:
        if getattr(c, "name", None) in ("td", "th", "tr") or not hasattr(c, "find_all"):
            continue
        for tag in [c] + c.find_all(["img", "a", "span"]):
            for attr in ("alt", "title"):
                v = tag.get(attr)
                if v and clean(v):
                    return clean(v)
    return ""


def parse_cz_table(html):
    soup = BeautifulSoup(html, "html.parser")
    tables = soup.find_all("table")
    log("  tabulek v HTML:", len(tables))
    for tbl in tables:
        trs = tbl.find_all("tr")
        if not trs:
            continue
        head = [clean(c.get_text()) for c in trs[0].find_all(["th", "td"])]
        log("  hlavicka:", head)
        if "B" not in head and "Body" not in head:
            continue
        name_i = next((i for i, h in enumerate(head) if h in ("Klub", "Tým", "Tym", "Mužstvo")), 1)
        pts_i = head.index("B") if "B" in head else head.index("Body")
        z_i = next((i for i, h in enumerate(head) if h in ("Z", "Záp")), 2)
        rows = []
        for tr in trs[1:]:
            tds = [cell_text(c) for c in tr.find_all(["td", "th"])]
            if len(tds) <= max(name_i, pts_i, z_i):
                continue
            score = next((re.sub(r"\s", "", t) for t in tds if re.fullmatch(r"\d+\s*:\s*\d+", t)), None)
            if score is None and "G+" in head and "G-" in head:
                score = "%s:%s" % (re.sub(r"\D", "", tds[head.index("G+")]), re.sub(r"\D", "", tds[head.index("G-")]))
            try:
                rows.append({"poz": int(re.sub(r"\D", "", tds[0]) or len(rows) + 1),
                             "tym": tds[name_i], "z": int(re.sub(r"\D", "", tds[z_i])),
                             "skore": score or "-", "b": int(re.sub(r"\D", "", tds[pts_i]))})
            except Exception:
                continue
        if rows:
            log("  prvni radek:", rows[0])
            return rows
    return []


def fetch_cz(name, url):
    r = get(url)
    r.encoding = r.apparent_encoding or "utf-8"
    if not season_ok(r.text):
        raise RuntimeError("stranka ukazuje starou sezonu")
    table = parse_cz_table(r.text)
    if not table:
        raise RuntimeError("tabulka v kodu stranky nenalezena (nacita se asi skriptem)")
    return {"nazev": name, "tabulka": table, "vysledky": [], "zapasy": []}


def main():
    old = {}
    if os.path.exists(OUT):
        try:
            for l in json.load(open(OUT, encoding="utf-8")).get("ligy", []):
                old[l["nazev"]] = l
        except Exception:
            pass
    new = {}
    jobs = [(n, lambda n=n, u=u: fetch_cz(n, u)) for n, u in CZ_LEAGUES] + \
           [(n, lambda n=n, c=c: fetch_espn(n, c)) for n, c in ESPN_LEAGUES]
    for name, fn in jobs:
        try:
            new[name] = fn()
            log("OK    ", name, "(%d tymu)" % len(new[name]["tabulka"]))
        except Exception as e:
            log("CHYBA ", name, "-", e)
            if name in old:
                new[name] = old[name]
                log("       pouzita predchozi data")
    ligy = [new[n] for n in ORDER if n in new]
    if not ligy:
        log("Zadna data, data.json nemenim")
        return 0
    prev = None
    if os.path.exists(OUT):
        try:
            prev = json.load(open(OUT, encoding="utf-8"))
        except Exception:
            pass
    if prev and prev.get("ligy") == ligy:
        log("Beze zmeny")
        return 0
    json.dump({"updated": datetime.now(PRAGUE).strftime("%Y-%m-%d %H:%M"), "ligy": ligy},
              open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log("Ulozeno", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
