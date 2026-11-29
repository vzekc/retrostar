# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

RetroStar is a network monitoring and terminal access platform for VzEkC e.V. (German vintage computer club). It discovers retro computers connected to a network bridge, tracks their Ethernet protocols, and provides browser-based LAT terminal access through the lattice terminal server.

## Repository Structure

- **webserver/** - Main Node.js/Koa web application (see `webserver/CLAUDE.md` for detailed architecture)
- **db/** - PostgreSQL migration scripts managed by `db/migrate.sh`
- **ca/** - Certificate authority setup for OpenVPN
- **packages/** - Debian package sources: `retrostar-client` and `retrostar-display` (scripts, assembled with dpkg-deb), `latd` and `mopd`; base versions in `packages/versions`
- **scripts/** - Package build and apt repository publishing, used by CI
- **ansible/** - Setup of RetroStar routers: generic roles, `router.yml`, `bring-up` for a new card, and each router's `host_vars` (see `ansible/README.md`)
- **keys/** - Public half of the apt repository's signing key, and the repository's index page
- **systemd/** - Service unit files (webserver, bridge, openvpn, protomon)
- **lattice/** - The server's configuration of the lattice terminal server
- **Shell scripts** - Infrastructure utilities (bridge creation, user management, package building)

## Commands

All npm commands run from `webserver/`:

```bash
npm start              # Start server (port 3000, configurable via PORT)
npm run dev            # Dev server with hot reload (nodemon)
npm test               # Run tests (mocha + chai + supertest)
npm run format         # Format code with prettier
```

Database migrations (requires `PGDATABASE` env var):

```bash
db/migrate.sh up                   # Run pending migrations
db/migrate.sh new <description>    # Create new migration file
db/migrate.sh danger:reset         # Reset database (destructive)
```

## Packages and Deployment

CI (`.github/workflows/`) does both; nothing is deployed by hand.

- **packages.yml** builds `latd` and `mopd` for bookworm and trixie on amd64, arm64 and armhf (ARM under qemu), and `retrostar-client` and `retrostar-display` (`docs/retrostar-display.md`) once, then publishes them into the signed apt repository on the `gh-pages` branch, served at https://vzekc.github.io/retrostar/. A package's version counts the commits that touched `packages/<name>`, so it changes exactly when the package does; a file already in the pool is never replaced. The signing key is the `APT_SIGNING_KEY` secret. The armhf builds are Debian's ARMv7 armhf and do not run on ARMv6 Pis (Pi 1, Zero).
- On the server the checkout is `/opt/retrostar`, owned by the system user `retrostar` (home `/var/lib/retrostar`, groups `latticed` and `decnet-gateway`). The web server and protomon run as `retrostar` and reach PostgreSQL as the role of the same name; the OpenVPN servers run as root. The unit files in `/etc/systemd/system` are links to `systemd/` in the checkout. Run the scripts in the checkout (`ca/*.sh`) as `retrostar` (`sudo -u retrostar`).
- **deploy.yml** logs in as `retrostar` and runs `deploy.sh`: fetch main over HTTPS, `npm ci`, migrations, `systemctl daemon-reload`, restart `retrostar-webserver`. The key (`DEPLOY_SSH_KEY`) is restricted to that script in `/var/lib/retrostar/.ssh/authorized_keys`; `/etc/sudoers.d/retrostar` allows `retrostar` those two systemctl commands.
- The server runs the `lattice` package from https://code.netzhansa.com/hanshuebner/lattice (apt repository `https://code.netzhansa.com/api/packages/hanshuebner/debian stable main`) with `lattice/lattice.yml`: latticed on `br0`, offering LAT alone (`tcpip: false`), with the user socket `/run/latticed/users.sock` for the web terminal. The web server's user is in the group `latticed` to reach it.
- The server is DECnet node 23.1 (`RSTAR`), run by the `decnet-nml` package from the same apt repository: it answers NCP's SHOW and COPY KNOWN NODES from `GET /api/decnet/nodes` (`docs/decnet-nml.md`).
- Members set up their VPN access on the installation page: the web server signs a client certificate with the CA in `ca/data`, and `retrostar-openvpn-reload.path` has `retrostar-openvpn.service` reload, which starts the OpenVPN server on the configuration's port.
- Administrators manage users on the page `/users`. A user has a forum nickname or an email address (a forum login records both). Setting up a user creates the user and their VPN configuration and has the forum send them their user name and a password link valid for 7 days: a conversation to the forum nickname, else an email. The forum's endpoint comes from the WoltLab package `de.classic-computing.retrostar-message` (repo `woltlab-retrostar-message`); the web server reaches it with `FORUM_MESSAGE_URL` and `FORUM_MESSAGE_SECRET`. Setting up an existing user completes what is missing. Administrators also add and remove a user's VPN clients (configurations with their own certificate, port and server). Removing a client or deleting a user revokes the certificates in `ca/data/crl.pem`, which the OpenVPN servers check (`crl-verify`) and reread when it changes; deleting a user also revokes their DECnet gateway clients, releases their DECnet blocks and deletes their hosts. The reload of `retrostar-openvpn.service` stops OpenVPN servers whose configuration is gone.
- `install.sh` (`webserver/templates/install.sh.ejs`) adds the apt repository and installs `retrostar-client`. The package's `preinst` asks for the installation key only on a first installation without `/etc/retrostar/openvpn.conf`; `RETROSTAR_INSTALL_KEY` supplies it unattended.

## Code Style

Prettier (configured in `webserver/.prettierrc.json`): no semicolons, single quotes, 2-space indent, 80-char width.

## Testing

Tests require a running PostgreSQL instance. The test fixture creates an isolated database (`retrostar-test-{pid}`) per run and tears it down after. Tests live in `webserver/test/`.

## Key Infrastructure Dependencies

The server interacts with Linux-specific tools at runtime:
- `bridge fdb show` for host discovery on `br0`
- `tcpdump` on `br0` for protocol monitoring
- latticed's user socket for LAT terminal sessions and the list of LAT services
- TAP interface files in `/var/run/retrostar/clients/`
- decnet-gateway's control socket for members' DECnet gateway clients (`docs/decnet-gateway.md`)

These won't be available in typical development environments; the webserver still starts but bridge/protocol features will be inactive.

## Environment Setup

Copy `webserver/.env.sample` to `webserver/.env`. Requires PostgreSQL connection (standard `PG*` env vars) and OIDC provider settings for forum-based authentication.
