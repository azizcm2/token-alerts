"""Telegram alerts for tokens whose teams just applied to Trust Wallet's public token list.

Teams send their website and social links with the application (a pull request to
github.com/trustwallet/assets), so every alert has social links. No paid service is used.
"""
import argparse, http.client, json, os, pathlib, re, subprocess, tempfile, time, unicodedata
import urllib.error, urllib.parse, urllib.request

SOURCE = "https://github.com/trustwallet/assets"
STATE = pathlib.Path(__file__).parent / "state" / "trustwallet.json"
FILES = "blockchains/*/assets/*/info.json"
KEEP = 1500                  # latest applications to watch: teams often correct theirs
CHAINS = {                   # folder: (label, explorer, node)
    "ethereum": ("Ethereum", "etherscan.io", "https://ethereum-rpc.publicnode.com"),
    "smartchain": ("BSC", "bscscan.com", "https://bsc-rpc.publicnode.com"),
    "base": ("Base", "basescan.org", "https://base-rpc.publicnode.com"),
    "arbitrum": ("Arbitrum", "arbiscan.io", "https://arbitrum-one-rpc.publicnode.com"),
}
SOCIALS = {"x.com": "X", "twitter.com": "X", "t.me": "Telegram", "telegram.me": "Telegram", "discord.gg": "Discord",
           "discord.com": "Discord", "medium.com": "Medium", "reddit.com": "Reddit", "facebook.com": "Facebook",
           "instagram.com": "Instagram", "youtube.com": "YouTube", "linkedin.com": "LinkedIn", "tiktok.com": "TikTok"}
# well-known coins: an application under one of these tickers is nearly always a copy
KNOWN = {"USDT", "USDC", "BTC", "ETH", "BNB", "DAI", "BUSD", "SOL", "XRP", "TRX", "WBTC", "WETH", "WBNB", "BTCB", "USD1", "FDUSD"}
COPY = re.compile(r"\b(tether|usd coin|flash|fake|scam|spam|honeypot)\b|^(bitcoin|ethereum|bnb|solana)$", re.I)

def git(repo, *args):
    for attempt in range(4):
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=600)
        if r.returncode == 0:
            return r.stdout
        time.sleep(5 * attempt + 1)
    raise SystemExit(f"git {args[0]} failed: {r.stderr.strip()[-300:]}")

