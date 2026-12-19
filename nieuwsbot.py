#!/usr/bin/env python3
"""
Nieuwsbot voor crypto en aandelen.

- Haalt elke paar minuten nieuws op uit gratis RSS-feeds
- Geeft elk bericht een belang-score (0-10) en een richting (stijgt / daalt / neutraal)
- Stuurt alleen BELANGRIJK nieuws als melding naar je telefoon (via ntfy.sh of Telegram)
- Maakt dashboard.html met een grafiek: stijgend vs dalend nieuws per dag

Alleen Python 3.8+ nodig, geen extra packages.
Start:  python3 nieuwsbot.py
Test:   python3 nieuwsbot.py --test      (stuurt een testmelding)
Eenmalig draaien (voor GitHub Actions / cron / Taakplanner):  python3 nieuwsbot.py --once
"""
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# ------------------------------------------------------------------ INSTELLINGEN
# Meldingen: kies een of beide. ntfy is het makkelijkst (geen account nodig):
#  1. Installeer de gratis app "ntfy" (iOS/Android)
#  2. Abonneer je op een lastig te raden naam, bv. "nieuwsbot-jouwnaam-83712"
#  3. Zet diezelfde naam hieronder
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")  # bv. "nieuwsbot-jouwnaam-83712"
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")  # van @BotFather
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

MIN_SCORE = 6          # alleen berichten met minstens deze score worden gemeld (0-10)
POLL_SECONDS = 300     # elke 5 minuten checken
MAX_AGE_HOURS = 6      # negeer berichten ouder dan dit
SIGNAL_ONLY_BULLISH = True  # slimme-geld-signalen (★) alleen melden als ze op stijging wijzen

# ---- Claude-beoordeling (optioneel, maar aanbevolen) -------------------------
# Met een API-key leest Claude elk belangrijk bericht en beoordeelt score, richting
# en of een coin buiten je lijst echt potentieel heeft. Zonder key werkt de bot
# met trefwoorden (minder nauwkeurig).
# Key aanmaken: https://console.anthropic.com  ->  API keys
# Vul hem hieronder in tussen de aanhalingstekens, OF zet de omgevingsvariabele
# ANTHROPIC_API_KEY (veiliger, dan staat hij niet in het bestand).
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")  # of: "sk-ant-..."
USE_CLAUDE = True                    # zet op False om Claude uit te zetten
CLAUDE_MODEL = "claude-haiku-5-5"    # snel en goedkoop; "claude-sonnet-5-5" is nauwkeuriger
MAX_CLAUDE_CALLS_PER_RUN = 40        # veiligheidslimiet op kosten per check

def gn(query):
    return ("https://news.google.com/rss/search?q=" + urllib.parse.quote(query) +
            "&hl=en-US&gl=US&ceid=US:en")


FEEDS = {
    # --- Slimme-geld-signalen: alleen openbare informatie (aankopen door bestuurders, whales, ETF-instroom)
    "Signaal: insider-aankopen": gn('"insider buying" OR "insider purchase" OR "CEO buys shares" OR "director buys shares" when:1d'),
    "Signaal: activisten/13D": gn('"13D" OR "activist investor" stake when:1d'),
    "Signaal: whales (crypto)": gn('crypto whale accumulation OR "exchange outflows" when:1d'),
    "Signaal: ETF-instroom (crypto)": gn('"ETF inflows" bitcoin OR ethereum OR solana OR XRP when:1d'),
    # --- Gewoon nieuws
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
    "CNBC Markets": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "Yahoo Finance": "https://finance.yahoo.com/news/rssindex",
    "Investing.com": "https://www.investing.com/rss/news.rss",
}

