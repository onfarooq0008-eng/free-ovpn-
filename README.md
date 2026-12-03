# VPN Gate → GitHub OVPN Sync

Automatically fetch working OpenVPN (.ovpn) configs from
[VPN Gate](https://www.vpngate.net/), validate them, and publish them to a
GitHub repo together with a JSON manifest your Android APK can consume.

## What it does

1. Calls the VPN Gate iPhone API (http://www.vpngate.net/api/iphone/).
2. Keeps OpenVPN entries only.
3. Probes each server's OpenVPN port (TCP connect) — unreachable servers are dropped.
4. Writes one .ovpn file per server into ovpns/.
5. Writes servers.json — the manifest your APK downloads.
6. Commits and pushes to GitHub (GitHub Actions, or locally).

## Repository layout

vpn-gate-sync/
├── src/fetch_vpns.py        # fetcher / validator / committer (stdlib only)
├── config.example.json      # copy to config.json and tweak
├── requirements.txt         # no third-party deps required
├── .gitignore
├── README.md
├── servers.json             # generated manifest (consumed by the APK)
└── ovpns/                   # generated .ovpn config files
.github/
└── workflows/vpn-sync.yml   # scheduled GitHub Action

## Git flow

| Branch | Purpose |
|--------|---------|
| main | Production data. The sync workflow commits fresh .ovpn files + servers.json here. Your APK points at main raw URLs. |
| develop | Integration branch for changes to the sync tooling itself. |
| feature/* | New features / fixes to fetch_vpns.py or the workflow. |

Typical feature flow: feature/* → PR → develop → PR → main.
The automated VPN data sync commits straight to main (it is data, not code) with [skip ci] in the commit message so it does not retrigger builds.

### Branch protection (recommended)
Protect main and require a passing review/PR for manual changes; allow the automation identity to push the scheduled sync.

## One-time setup

1. Create your GitHub repo and clone it.
2. Copy this folder into the repo root and create config.json:

   cp -r vpn-gate-sync/* <repo>/
   cp vpn-gate-sync/config.example.json <repo>/config.json

3. Edit config.json (max servers, countries allow-list, timeout, etc.).
4. Add a Personal Access Token with repo scope as a GitHub Actions secret named
   GH_PAT (Settings → Secrets and variables → Actions).

## Running locally

python vpn-gate-sync/src/fetch_vpns.py

Requires git on PATH and a GH_TOKEN env var to push. Set GIT_AUTO_COMMIT=0 to
only regenerate files locally without committing.

## GitHub Actions (scheduled sync)

Create .github/workflows/vpn-sync.yml (committed in this repo). It runs every
6 hours and on manual dispatch, then pushes updated configs to main.

Required secret: GH_PAT — personal access token with repo scope.

## servers.json — the manifest for your Android APK

Example entry:

{
  "schema": "v1",
  "updated_at": "2026-12-03T20:00:00Z",
  "source": "http://www.vpngate.net/api/iphone/",
  "repository": "you/repo",
  "branch": "main",
  "count": 2,
  "servers": [
    {
      "id": "jp-203.0.113.10",
      "name": "VPN Gate Japan",
      "host": "203.0.113.10",
      "config_host": "203.0.113.10",
      "port": 1194,
      "protocol": "UDP",
      "country": "JP",
      "country_long": "Japan",
      "score": 3210,
      "ping_ms": 42,
      "speed_mbps": 8.5,
      "sessions": "12",
      "uptime": "780234",
      "reachable": true,
      "config_file": "ovpns/JP_203.0.113.10_1194.ovpn",
      "config_url": "https://raw.githubusercontent.com/you/repo/main/ovpns/JP_203.0.113.10_1194.ovpn",
      "updated_at": "2026-12-03T20:00:00Z"
    }
  ]
}

### How the APK uses it

1. Download servers.json from:
   https://raw.githubusercontent.com/<user>/<repo>/main/servers.json
2. Show the list (name, country, score, ping, speed).
3. When the user picks a server, download its config_url (.ovpn file).
4. Feed the .ovpn to OpenVPN for Android / your VpnService wrapper:
   - remote host + port + protocol come from the manifest (host/port/protocol)
   - or parse the downloaded .ovpn (lines starting with remote, ca/cert/key blocks, etc.)
5. Connect.

## config.json reference

| Key | Default | Meaning |
|-----|---------|---------|
| max_servers | 100 | max servers kept (sorted by VPN Gate score) |
| max_workers | 12 | parallel TCP probe threads |
| connect_timeout_sec | 4 | seconds per TCP probe |
| min_score | 0 | drop entries below this VPN Gate score |
| countries | [] | empty = all countries; e.g. ["JP","US","SG"] |
| require_reachable | true | drop servers whose OpenVPN port does not answer |
| branch | main | branch to commit synced data to |

## License

MIT. VPN Gate data belongs to the University of Tsukuba — check their
terms of use before redistributing.
