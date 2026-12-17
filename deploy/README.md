# Cloud deployment (unattended install)

Tooling to ship the 3x-ui panel via unattended install, with **per-instance
credentials generated on first boot** (never `admin/admin`, never a shared
session secret). Works on amd64 and arm64.

| Path | What it is | Use when |
| --- | --- | --- |
| [`cloud-init/`](cloud-init/) | Generic cloud-init user-data (unattended `install.sh`) | Any cloud, no image build |
| [`marketplace/hetzner/`](marketplace/hetzner/) | Hetzner Cloud notes | Hetzner deployments |
| [`test/`](test/) | Container smoke test | Verifying the install path |

## How it works

`install.sh` runs unattended when `XUI_NONINTERACTIVE=1` or stdin is not a TTY.
Each instance installs and configures itself with random credentials. See
[`cloud-init/README.md`](cloud-init/README.md).

## Unattended install knobs

`install.sh` reads these env vars in non-interactive mode (all optional; unset ⇒
secure random / default):

`XUI_USERNAME`, `XUI_PASSWORD`, `XUI_PANEL_PORT`, `XUI_WEB_BASE_PATH`,
`XUI_SSL_MODE` (`none`|`ip`|`domain`, default `none`), `XUI_DOMAIN`,
`XUI_ACME_EMAIL`, `XUI_ACME_HTTP_PORT` (ACME HTTP-01 listener port, default `80`),
`XUI_SSL_IPV6` (explicit public IPv6 literal to add to an `ip`-mode cert),
`XUI_SERVER_IP` (fallback IP for the displayed access URL when auto-detection fails),
`XUI_DB_TYPE` (`sqlite`|`postgres`), `XUI_DB_DSN`.

The resulting credentials are written to `/etc/x-ui/install-result.env` (mode 600).

### IPv6 in IP certificates

Unattended installation never discovers or includes IPv6 unless you explicitly
set `XUI_SSL_IPV6` to one public IPv6 address. Unset or empty means IPv4 only;
`auto`, a subnet (`/64`), a zone ID (`%eth0`), and malformed or nonpublic addresses
are rejected. An invalid explicit value fails the SSL setup before stopping the
panel or requesting a certificate; the install itself continues over plain HTTP.

Interactive installation discovers locally assigned global IPv6 addresses and
offers confirmation, numbered selection, manual entry, or skipping. Stable
addresses are preferred to temporary privacy addresses, and a default-route
source is labelled when available. A routed prefix is not a certificate address.

Dual-stack issuance requires acme.sh **3.1.5+**, socat, and working local IPv4 and
IPv6 listeners. The installer checks both families on the chosen listener port
and sends both listen flags so acme.sh saves them for renewal. External port
**80 must reach that listener over both addresses**, including when
`XUI_ACME_HTTP_PORT` selects another internal port. A local probe cannot verify
the provider firewall or external forwarding; the CA validates each IP SAN.
Failure never silently drops the configured IPv6 or deletes the prior certificate.

## Node domain preflight service

The inbounds page's **Preflight** button asks the Linux host to apply
`deploy/setup-domain.sh` (Cloudflare DNS-01 + Let’s Encrypt, certificate
deployment and a daily renewal check at 03:17 server time). On the host:

```bash
sudo bash /opt/3x-ui/deploy/install-domain-worker.sh
```

This installs `threeui-domain.socket` and `threeui-domain@.service`, which run
`deploy/setup-domain.sh --panel` as root per request over
`/run/threeui-domain/control.sock`. When the panel runs in Docker, mount that
directory into the container read-only:

```bash
docker compose -f docker-compose.yml -f deploy/domain-panel.compose.yml up -d
```

The panel only accepts public standalone node subdomains (not the panel's own
domain), checks the current Cloudflare record before asking for confirmation,
and refuses to overwrite a changed record or proxied A record unless the full
domain is retyped. The Cloudflare API token is stored by the host worker in
`ssl/secrets/cloudflare.ini` for renewal; task history is kept in
`ssl/preflight.json` without tokens or email. The panel process does not need
DNS or certificate credentials itself.

Preflight publishes the certificate chain and private key at
`cert/current/fullchain.pem` and `cert/current/privkey.pem` in the project.
In Docker these are available at `/root/cert/current/fullchain.pem` and
`/root/cert/current/privkey.pem`, the default TLS paths in the inbound form.
A relative symlink follows the domain's active certificate, so renewal updates
both paths together. Existing per-domain paths continue to work, and the next
preflight run or renewal creates the fixed paths for existing deployments.
Git ignores the entire `cert/` and `ssl/` directories.

The original interactive workflow (`sudo bash deploy/setup-domain.sh`,
plus `--dns`, `--cert`, `--check`, `--verify`, `--renew`, `--test-renew`,
`--status`) remains available on the host.