# Woorden die op marktbeweging wijzen: (trefwoord, gewicht)
IMPACT = [
    # macro
    ("fed ", 3), ("federal reserve", 3), ("rate cut", 4), ("rate hike", 4), ("interest rate", 3),
    ("inflation", 3), ("cpi", 3), ("jobs report", 3), ("nonfarm", 3), ("recession", 4),
    ("tariff", 3), ("sanction", 3), ("powell", 3), ("ecb", 2), ("gdp", 2),
    # crypto
    ("etf", 3), ("sec ", 3), ("hack", 4), ("exploit", 3), ("stolen", 3), ("bankrupt", 4),
    ("halving", 3), ("regulation", 2), ("ban", 2), ("approval", 3), ("approves", 3),
    ("bitcoin", 1), ("ethereum", 1), ("liquidation", 3), ("stablecoin", 2), ("delist", 3),
    ("whale", 2), ("insider buying", 5), ("insider purchase", 5), ("buys shares", 3), ("bought shares", 3), ("13d", 3), ("activist", 3), ("accumulat", 3), ("exchange outflow", 3), ("inflows", 3), ("token unlock", 3), ("partner", 3), ("listing", 4), ("lists ", 4), ("mainnet", 3), ("jumps", 2), ("all-time high", 4), ("record high", 3), ("crash", 4),
    # aandelen
    ("earnings", 3), ("guidance", 3), ("beats", 2), ("misses", 2), ("downgrade", 3),
    ("upgrade", 3), ("merger", 3), ("acquisition", 3), ("buyback", 2), ("layoffs", 2),
    ("investigation", 3), ("lawsuit", 2), ("bankruptcy", 4), ("ipo", 2), ("stock split", 3),
    ("plunge", 4), ("surge", 3), ("soar", 3), ("tumble", 3), ("slump", 3), ("rally", 3),
]
BULLISH = ["insider buying", "insider purchase", "buys shares", "bought shares", "accumulat", "exchange outflow", "inflows", "stake", "approve", "approval", "rate cut", "surge", "soar", "rally", "record high", "all-time high",
           "beats", "upgrade", "buyback", "inflow", "adopt", "partnership", "jumps", "gains", "rises"]
BEARISH = ["insider selling", "token unlock", "exchange inflow", "hack", "exploit", "stolen", "ban", "lawsuit", "investigation", "bankrupt", "crash", "plunge",
           "tumble", "slump", "misses", "downgrade", "rate hike", "recession", "outflow", "delist",
           "layoffs", "sanction", "tariff", "falls", "drops", "liquidation"]

# ------------------------------------------------------------------ COIN-FILTER
# Van crypto volgt de bot alleen deze coins (of coins met echt potentieel, zie onder).
# Per coin: patronen die in de tekst moeten staan. Tickers zijn hoofdlettergevoelig,
# zodat gewone woorden als "link", "uni" of "hype" geen valse meldingen geven.
COINS = {
    "BTC":  [r"\bBitcoin\b", r"\bBTC\b"],
    "ETH":  [r"\bEthereum\b", r"\bEther\b", r"\bETH\b"],
    "SOL":  [r"\bSolana\b", r"\bSOL\b"],
    "SUI":  [r"\bSui\b", r"\bSUI\b"],
    "XRP":  [r"\bXRP\b", r"\bRipple\b"],
    "HYPE": [r"\bHyperliquid\b", r"\bHYPE\b"],
    "XLM":  [r"\bXLM\b", r"\bStellar Lumens\b", r"\bStellar (?:network|blockchain)\b"],
    "QNT":  [r"\bQNT\b", r"\bQuant Network\b", r"\bQuant \(QNT\)"],
    "LINK": [r"\bChainlink\b", r"\bLINK\b"],
    "UNI":  [r"\bUniswap\b", r"\bUNI\b"],
}
COIN_RE = {t: re.compile("|".join(p)) for t, p in COINS.items()}

CRYPTO_SOURCES = {"CoinDesk", "Cointelegraph", "Decrypt", "Signaal: whales (crypto)", "Signaal: ETF-instroom (crypto)"}
CRYPTO_WORDS = re.compile(r"crypto|token|altcoin|blockchain|defi|stablecoin|memecoin|airdrop|\bcoin\b", re.I)

# Nieuws dat de hele cryptomarkt raakt telt ook mee, ook zonder coin-naam.
MARKETWIDE = re.compile(r"crypto market|crypto regulation|crypto ban|spot etf|\bSEC\b|stablecoin|"
                        r"liquidations?|crypto crash|crypto rally|market-wide|exchange hack", re.I)
