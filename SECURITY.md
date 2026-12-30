# Security policy

## Supported versions

Security fixes land on `main` and ship with the next tagged release — there
is no long-lived branch maintenance.

| Release | Support |
| --- | --- |
| latest tag / latest `jolt-agent` on the release channel | ✅ supported |
| earlier releases | update first, then report |

The integration tracks Home Assistant **2026.12**; the agent supports the
device Pythons (3.10–3.14). GitHub Releases are the distribution channel;
PyPI mirrors the agent package.

## Reporting a vulnerability

Preferred: **GitHub — Security → Report a vulnerability** on
`ms1design/jolt` (private, no public disclosure before the tagged fix).
Non-sensitive hardening notes can be a regular issue.

Contact: Mieszko Syty \<mieszko@ms1design.pl\>.

Please include:

- affected side — the integration (`custom_components/jolt`) or the agent
  (`jolt_agent`) — and the release/tag
- Home Assistant version and host board (Jetson model / DGX Spark)
- minimal reproduction and agent logs, with **tokens redacted** — the agent
  token grants full control-plane access (services, updates, power)

## Scope & posture (what is already true)

- **LAN-only**: the agent binds the LAN interface; no cloud round-trips, no
  telemetry, runtime deps limited to the agent's own host.
- **Auth**: bearer token on every route; token lives `0600` on device,
  rotates with zero downtime; grace window on rotation.
- **mDNS token exposure**: Home Assistant discovery advertises `tk=` in the
  LAN mDNS TXT records (prefilled into the user-confirmed discovery modal), and the avahi service file
  (`/etc/avahi/services/jolt.service`) is mode `0644` because `avahi-daemon`
  may run as an unprivileged user — local users and same-segment mDNS
  listeners can read the advertised token. The state-dir token remains `0600`;
  rotate with `jolt-agent token --rotate` and restart the agent to refresh the
  announcement. Oversized tokens are dropped from the TXT set rather than
  emitted as invalid records.
- **Updates**: the agent re-verifies the release (sha256 digest + manifest
  version) after download and before install; a failed upgrade rolls back to
  the previous release.
- **Update trust model**: the GitHub release lane proves *integrity* (the
  channel manifest carries the tarball SHA-256, the embedded release manifest
  carries the tree code digest) over HTTPS from `github.com/ms1design/jolt`;
  *authenticity* rests on the repository's write access and GitHub account
  security (the manifest's `url` and `sha256` share that trust domain — an
  actor who can replace release assets can replace both). The PyPI lane is
  covered independently by OIDC trusted publishing and PEP 740 attestations
  from `pypa/gh-action-pypi-publish`. Treat release-asset write access — and
  any future repository transfer — as a security-sensitive change.
- **Secrets**: HA long-lived tokens live in the config entry; agent tokens on
  the device filesystem — never committed. CI needs no stored repository
  secrets (PyPI uses OIDC trusted publishing); any optional manual PyPI upload
  token lives outside the repo, and the repo ships placeholders only.
