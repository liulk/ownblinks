# OwnBlinks: Self-Hosted OwnTracks + Blink Geofencing

![Logo](ownblinks.svg)

OwnBlinks is a very small self-hosted geofencing solution using
[OwnTracks] and Blink cameras.  OwnBlinks is not affiliated with
either OwnTracks or Blink (Amazon).

[OwnTracks]: https://owntracks.org/

![Mock Screenshot](docs/mock.jpg)

The idea is to arm a Blink sync module when all devices exit a region,
and disarm it when at least one device enters a region.  Devices
report their location and transition events to OwnBlinks using region
names defined in the OwnTracks app named after the Blink sync module.

Blink credentials stay with the server (OwnBlinks) so untrusted
devices can participate in the geofencing.

How it compares with alternatives:

  * IFTTT uses two location triggers on device, one arms Blink when
    the device leaves a region, and another disarms Blink when the
    device enters a region.  It does not work well with multiple
    devices.  False triggers also repeatedly arm and disarm.

    IFTTT does not require self-hosting, but the location triggers now
    easily exceed the free monthly credit and will require a paid
    subscription.

  * [GeoCam] like IFTTT does not require self-hosting and works with
    only a single device.  Blink credential stays on the device.

  * [Home Assistant] is another self-hosting geofencing solution that
    supports multiple devices, but it requires you to download a
    virtual machine image around 6 GB and requires 32 GB of disk
    space.

OwnBlinks requires about 105 MB on disk for the Python requirements.
The actual code is about 400 lines of Python and another 400 lines
of HTML and CSS.

[GeoCam]: https://matteotomasini.com/blog/building-geocam-blink-geofencing/
[Home Assistant]: https://www.home-assistant.io/

OwnBlinks started life as this Google Gemini prompt:
https://share.google/aimode/Y3uuDrvWnkGCTOq58

## Usage

 1. Self-Hosting: Follow Security Requirements and Host the Server
    (see below).
 2. Authenticate: Open the browser UI and login with your Blink email
    and password.
 3. Verify 2FA: Check your email or SMS for the Blink verification PIN
    and submit it in the browser UI.  Once verified,
    `blink_creds.json` is saved automatically so future server
    restarts authenticated seamlessly.
 4. Install app: Install the [OwnTracks] app.
 5. Configure app: In the app, configure [OwnTracks HTTP] reporting,
    then add a "Waypoint" with the same name (description) as the
    Blink sync module with the desired coordinate and radius.  Leave
    the app running in "Significant Changes" mode.

[OwnTracks HTTP]: https://owntracks.org/booklet/tech/http/

Monitor the number of devices in region and the sync module arm status
in the browser UI.

## Security Requirements

### Network Access

  * OwnBlinks must be reachable by the OwnTracks app while the mobile
    device is on a mobile network away from home, so the server must
    be reachable from the public Internet.  Here is a good
    [Self-Hosting] guide.

  * OwnBlinks does not need direct network access to the Blink sync
    module, as blinkpy drives the Blink sync module through the Blink
    service.

[Self-Hosting]: https://hackaday.com/2022/03/15/run-your-own-server-for-fun-and-zero-profit/

### Authentication

OwnBlinks does not perform authentication of its clients (the browser
and the OwnTracks app).  It is highly recommended to put OwnBlinks
behind a reverse proxy that does all the authentication and
certificate renewal, e.g. using [Caddy] with the [caddy-security]
plugin for WebAuthn support.

[Caddy]: https://caddyserver.com/
[caddy-security]: https://github.com/greenpau/caddy-security

