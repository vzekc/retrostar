# retrostar-display — "DECnet live"

A traffic display for an exhibition's RetroStar router: a full-screen page in
the style of an amber VT terminal that shows, once a second, what happens on
the network of the old machines:

- two graphs, the last 3 minutes in (up) and out (down): the LAN with the old
  machines (`eth0`) and the uplink (`wlan0`)
- frames per second by protocol: DECnet, LAT, MOP, IP, other
- `$ SHOW KNOWN NODES`: the DECnet nodes heard (their hellos) and the LAT
  services announced; when there are more than fit, the lists turn their
  pages every 6 seconds
- events: nodes coming and going, DECnet logical links opened and closed

Made for a Raspberry Pi 3 in a pi-top 1 (1366×768 screen) with Raspberry Pi
OS (desktop); it needs Python 3's standard library, Chromium and curl.

## Installation

On a RetroStar router, set up with the `install.sh` from the installation page,
the RetroStar apt repository is already there, so one line installs the display,
and `apt upgrade` keeps it up to date with the rest of the system:

```sh
sudo apt install retrostar-display
```

That starts `retrostar-display.service` (at boot too), which serves the page
on http://127.0.0.1:8023/ only, and after the next desktop login
`/etc/xdg/autostart/retrostar-display.desktop` opens it full screen with
`retrostar-display-kiosk`. A first installation also switches screen blanking
off with `raspi-config`. A Pi without a desktop runs only the service.

The service runs as its own unprivileged user with only `CAP_NET_RAW`, to read
frames. It reads them on the bridge that the LAN interface is a port of (`br0`
on a RetroStar router), or on the LAN interface itself if there is no bridge.
On the bridge it sees every frame once, from the LAN and from the tunnel, so
the nodes and LAT services of the whole RetroStar network show up even while
nothing is plugged into `eth0`. It looks for the bridge again every 10 seconds,
so a bridge that comes up after the service is found too. It puts that
interface into promiscuous mode: a card would otherwise not even take the
DECnet hellos (multicast), and a bridge would pass up only what is meant for
the Pi itself. It sends nothing on the LAN and stores only the node list.

## Settings

- `/etc/default/retrostar-display`: the interfaces and the other options of
  `retrostar-display.py`; after a change
  `sudo systemctl restart retrostar-display`.
- Node names come from the server's list, `GET /api/decnet/nodes`, fetched
  every 15 minutes and kept in the state directory for a start without
  internet. `/etc/retrostar-display/nodes` (`NAME ADDRESS` per line, `;`
  comments), if it is there, adds names or overrides the server's.
- To keep the page from opening on a desktop: a copy of
  `retrostar-display.desktop` in `~/.config/autostart/` with the line
  `Hidden=true`.

## Operation

```sh
systemctl status retrostar-display    # is the service running?
journalctl -u retrostar-display       # its messages
retrostar-display-kiosk               # opens the page again
```

Esc or Ctrl+W on the page ends the full-screen browser; it comes back only
after a crash, or at the next login.

## From dnlive before the package

The display was first dnlive, installed with its own `install.sh` into
`/opt/dnlive`. Left there, it holds the port and opens a second browser, so
remove it, in its unpacked folder:

```sh
sudo ./install.sh --remove
```

Or by hand: `sudo systemctl disable --now dnlive`, then
`sudo rm -r /etc/systemd/system/dnlive.service /opt/dnlive ~/.config/autostart/dnlive.desktop`.
Local node names from `/opt/dnlive/nodes` go to `/etc/retrostar-display/nodes`.

The sources are in [`packages/retrostar-display`](../packages/retrostar-display).
They are free software under the GNU GPL, version 2 or later.
