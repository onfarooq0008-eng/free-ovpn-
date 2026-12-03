#!/usr/bin/env python3
"""
VPN Gate OVPN syncer.

Fetch free OpenVPN configs from https://www.vpngate.net/, keep the ones whose
OpenVPN port answers a TCP probe, write .ovpn files plus an Android-friendly
servers.json manifest, and (optionally) commit everything to GitHub.

Environment variables (all optional, defaults shown):
  VPNGATE_API        http://www.vpngate.net/api/iphone/
  MAX_SERVERS        150            (servers kept, sorted by VPN Gate score)
  MAX_WORKERS        12             (parallel TCP probes)
  CONNECT_TIMEOUT    4              (seconds per TCP probe)
  GITHUB_REPOSITORY  owner/repo     (set by GitHub Actions)
  GITHUB_REF_NAME    main           (branch to commit to; set by GitHub Actions)
  GH_TOKEN           <personal access token with repo scope>
  GIT_AUTO_COMMIT    1              (set 0 to only write files, no git)

A local config.json may override max_servers, connect_timeout_sec,
max_workers, min_score, countries (allow list), require_reachable.
"""

import base64
import json
import os
import re
import socket
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.request import Request, urlopen

API_URL = os.environ.get("VPNGATE_API", "http://www.vpngate.net/api/iphone/")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.environ.get("REPO_DIR", os.path.dirname(HERE))
OVPN_DIR = os.path.join(REPO_DIR, "ovpns")
MANIFEST_PATH = os.path.join(REPO_DIR, "servers.json")
CONFIG_PATH = os.path.join(REPO_DIR, "config.json")

MAX_SERVERS = int(os.environ.get("MAX_SERVERS", "150"))
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "12"))
CONNECT_TIMEOUT = float(os.environ.get("CONNECT_TIMEOUT", "4"))
GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "")
GITHUB_REF = os.environ.get("GITHUB_REF_NAME", "main")
GH_TOKEN = os.environ.get("GH_TOKEN", "")
GIT_AUTO_COMMIT = os.environ.get("GIT_AUTO_COMMIT", "1") == "1"
INLINE_CONFIG = os.environ.get("INLINE_CONFIG", "0") == "1"

FIELDS = [
    "HostName", "IP", "Score", "Ping", "Speed", "CountryLong", "CountryShort",
    "NumVpnSessions", "TotalSession", "Traffic", "Uptime", "Type", "Operator",
    "Message", "OpenVPN_ConfigData_Base64",
]
REMOTE_RE = re.compile(r"^\s*remote\s+(\S+)\s+(\d+)\s+(\w+)", re.MULTILINE)
LF = chr(10)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    return {
        "max_servers": int(os.environ.get("MAX_SERVERS", cfg.get("max_servers", MAX_SERVERS))),
        "max_workers": int(os.environ.get("MAX_WORKERS", cfg.get("max_workers", MAX_WORKERS))),
        "connect_timeout": float(os.environ.get("CONNECT_TIMEOUT", cfg.get("connect_timeout_sec", CONNECT_TIMEOUT))),
        "min_score": float(cfg.get("min_score", 0)),
        "countries": [str(c).upper() for c in cfg.get("countries", [])],
        "require_reachable": bool(cfg.get("require_reachable", True)),
        "branch": GITHUB_REF or cfg.get("branch", "main"),
    }


def fetch_csv():
    req = Request(API_URL, headers={"User-Agent": "VPNGate-Sync/1.0"})
    with urlopen(req, timeout=60) as resp:
        raw = resp.read()
    return raw.decode("utf-8", errors="replace")