# Katalysatoren die een kleine coin kunnen laten pieken ("coins met potentieel").
CATALYST = re.compile(r"listing on (?:coinbase|binance|robinhood|upbit|kraken)|lists? .{0,30}(?:coinbase|binance|robinhood)|"
                      r"spot etf (?:filing|application)|etf filing|mainnet (?:launch|live)|major partnership|"
                      r"partners? with (?:visa|mastercard|blackrock|google|microsoft|swift|jpmorgan)|"
                      r"token burn|buyback program|treasury (?:purchase|strategy)", re.I)


# Openbare "slimme geld"-signalen: bestuurders die aandelen KOPEN, activistische belangen,
# whale-accumulatie en ETF-instroom. Dit is geen verboden voorkennis: het staat in openbare meldingen.
SIGNAL_RE = re.compile(
    r"insider (?:buying|purchase|buy)|(?:ceo|cfo|director|chairman|insiders?) (?:buys|bought|purchases?|acquires?)|"
    r"buys? .{0,20}shares|\b13d\b|activist|takes? .{0,15}stake|whale|accumulat|exchange outflows?|"
    r"etf inflows?|net inflows?", re.I)


# Bestuurder koopt zelf aandelen: sterkste openbare signaal, meestal positief.
INSIDER_BUY_RE = re.compile(
    r"(?:ceo|cfo|coo|director|chairman|president|executive|insiders?|founder)\b.{0,40}\b(?:buys|bought|purchases?|purchased|acquires?|acquired)\b|insider (?:buying|purchases?)",
    re.I)


def detect_coins(text):
    return [t for t, rx in COIN_RE.items() if rx.search(text)]


def is_crypto(item):
    return item["source"] in CRYPTO_SOURCES or bool(CRYPTO_WORDS.search(item["title"]))


STATE_FILE = os.environ.get("STATE_FILE", "nieuwsbot_state.json")
DASHBOARD = os.environ.get("DASHBOARD", "dashboard.html")


def ensure_dir(path):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)


# ------------------------------------------------------------------ OPHALEN
def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 nieuwsbot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def parse_date(text):
    if not text:
        return None
    from email.utils import parsedate_to_datetime
    try:
        d = parsedate_to_datetime(text)
    except Exception:
        try:
            d = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def parse_feed(xml_bytes, source):
    items = []
    root = ET.fromstring(xml_bytes)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    nodes = root.findall(".//item") or root.findall(".//a:entry", ns)
    for n in nodes:
        def g(tag):
            el = n.find(tag) if "}" not in tag else None
            return (el.text or "").strip() if el is not None else ""
        title = g("title") or (n.findtext("a:title", "", ns) or "").strip()
        link = g("link")
        if not link:
            le = n.find("a:link", ns)
            link = le.get("href", "") if le is not None else ""
        desc = g("description") or (n.findtext("a:summary", "", ns) or "")
        desc = html.unescape(re.sub(r"<[^>]+>", " ", desc)).strip()
        date = parse_date(g("pubDate") or n.findtext("a:updated", "", ns))
        if title:
            items.append({"source": source, "title": html.unescape(title), "link": link,
                          "summary": desc[:300], "date": date})
    return items


# ------------------------------------------------------------------ BEOORDELEN
def score_keywords(item):
    text = (item["title"] + " " + item["summary"]).lower() + " "
    title = item["title"].lower() + " "
    score = 0
    for word, w in IMPACT:
        if word in title:
            score += w
        elif word in text:
            score += w * 0.4
    bull = sum(1 for w in BULLISH if w in text)
    bear = sum(1 for w in BEARISH if w in text)
    direction = "stijgt" if bull > bear else "daalt" if bear > bull else "neutraal"
    return min(10, round(score)), direction, ""


claude_calls = 0


