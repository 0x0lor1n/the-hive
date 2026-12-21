# Bramble

Password manager. It replaced KeePassXC and a `.kdbx` that Syncthing
carried between the devices. The desktop app runs on elster and penrose, a
headless copy on imladris keeps the vault always online and backed up,
relay and mailbox run on minas-tirith. Every Bramble file in the repo is
`cells/common/profiles/*bramble*.nix`; packages and ports sit in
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

The packages come from upstream
[bramble-sh/bramble](https://github.com/bramble-sh/bramble), pinned to a
desktop release commit in `cells/common/flake.nix`.

## Network

Relay and mailbox listen on the LAN (trusted `br-lan`) and on `ygg0`; the
WAN reaches neither. Laptops and the phone use the router's ygg address
everywhere, at home too, so one set of URLs works on any network. Cleartext
`ws://` and `http://` are fine on that path: yggdrasil encrypts it end to
end. imladris uses the same address but runs no yggdrasil node: its
requests cross the LAN to the router unencrypted, tokens included.

| | LAN | yggdrasil |
| --- | --- | --- |
| relay | `ws://192.168.10.1:7400` | `ws://[<ygg addr>]:7400` |
| mailbox | `http://192.168.10.1:7401` | `http://[<ygg addr>]:7401` |

Both take a token: agenix generators `bramble-relay-token` and
`bramble-mailbox-token`, in `secrets/generated/minas-tirith/`. The relay URL
carries its token as `?token=`. The relay runs without STUN/TURN, so its
`/ice-servers` answers an empty list and devices connect to each other
directly. Two laptops on different networks do that over UDP between their
ygg addresses; their firewall needs no inbound port for it. The phone syncs
through the relay only.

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
snapshot) can join the sync group as imladris and remove the other devices
from it, but opens no entry. After such a loss, see
[A lost device](#a-lost-device).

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

## Who can do what

Entries are encrypted on the devices under the vault key, which the master
password opens. Relay and mailbox carry ciphertext only.

| who | gets | does not get |
| --- | --- | --- |
| the WAN | nothing: no port is open | |
| any yggdrasil node | `/` and `/health` | the rest, without a token |
| a token holder | a connection to relay and mailbox | a sync session, data |
| root on minas-tirith | both tokens, who syncs when | entries |
| root on imladris | every entry while the vault is open | |
| a copy of a disk or dataset | that device's sync keys | entries |

On `ygg0` both ports are open to the whole mesh, so there the token is the
only gate. Every device that was ever paired holds both tokens.

A copy of a disk or dataset also holds the sealed vault, so the master
password can be guessed against it offline.

## A lost device

On another device: Settings → Sync, the lost device's menu → Remove. It
stops syncing with the rest. It keeps its copy of the vault and both
tokens, which let it connect to relay and mailbox but not sync.

To shut it out of those too, replace both tokens. For the mailbox,
upstream's order is the app first, the server second
(`services/mailbox/README.md` there).

If the master password may be known, Settings → Security → Rotate secret
gives the vault a new key for what is saved from then on. Every other
device then pairs again: Settings → Sync → Pair again.

## When something is down

| down | still works | stops |
| --- | --- | --- |
| minas-tirith | every device on its own copy | all sync |
| imladris, or its vault locked | sync between the others | the backup |
| mailbox | sync between devices online together | changes for one offline |
| yggdrasil on a laptop | its own copy | its sync |

Changes made meanwhile go out when the devices meet again.

## Check

```sh
ssh minas-tirith systemctl is-active bramble-relay bramble-mailbox
ssh imladris systemctl is-active bramble-sleepwalker
ssh imladris 'journalctl -o cat -g "ICE.*: connected" \
  _SYSTEMD_INVOCATION_ID=$(systemctl show -P InvocationID bramble-sleepwalker)'
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.10.1:7400/
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.10.1:7401/health
```

Expected: `active` three times, `ICE connection state changed: connected`
after the manual unlock, `200` twice. The journal line comes from the
unit's current run; none means the vault is still locked.
Prometheus probes both as `bramble-relay` and `bramble-mailbox`
(`probe_success`, `docs/monitoring.md`).