def parse_servers(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split(",", len(FIELDS) - 1)
        if len(parts) != len(FIELDS):
            continue
        row = dict(zip(FIELDS, parts))
        if row["Type"].strip().lower() != "openvpn":
            continue
        if not row["OpenVPN_ConfigData_Base64"].strip():
            continue
        out.append(row)
    return out


def decode_config(row):
    return base64.b64decode(row["OpenVPN_ConfigData_Base64"]).decode("utf-8", errors="replace")


def probe(host, port, timeout):
    """True if the OpenVPN port answers a TCP connection."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def process_server(row, cfg):
    """Return (manifest_entry, ovpn_filename, ovpn_text) or None."""
    try:
        ovpn = decode_config(row)
    except Exception:
        return None

    m = REMOTE_RE.search(ovpn)
    if not m:
        return None
    config_host = m.group(1)
    port = int(m.group(2))
    proto = m.group(3).upper()
    ip = row["IP"].strip()
    country = row["CountryShort"].strip().upper()

    if cfg["countries"] and country not in cfg["countries"]:
        return None

    try:
        score = float(row["Score"])
    except ValueError:
        score = 0.0
    if score < cfg["min_score"]:
        return None

    reachable = False
    if cfg["require_reachable"]:
        reachable = probe(config_host, port, cfg["connect_timeout"])
        if not reachable:
            return None

    safe_cc = re.sub(r"[^A-Za-z0-9]", "_", country) or "XX"
    fname = f"{safe_cc}_{ip}_{port}.ovpn"

    try:
        ping = float(re.sub(r"[^\d.]", "", row["Ping"])) if row["Ping"].strip() else None
    except ValueError:
        ping = None
    try:
        speed_mbps = round(float(row["Speed"]) / 1_000_000, 2)
    except ValueError:
        speed_mbps = None

    entry = {
        "id": f"{country.lower()}-{ip}",
        "name": row["HostName"].strip() or f"VPN Gate {country}",
        "host": ip,
        "config_host": config_host,
        "port": port,
        "protocol": proto,
        "country": country,
        "country_long": row["CountryLong"].strip(),
        "score": int(score) if float(score).is_integer() else round(score, 2),
        "ping_ms": ping,
        "speed_mbps": speed_mbps,
        "sessions": row["NumVpnSessions"].strip(),
        "uptime": row["Uptime"].strip(),
        "reachable": reachable,
        "config_file": f"ovpns/{fname}",
        "config_url": raw_url(fname),
        "updated_at": now_iso(),
    }
    if INLINE_CONFIG:
        entry["config"] = ovpn
    return entry, fname, ovpn


def raw_url(fname):
    if GITHUB_REPO:
        return f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_REF}/ovpns/{fname}"
    return ""


def git(cmd, **kw):
    return subprocess.run(cmd, shell=True, cwd=REPO_DIR,
                          capture_output=True, text=True, **kw)


def commit_and_push(branch):
    if not GH_TOKEN or not GITHUB_REPO:
        print("[git] GH_TOKEN or GITHUB_REPOSITORY missing — skipping commit/push")
        return
    git('git config user.name "vpn-sync[bot]"')
    git('git config user.email "vpn-sync[bot]@users.noreply.github.com"')
    git(f"git checkout -B {branch}")
    git("git add ovpns servers.json")
    res = git(f'git commit -m "chore: sync VPN Gate configs ({now_iso()}) [skip ci]"')
    if res.returncode != 0:
        print("[git] commit:", (res.stderr or res.stdout or "").strip() or "nothing to commit")
        return
    git(f'git remote set-url origin https://x-access-token:{GH_TOKEN}@github.com/{GITHUB_REPO}.git')
    res = git(f"git push origin {branch}")
    if res.returncode != 0:
        print("[git] push failed:", (res.stderr or res.stdout or "").strip())
    else:
        print("[git] pushed to", branch)


def main():
    cfg = load_config()
    print(f"[vpn-sync] fetching {API_URL}")
    text = fetch_csv()
    rows = parse_servers(text)
    print(f"[vpn-sync] {len(rows)} OpenVPN entries in CSV")

    def _score(row):
        try:
            return float(row["Score"])
        except ValueError:
            return 0.0

    rows.sort(key=_score, reverse=True)
    rows = rows[: cfg["max_servers"] * 3]  # probe extra, some will fail

    os.makedirs(OVPN_DIR, exist_ok=True)
    servers = []
    seen = set()
    lock = threading.Lock()

    def handle(row):
        res = process_server(row, cfg)
        if not res:
            return None
        entry, fname, ovpn = res
        with lock:
            key = (entry["country"], entry["host"], entry["port"])
            if key in seen or len(servers) >= cfg["max_servers"]:
                return None
            seen.add(key)
            path = os.path.join(OVPN_DIR, fname)
            with open(path, "w", encoding="utf-8") as f:
                f.write(ovpn)
                f.write(LF)
            servers.append(entry)
        return entry

    with ThreadPoolExecutor(max_workers=cfg["max_workers"]) as pool:
        futures = [pool.submit(handle, r) for r in rows]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception as e:
                print("[vpn-sync] worker error:", e)

    servers.sort(key=lambda s: (-s["score"], s["ping_ms"] if s["ping_ms"] is not None else 9999))
    keep = {s["config_file"] for s in servers}
    for name in os.listdir(OVPN_DIR):
        p = os.path.join(OVPN_DIR, name)
        rel = f"ovpns/{name}".replace(os.sep, "/")
        if os.path.isfile(p) and rel not in keep:
            os.remove(p)

    manifest = {
        "schema": "v1",
        "updated_at": now_iso(),
        "source": API_URL,
        "repository": GITHUB_REPO or None,
        "branch": GITHUB_REF,
        "count": len(servers),
        "servers": servers,
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
        f.write(LF)

    print(f"[vpn-sync] wrote {len(servers)} servers -> {MANIFEST_PATH}")
    print(f"[vpn-sync] ovpn files -> {OVPN_DIR}")

    if GIT_AUTO_COMMIT:
        commit_and_push(cfg["branch"])


if __name__ == "__main__":
    main()