def score_claude(item, coins, crypto):
    """Vraagt Claude om een oordeel. Gooit een fout als het niet lukt."""
    prompt = (
        "Je bent een nuchtere marktanalist. Beoordeel dit nieuwsbericht op de kans dat het crypto- of "
        "aandelenkoersen merkbaar beweegt op korte termijn.\n"
        f"Mijn crypto-lijst: {', '.join(COINS)}. Van crypto volg ik ALLEEN die coins, of een andere coin "
        "met een concrete, geloofwaardige katalysator (grote exchange-listing, ETF-aanvraag, mainnet-lancering, "
        "serieuze partnerij). Geen hype, geen opinie, geen prijsvoorspellingen van influencers.\n"
        "Let extra op openbare slimme-geld-signalen: bestuurders die met eigen geld aandelen KOPEN (geen verkopen, "
        "geen optie-uitoefening of beloningsaandelen), activistische belangen (13D), whale-accumulatie of "
        "exchange-outflows, en ETF-instroom. Anonieme tips, geruchten, 'lekken' en onbevestigde social-mediaposts "
        "krijgen een lage score (pump-and-dump-risico) en signaal=false.\n"
        "Geef ALLEEN JSON: "
        '{"score": 0-10, "richting": "stijgt"|"daalt"|"neutraal", "reden": "max 15 woorden in het Nederlands", '
        '"relevant": true|false, "potentieel": true|false, "signaal": true|false}. '
        "relevant=false als het crypto-nieuws niet over mijn lijst gaat, niet de hele cryptomarkt raakt en geen "
        "echte katalysator heeft. potentieel=true alleen voor een coin BUITEN mijn lijst met echte katalysator. "
        "Score 8-10 = groot marktnieuws, 5-7 = relevant, 0-4 = ruis of herhaling.\n\n"
        f"Soort: {'crypto' if crypto else 'aandeel/markt'}\nBron: {item['source']}\n"
        f"Titel: {item['title']}\nSamenvatting: {item['summary']}"
    )
    body = json.dumps({"model": CLAUDE_MODEL, "max_tokens": 250,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body,
        headers={"x-api-key": ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read())
    text = "".join(b.get("text", "") for b in data["content"])
    return json.loads(re.search(r"\{.*\}", text, re.S).group(0))


def assess(item):
    """Geeft dict(score, richting, reden, tag) of None als het bericht genegeerd moet worden."""
    global claude_calls
    text = item["title"] + " " + item["summary"]
    crypto = is_crypto(item)
    coins = detect_coins(text) if crypto else []
    marketwide = bool(MARKETWIDE.search(text)) if crypto else False
    catalyst = bool(CATALYST.search(text)) if crypto else False

    # Crypto buiten je lijst: alleen doorlaten bij marktbreed nieuws of een echte katalysator.
    if crypto and not coins and not marketwide and not catalyst:
        return None

    score, direction, _ = score_keywords(item)
    signal = bool(SIGNAL_RE.search(text))
    if signal:
        score = min(10, score + 2)
        if INSIDER_BUY_RE.search(text) and direction != "daalt":
            direction = "stijgt"
            score = max(score, 6)
    reden = ""
    if crypto and not coins and not marketwide:
        tag = "POTENTIEEL"
    elif crypto:
        tag = "/".join(coins) if coins else "CRYPTO"
    else:
        tag = "AANDELEN"

    use_claude = (ANTHROPIC_API_KEY and USE_CLAUDE and score >= 2
                  and claude_calls < MAX_CLAUDE_CALLS_PER_RUN)
    if use_claude:
        try:
            claude_calls += 1
            j = score_claude(item, coins, crypto)
            d = j.get("richting", "neutraal")
            score = int(j["score"])
            direction = d if d in ("stijgt", "daalt", "neutraal") else "neutraal"
            reden = j.get("reden", "")
            signal = bool(j.get("signaal", signal))
            if crypto and not coins and not marketwide and not j.get("potentieel"):
                return None
            if crypto and not coins and not j.get("relevant", True) and not j.get("potentieel"):
                return None
        except Exception as e:
            print("  Claude-beoordeling mislukt, trefwoorden gebruikt:", e)
    return {"score": score, "richting": direction, "reden": reden, "tag": tag, "signaal": signal}


# ------------------------------------------------------------------ MELDEN
def notify(title, message, link="", urgent=False):
    sent = False
    if NTFY_TOPIC:
        try:
            headers = {"Title": title.encode("utf-8"), "Priority": "high" if urgent else "default",
                       "Tags": "chart_with_upwards_trend"}
            if link:
                headers["Click"] = link
            req = urllib.request.Request("https://ntfy.sh/" + urllib.parse.quote(NTFY_TOPIC),
                                         data=message.encode("utf-8"), headers=headers)
            urllib.request.urlopen(req, timeout=15).read()
            sent = True
        except Exception as e:
            print("  ntfy-fout:", e)
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            text = f"{title}\n{message}\n{link}"
            data = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": text}).encode()
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data=data, timeout=15).read()
            sent = True
        except Exception as e:
            print("  Telegram-fout:", e)
    if not sent:
        print("  (geen melding-kanaal ingesteld, alleen in terminal)")
    return sent


# ------------------------------------------------------------------ STATUS + DASHBOARD
def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"seen": [], "log": []}


