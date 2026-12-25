# USDT pilot units

2026-12-25 · [Deploy units](README.md) · [Offline signer](../payout-signer/USDT.md)

The pilot is not enabled. There is no timer, and the units were never run with
the real programs on a systemd host. CI runs them with stub programs only.

## Files

All are owned by `root:root`.

| File | Install as | Mode |
|---|---|---|
| `payout-usdt.sysusers.conf` | `/etc/sysusers.d/payout-usdt.conf` | `0644` |
| `payout-usdt.tmpfiles.conf` | `/etc/tmpfiles.d/payout-usdt.conf` | `0644` |
| `payout-usdt-verify@.service` | `/etc/systemd/system/` | `0644` |
| `payout-usdt-sign@.service` | `/etc/systemd/system/` | `0644` |

## Users, directories and keys

`payout-usdt-verify` checks a request and `payout-usdt-sign` signs it. Both are
in `payout-usdt-in`. They share nothing with the ASPORE signer.

| Path | Owner, mode | Content |
|---|---|---|
| `/var/lib/payout-usdt` | `root:root`, `0755` | parent |
| `/var/lib/payout-usdt/in` | `root:payout-usdt-in`, `2750` | input files, written by root only |
| `/var/lib/payout-usdt/out` | `root:payout-usdt-sign`, `2770` | signed envelopes |
| `/var/lib/payout-usdt/decisions` | `payout-usdt-verify:payout-usdt-sign`, `2750` | approvals and verification marks |
| `/var/lib/payout-usdt-signer` | `payout-usdt-sign`, `0700` (StateDirectory) | ledger, `pause` |
| `/etc/payout-usdt` | `root:payout-usdt-sign`, `0750` | configuration |
| `/etc/payout-usdt/signer.toml` | `root:payout-usdt-sign`, `0640` | signer config |
| `/etc/payout-usdt/keypair.json` | `root:root`, `0600` | key, delivered by `LoadCredential=` |

In `signer.toml` use the USDT settings from the signer docs with
`approval_dir = "/var/lib/payout-usdt/decisions"`, `ledger_path` and
`pause_file` under `/var/lib/payout-usdt-signer/` and
`keypair_credential = "keypair"`.

## Install order

1. `install -D -m 0644 payout-usdt.sysusers.conf /etc/sysusers.d/payout-usdt.conf && systemd-sysusers /etc/sysusers.d/payout-usdt.conf`
2. `install -D -m 0644 payout-usdt.tmpfiles.conf /etc/tmpfiles.d/payout-usdt.conf && systemd-tmpfiles --create /etc/tmpfiles.d/payout-usdt.conf`
3. Install the signer into its own virtual environment, owned by `root` and not
   writable by others. Never reuse `/opt/payout-signer`: the ASPORE signer runs
   from there. The Python must be 3.12 or newer and readable by both users, so
   name a system one. From the repository root:
   `UV_PROJECT_ENVIRONMENT=/opt/payout-usdt-signer uv sync --project ops/payout-signer --frozen --no-dev --no-editable --python /usr/bin/python3`
4. Check it. The command must print nothing and exit 0:
   `sudo -u payout-usdt-verify /opt/payout-usdt-signer/bin/python -I -c 'import payout_signer.verified'`
5. Put `signer.toml` and `keypair.json` in place with the owners and modes above.
6. `install -m 0644 'payout-usdt-verify@.service' 'payout-usdt-sign@.service' /etc/systemd/system/ && systemctl daemon-reload`
