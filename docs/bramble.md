# Bramble

Password manager on trial beside KeePassXC. The desktop app runs on elster
and penrose, a headless copy on imladris keeps the vault always online and
backed up, relay and mailbox run on minas-tirith. Every Bramble file in the
repo is `cells/common/profiles/*bramble*.nix`; packages and ports sit in
`__bramble.nix`.

![Bramble hosts and traffic](bramble.svg)

Render after editing `bramble.d2`:
`nix run nixpkgs#d2 -- --layout elk --pad 20 docs/bramble.d2 docs/bramble.svg`.

| profile | hosts | runs |
| --- | --- | --- |
| `bramble-client` | elster, penrose | desktop app, yggdrasil at boot |
| `bramble-relay` | minas-tirith | relay, port 7400 |
| `bramble-mailbox` | minas-tirith | mailbox, port 7401 |
| `bramble-sleepwalker` | imladris | headless member, the vault's backup |

The package is built from our fork
[0x0lor1n/bramble](https://github.com/0x0lor1n/bramble), branch `hive`,
pinned by commit in `cells/common/flake.nix`. Over upstream it adds: a CSP
that lets the desktop app reach a relay over `ws://` and `http://`, an ICE
URL that follows the relay field, Nix packages for relay and mailbox.

## Network

Relay and mailbox listen on the LAN (trusted `br-lan`) and on `ygg0`; the
WAN reaches neither. Laptops and the phone use the router's ygg address
everywhere, at home too, so one set of URLs works on any network. Cleartext
`ws://` and `http://` are fine on that path: yggdrasil encrypts it end to
end.

| | LAN | yggdrasil |
| --- | --- | --- |
| relay | `ws://192.168.10.1:7400` | `ws://[<ygg addr>]:7400` |
| mailbox | `http://192.168.10.1:7401` | `http://[<ygg addr>]:7401` |

Both take a token: agenix generators `bramble-relay-token` and
`bramble-mailbox-token`, in `secrets/generated/minas-tirith/`. The relay URL
carries its token as `?token=`. The relay runs without STUN/TURN, so its
`/ice-servers` answers an empty list and peers connect directly, UDP between
their ygg addresses; the laptops' firewall needs no inbound port for it.

## First device

On elster, once:

1. Create a vault, then Import → KeePass (.kdbx) from
   `~/.local/share/keepassxc/`. Import only reads the file.
2. Settings → Sync → Devices → Advanced:
   - Nostr relay URL: `ws://[<ygg addr>]:7400/?token=<relay token>`
   - TURN / ICE servers URL: the same with `http://` and `/ice-servers`
     before `?token=`; the app fills it from the relay field unless it was
     edited by hand

The two values, as the local account in the devshell (TPM PIN):

```sh
ssh -G minas-tirith-ygg | awk '/^hostname /{print $2}'
rage -d -i "secrets/$(uname -n)-nix-rage.pub" \
  secrets/generated/minas-tirith/bramble-relay-token.age
```

Every device paired later gets relay, ICE URL and token from the pairing
code.

## imladris joins

`bramble-sleepwalker.service` runs the desktop app hidden under Xvfb inside a
D-Bus session with gnome-keyring. In the kernel keyring the device's sync
key does not survive a reboot, and sync stops with `this device's sync key
is missing`. HOME is `/var/lib/bramble-sleepwalker` on
`fast/services/bramble-sleepwalker`: vault, keyring and config, snapshotted
hourly by sanoid and copied to warm1.

The repo holds no master password. After every start of the unit (reboot,
deploy, crash) the vault waits at the lock screen and imladris does not
sync until it is unlocked by hand in the viewer below; nothing announces
the restart, and the unit is `active` locked or not. Settings → General →
Auto-lock timeout stays at `Until Bramble quits`.

The keyring has no password, so it opens at start without one. It holds
the device's sync keys, not the vault key: a copy of the dataset (disk or
snapshot) can join the sync group as imladris and revoke the other devices,
but opens no entry. After such a loss, revoke imladris from another device.

The window, for pairing and for the unlock. From elster or penrose:

```sh
bramble-sleepwalker-view
```

One ssh to imladris carries the tunnel to port 5901 and runs
`sudo bramble-sleepwalker-screen` there (the app window plus x11vnc on
imladris's loopback); the viewer opens once x11vnc answers. Closing the
viewer ends the session and x11vnc with it.

In the viewer: type the master password, or for pairing Settings → Sync →
Join a device. Paste crashes the app
(WebKitGTK under Xvfb), and x11vnc runs with `-nosel` so the viewer's
clipboard never reaches it. Type the code instead: put it in
`/dev/shm/bramble-code` on imladris, click the code field in the viewer,
then on imladris:

```sh
sudo bramble-sleepwalker-type < /dev/shm/bramble-code
rm /dev/shm/bramble-code
```

sudo asks for a password, so stdin cannot come straight through ssh.

## Mailbox

The mailbox keeps changes for a device that is offline and deletes each one
once every device has it, so its data is not a backup. While imladris runs,
most changes reach the others through it anyway; the mailbox covers the
time imladris is down.

Set it once, after the first pairing (the fields stay disabled until the
vault has a sync group): Settings → Sync → Mailbox → Self-hosted, server
`http://[<ygg addr>]:7401`, token from
`secrets/generated/minas-tirith/bramble-mailbox-token.age`. The setting
syncs to every paired device.

## Check

```sh
ssh minas-tirith systemctl is-active bramble-relay bramble-mailbox
ssh imladris systemctl is-active bramble-sleepwalker
ssh imladris "journalctl -b -u bramble-sleepwalker -o cat -g 'ICE.*: connected'"
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.10.1:7400/
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.10.1:7401/health
```

Expected: `active` three times, `ICE connection state changed: connected`
after the manual unlock, `200` twice.
Prometheus probes both as `bramble-relay` and `bramble-mailbox`
(`probe_success`, `docs/monitoring.md`).