def save_state(state):
    state["seen"] = state["seen"][-3000:]
    state["log"] = state["log"][-1500:]
    ensure_dir(STATE_FILE)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)


def write_dashboard(state):
    days = {}
    for e in state["log"]:
        day = e["time"][:10]
        d = days.setdefault(day, {"stijgt": 0, "daalt": 0, "neutraal": 0})
        d[e["richting"]] += 1
    keys = sorted(days)[-14:]
    peak = max([days[k]["stijgt"] + days[k]["daalt"] for k in keys] + [1])
    bars = ""
    for k in keys:
        up, down = days[k]["stijgt"], days[k]["daalt"]
        bars += (f'<div class="col"><div class="stack">'
                 f'<div class="b up" style="height:{up / peak * 100:.1f}%" title="{up} stijgend"></div>'
                 f'<div class="b down" style="height:{down / peak * 100:.1f}%" title="{down} dalend"></div>'
                 f'</div><div class="lbl">{k[5:]}</div><div class="n">{up}/{down}</div></div>')
    tags = {}
    for e in state["log"]:
        if e["score"] < MIN_SCORE:
            continue
        for t in e.get("tag", "OVERIG").split("/"):
            c = tags.setdefault(t, {"stijgt": 0, "daalt": 0, "neutraal": 0})
            c[e["richting"]] += 1
    tpeak = max([c["stijgt"] + c["daalt"] for c in tags.values()] + [1])
    tag_rows = ""
    for t, c in sorted(tags.items(), key=lambda kv: -(kv[1]["stijgt"] + kv[1]["daalt"]))[:15]:
        tag_rows += (f'<div class="hrow"><span class="hl">{html.escape(t)}</span>'
                     f'<span class="hb up" style="width:{c["stijgt"] / tpeak * 100:.1f}%"></span>'
                     f'<span class="hb down" style="width:{c["daalt"] / tpeak * 100:.1f}%"></span>'
                     f'<span class="hn">{c["stijgt"]}/{c["daalt"]}</span></div>')
    rows = ""
    for e in reversed(state["log"][-80:]):
        if e["score"] < MIN_SCORE:
            continue
        arrow = {"stijgt": "▲", "daalt": "▼", "neutraal": "●"}[e["richting"]]
        rows += (f'<tr><td>{html.escape(e["time"][5:16].replace("T", " "))}</td>'
                 f'<td class="{e["richting"]}">{arrow}</td><td>{e["score"]}</td>'
                 f'<td><a href="{html.escape(e["link"])}">{html.escape(e["title"])}</a>'
                 f'<br><small>{"★ signaal &middot; " if e.get("signaal") else ""}{html.escape(e.get("tag", ""))} &middot; {html.escape(e["source"])} {html.escape(e.get("reden", ""))}</small></td></tr>')
    page = f"""<!doctype html><html lang="nl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Nieuwsbot</title>
<style>
:root{{--bg:#fff;--fg:#1a1a1a;--mut:#777;--up:#1a9e5c;--down:#d6382f;--line:#e4e4e4}}
@media(prefers-color-scheme:dark){{:root{{--bg:#16181b;--fg:#eee;--mut:#999;--line:#2c2f33}}}}
body{{font:15px system-ui,sans-serif;background:var(--bg);color:var(--fg);max-width:820px;margin:24px auto;padding:0 16px}}
.chart{{display:flex;gap:6px;align-items:flex-end;height:200px;border-bottom:1px solid var(--line)}}
.col{{flex:1;text-align:center;font-size:11px;color:var(--mut)}}
.stack{{height:170px;display:flex;flex-direction:column;justify-content:flex-end}}
.b{{width:100%}} .up{{background:var(--up)}} .down{{background:var(--down)}}
table{{width:100%;border-collapse:collapse;margin-top:24px}} td{{padding:8px 6px;border-top:1px solid var(--line);vertical-align:top}}
.hrow{{display:flex;align-items:center;gap:2px;margin:4px 0}} .hl{{width:90px;font-weight:600}}
.hb{{height:16px;display:inline-block}} .hn{{margin-left:8px;color:var(--mut);font-size:12px}}
a{{color:inherit}} small{{color:var(--mut)}} .stijgt{{color:var(--up)}} .daalt{{color:var(--down)}}
</style></head><body>
<h2>Belangrijk nieuws per dag</h2>
<p><span class="stijgt">■ kan koers laten stijgen</span> &nbsp; <span class="daalt">■ kan koers laten dalen</span> (onder elke dag: stijgend/dalend)</p>
<div class="chart">{bars or '<p>Nog geen data.</p>'}</div>
<h2>Belangrijk nieuws per coin / categorie</h2>
<div>{tag_rows or '<p>Nog geen data.</p>'}</div>
<h2>Laatste meldingen</h2><table>{rows or '<tr><td>Nog geen belangrijk nieuws.</td></tr>'}</table>
<p><small>Bijgewerkt {datetime.now(timezone.utc).strftime("%d-%m-%Y %H:%M")} UTC. Dit is geen financieel advies.</small></p>
</body></html>"""
    ensure_dir(DASHBOARD)
    with open(DASHBOARD, "w", encoding="utf-8") as f:
        f.write(page)