def host(url):
    h = (urllib.parse.urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h

def link(url):
    """A clean web address, or '' when it is not one."""
    url = str(url or "").strip()
    try:
        return url if re.fullmatch(r"https?://[!-~]{3,200}", url) and "." in host(url) else ""
    except ValueError:
        return ""

def socials(info):
    found = {}
    for x in info.get("links") or []:
        url = link(x.get("url")) if isinstance(x, dict) else ""
        label = next((v for k, v in SOCIALS.items() if host(url) == k or host(url).endswith("." + k)), None)
        if label and urllib.parse.urlsplit(url).path.strip("/"):
            found.setdefault(label, url)
    return found

def wanted(info):
    if not isinstance(info, dict) or info.get("status") != "active":
        return False
    name, sym = str(info.get("name") or ""), str(info.get("symbol") or "")
    if any(c.isalpha() and not unicodedata.name(c, "").startswith("LATIN") for c in name + sym):
        return False                                   # Chinese names, and lookalike letters used by copies
    if re.sub(r"[^A-Z0-9]", "", sym.upper().replace("₮", "T")) in KNOWN or COPY.search(name):
        return False
    return bool(socials(info))

def has_code(node, address):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_getCode", "params": [address, "latest"]}).encode()
    for attempt in range(5):
        try:
            req = urllib.request.Request(node, body, {"Content-Type": "application/json", "User-Agent": "token-tracker"})
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.load(r)
            if "result" in d:
                return len(d["result"] or "0x") > 2
        except (OSError, http.client.HTTPException, ValueError):
            pass
        time.sleep(3 * (attempt + 1))
    raise SystemExit(f"{host(node)} does not answer. The next run tries again.")

def locate(folder, address, info):
    """The network the contract is really on: applications sometimes name the wrong one."""
    said = host(link(info.get("explorer")))
    for c in [folder] + [c for c, v in CHAINS.items() if v[1] == said and c != folder]:
        if has_code(CHAINS[c][2], address):
            return c

def project(info, address):
    """Tokens of one project share a website; without a site of its own, the token stands alone."""
    site = link(info.get("website"))
    if not site or host(site) in {v[1] for v in CHAINS.values()} | set(SOCIALS):
        return address, ""
    p = urllib.parse.urlsplit(site)
    shared = host(site) in ("sites.google.com", "play.google.com", "linktr.ee", "github.com", "apps.apple.com")
    return (host(site) + (p.path.rstrip("/") + "?" + p.query if shared else "")).lower(), site

def collect(texts, st):
    """[(path, json text)] -> alerts, one per project"""
    groups = {}
    for path, raw in texts:
        folder, address = path.split("/")[1], path.split("/")[3]
        if folder not in CHAINS or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
            continue
        try:
            info = json.loads(raw)
        except ValueError:
            continue
        if not wanted(info):
            continue
        key, site = project(info, address.lower())
        if key in st["sent"] or address.lower() in st["sent"]:
            continue
        chain = locate(folder, address, info)
        if not chain:
            print(f"no contract: {info.get('name')} {folder} {address}", flush=True)
            continue
        g = groups.setdefault(key, {"info": info, "site": site, "tokens": {}})
        g["tokens"].setdefault((chain, address.lower()), address)
    out = []
    for key, g in groups.items():
        info, toks = g["info"], list(g["tokens"].items())
        lines = [f"{' '.join(str(info['name']).split())[:60]} ({' '.join(str(info['symbol']).split())[:20]})"]
        lines += [f"{CHAINS[c][0]}: https://{CHAINS[c][1]}/token/{a}" for (c, _), a in toks[:3]]
        if len(toks) > 3:
            lines.append(f"and {len(toks) - 3} more tokens from this project")
        if g["site"]:
            lines.append(f"Website: {g['site']}")
        lines += [f"{k}: {u}" for k, u in list(socials(info).items())[:5]]
        out.append("\n".join(lines))
        for k in [key] + [a for _, a in g["tokens"]]:
            st["sent"][k] = int(time.time())
        print("SEND", lines[0], lines[1], flush=True)
    return out

def scan(st, back):
    with tempfile.TemporaryDirectory() as tmp:
        repo = tmp + "/list.git"
        git(tmp, "clone", "-q", "--bare", "--filter=blob:none", "--depth=1", "--single-branch", SOURCE, repo)
        main = git(repo, "rev-parse", "HEAD").strip()
        heads = {}
        for line in git(repo, "ls-remote", "origin", "refs/pull/*/head").splitlines():
            sha, ref = line.split("\t")
            heads[int(ref.split("/")[2])] = sha
        latest = sorted(heads)[-KEEP:]
        if "heads" in st:
            todo = [n for n in latest if st["heads"].get(str(n)) != heads[n]]
        else:
            todo = latest[-back:] if back else []
        texts, seen = [], set()
        def read(old, new):
            paths = git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=A", old, new, "--", FILES).splitlines()
            paths = [p for p in paths if p.split("/")[1] in CHAINS]
            for p in paths if len(paths) <= 40 else []:
                blob = git(repo, "rev-parse", f"{new}:{p}").strip()
                if (p, blob) not in seen:
                    seen.add((p, blob))
                    texts.append((p, git(repo, "cat-file", "blob", blob)))
        for i in range(0, len(todo), 50):
            git(repo, "fetch", "-q", "--depth=1", "--filter=blob:none", "origin",
                *[f"+refs/pull/{n}/head:refs/pr/{n}" for n in todo[i:i + 50]])
        for n in todo:
            read(main, f"refs/pr/{n}")
        if st.get("main") and st["main"] != main:      # applications accepted since the last run
            git(repo, "fetch", "-q", "--depth=1", "--filter=blob:none", "origin", st["main"])
            read(st["main"], main)
        alerts = collect(texts, st)
        st["heads"], st["main"] = {str(n): heads[n] for n in latest}, main
        print(f"{len(todo)} new or changed applications, {len(texts)} token files, {len(alerts)} alerts", flush=True)
    text = ""
    for a in alerts:
        if text and len(text) + len(a) > 3500:
            st["queue"].append(text)
            text = ""
        text += ("\n\n" if text else "") + a
    if text:
        st["queue"].append(text)

def save(st):
    STATE.parent.mkdir(exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(STATE)

def flush(st):
    """Send queued alerts to Telegram. Unsent ones stay queued for the next run."""
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    api = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
    while st["queue"]:
        body = json.dumps({"chat_id": chat, "text": st["queue"][0], "link_preview_options": {"is_disabled": True}}).encode()
        for attempt in range(6):
            wait = 5 * (attempt + 1)
            req = urllib.request.Request(f"{api}/bot{token}/sendMessage", body, {"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req, timeout=20).close()
                break
            except urllib.error.HTTPError as e:        # never print the URL: it contains the token
                if e.code == 429:
                    wait = int(e.headers.get("Retry-After") or 30) + 1
                elif e.code < 500:
                    raise SystemExit(f"Telegram refused the message (HTTP {e.code}). Check the two secrets.")
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(wait)
        else:
            raise SystemExit("Telegram could not be reached. The alert will be retried.")
        st["queue"].pop(0)
        save(st)
        time.sleep(1)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--back", type=int, default=0, help="applications to read on the very first run")
    a = p.parse_args()
    st = json.loads(STATE.read_text()) if STATE.exists() else {"sent": {}, "queue": []}
    scan(st, a.back)
    save(st)
    print(f"{len(st['queue'])} messages to send", flush=True)
    flush(st)

if __name__ == "__main__":
    main()