For other reverse proxy servers, consider configuring at least HTTP
basic authentication (for OwnTracks) or the [WebAuthn Proxy] (for
browser UI).  The reverse proxy should also handle TLS certificate
renewal, e.g. using [Let's Encrypt] with [acme-poly].

[WebAuthn Proxy]: https://github.com/Quiq/webauthn_proxy
[Let's Encrypt]: https://letsencrypt.org/
[acme-poly]: https://github.com/liulk/acme-poly

### Web Security

OwnBlinks does not set cookies, but it is recommended to host it on
its own subdomain, e.g. `ownblinks.example.com`.

OwnBlinks uses Javascript served by `unpkg.com` for HTMX and Mustache
client side template.  This may be a concern for supply chain attack
vectors.

### Server Environment

OwnBlinks should run natively anywhere Python runs.  It is developed
on MacOS and tested on Debian Linux.

It is highly recommended to run OwnBlinks as its own unprivileged
user.  Containers are recommended but optional.

Filesystem:

  * OwnBlinks stores blinkpy credentials in `blink_creds.json` on the
    local filesystem.

  * OwnBlinks stores a sqlite3 database either on the local filesystem
    (optional) or in memory (fallback).

OwnBlinks is not designed to run on serverless platform-as-a-service
for the following reasons:

  * OwnBlinks does not perform its own user authentication.  The
    serverless platform must provide infrastructure level gatekeeping.

  * Serverless environment wipes in memory states whenever it shuts
    down the instance on idling.  This may cause OwnBlinks to forget
    there are other devices in a region and arm the Blink sync module
    erroneously, but should not be a big deal if devices are reporting
    their locations periodically.

## Host the Server

The following instructions are provided for running OwnBlinks on
Debian.  You may adapt these commands for another distribution or
Dockerfile.

As root:

```shell
apt install -y python3-venv  # Debian, Ubuntu

if ! id ownblinks > /dev/null; then
  useradd --system ownblinks --user-group --shell /bin/sh --home /srv/ownblinks
fi

chown -R ownblinks:ownblinks /srv/ownblinks

su - ownblinks -c 'mkdir -p /srv/ownblinks/src && cd /srv/ownblinks/src && git clone https://github.com/liulk/ownblinks.git && make -C ownblinks venv'
```

Assuming we are using systemd to start OwnBlinks on boot and monitor
running status, adapt this systemd unit file and place it in
`/etc/systemd/system/ownblinks.service`:

```systemd
[Unit]
Description=ownblinks
After=network-online.target

[Service]
User=ownblinks
Group=ownblinks
Type=simple
WorkingDirectory=/srv/ownblinks/src/ownblinks
#LogsDirectory=ownblinks        # Optional: see below
#StateDirectory=ownblinks       # Optional: see below
#RuntimeDirectory=ownblinks     # Optional: see below
ExecStart=/srv/ownblinks/venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1

[Install]
WantedBy=multi-user.target
```

Then run as root again:

```
systemctl daemon-reload
systemctl enable ownblinks.service
systemctl start ownblinks.service
```

If `LogsDirectory` is provided (as environment variable
`LOGS_DIRECTORY`), it will be used to log the locations reported by
OwnTracks.  It is entirely optional and only serves development
purpose.  Enabling comes with privacy risk.

If `StateDirectory` is provided (as environment variable
`STATE_DIRECTORY`), it will be used to persist devices in region
across multiple uvicorn workers.  Alternatively, `RuntimeDirectory`
(environment variable `RUNTIME_DIRECTORY`) may be used instead to not
persist device states across reboot.  If both are omitted, OwnBlinks
will use an in-memory sqlite3 database, which only works when setting
`uvicorn --workers 1`.

## Local Development

The `Makefile` contains recipes for local development.  In particular,
`make dev` (the default target) installs the venv with all
prerequisites and runs the development server.

## Important Caveats

  * Rate Limiting. blinkpy throttles requests via `refresh_rate`
    (defaulting to 30 seconds). Avoid polling endpoints or calling
    blink.refresh(force=True) more than once every 60 seconds, or
    Blink's servers may temporarily throttle or block your account.
    [1] (https://github.com/fronzbot/blinkpy)
  * Single Worker. Gemini suggests running Uvicorn/FastAPI on a single
    worker (`--workers 1`) because blinkpy maintains stateful tokens
    and rate-limit timers in memory.
  * CDN.  If you front OwnBlinks with a CDN, they tend to cache
    stylesheets very aggressively.  Purge at least
    `https://<hostname>/style.css` after each upgrade to ensure
    correct rendering of the browser UI.