# ------------------------------------------------------------------ HOOFDLUS
def run_once(state, first_run=False):
    global claude_calls
    claude_calls = 0
    seen = set(state["seen"])
    now = datetime.now(timezone.utc)
    new_alerts = 0
    changed = False
    for source, url in FEEDS.items():
        try:
            items = parse_feed(fetch(url), source)
        except Exception as e:
            print(f"[{source}] fout: {e}")
            continue
        for it in items:
            key = it["link"] or it["title"]
            if key in seen:
                continue
            seen.add(key)
            state["seen"].append(key)
            changed = True
            if it["date"] and (now - it["date"]).total_seconds() > MAX_AGE_HOURS * 3600:
                continue
            res = assess(it)
            if res is None:
                continue
            score, direction, reden, tag, signaal = res["score"], res["richting"], res["reden"], res["tag"], res["signaal"]
            state["log"].append({"time": now.strftime("%Y-%m-%dT%H:%M"), "source": source,
                                 "title": it["title"], "link": it["link"], "score": score,
                                 "richting": direction, "reden": reden, "tag": tag, "signaal": signaal})
            if signaal and SIGNAL_ONLY_BULLISH and direction != "stijgt":
                continue
            if score >= MIN_SCORE and not first_run:
                icon = {"stijgt": "▲", "daalt": "▼", "neutraal": "●"}[direction]
                print(f"{icon} [{score}/10] {tag} | {source}: {it['title']}")
                notify(f"{icon} {'★ ' if signaal else ''}{tag} {score}/10", it["title"] + (f"\n{reden}" if reden else "") + f"\n({source})",
                       it["link"], urgent=score >= 8)
                new_alerts += 1
    if changed or not os.path.exists(STATE_FILE):
        save_state(state)
    if changed or not os.path.exists(DASHBOARD):
        write_dashboard(state)
    return new_alerts


def main():
    if "--test" in sys.argv:
        ok = notify("Nieuwsbot test", "Als je dit ziet, werken je meldingen.", urgent=True)
        print("Testmelding verstuurd." if ok else "Geen kanaal ingesteld (NTFY_TOPIC of Telegram).")
        return
    state = load_state()
    first = not state["seen"]
    if first:
        print("Eerste keer: huidige berichten worden alleen onthouden, geen meldingen.")
    while True:
        n = run_once(state, first_run=first)
        first = False
        print(f"{datetime.now():%H:%M} klaar, {n} melding(en). Dashboard: {DASHBOARD}")
        if "--once" in sys.argv:
            break
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
