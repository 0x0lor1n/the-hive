# Bramble

Password manager. It replaced KeePassXC and a `.kdbx` that Syncthing
carried between the devices.

Every device holds a full copy of the vault and syncs changes with the
others. Two services on the router help with that: the relay is where
devices meet to pair and to start a sync, and the mailbox holds changes for
a device that is offline. imladris is one more device, always on, and its
copy is the backup.

![Bramble hosts and traffic](bramble.svg)

| profile | hosts | runs |
| --- | --- | --- |
| `bramble-client` | elster, penrose | desktop app, yggdrasil at boot |
| `bramble-relay` | minas-tirith | relay, port 7400 |
| `bramble-mailbox` | minas-tirith | mailbox, port 7401 |
| `bramble-sleepwalker` | imladris | headless member, the vault's backup |

## Network

Every device reaches the relay and the mailbox at one address, the router's
yggdrasil address. Laptops and the phone use it at home as well, so the
same URLs work on any network. Since yggdrasil encrypts end to end, plain
`ws://` and `http://` are enough on that path. The exception is imladris:
it uses the same address but runs no yggdrasil node, so its requests cross
the LAN to the router unencrypted, tokens included. Neither service is
reachable from the internet.

Inside the LAN the same ports also answer on the router's LAN address. No
device is configured with it, but the commands in [Check](#check) use it.

| | LAN | yggdrasil |
| --- | --- | --- |
| relay | `ws://192.168.10.1:7400` | `ws://[<ygg addr>]:7400` |
| mailbox | `http://192.168.10.1:7401` | `http://[<ygg addr>]:7401` |

Both services ask for a token. The tokens come from the agenix generators
`bramble-relay-token` and `bramble-mailbox-token` and are kept in
`secrets/generated/minas-tirith/`. The relay takes its token in the URL, as
`?token=`.

Devices sync over a connection to each other, not through the relay. The
relay runs without STUN/TURN, so its `/ice-servers` answers an empty list
and devices connect to each other directly. Two laptops on different
networks do that over UDP between their ygg addresses, and their firewall
needs no inbound port for it. The phone is the exception: it syncs through
the relay only.

## First device

The first device is set up by hand, because there is no other device yet
to pair with. On elster, once:

1. Create a vault, then Import → KeePass (.kdbx) from
   `~/.local/share/keepassxc/`. Import only reads the file.
2. Settings → Sync → Devices → Advanced:
   - Nostr relay URL: `ws://[<ygg addr>]:7400/?token=<relay token>`
   - TURN / ICE servers URL: the same with `http://` and `/ice-servers`
     before `?token=`; the app fills it from the relay field unless it was
     edited by hand

Step 2 needs two values, the router's ygg address and the relay token. The
local account prints them in the devshell, and `rage` asks for the TPM PIN:

```sh
ssh -G minas-tirith-ygg | awk '/^hostname /{print $2}'
rage -d -i "secrets/$(uname -n)-nix-rage.pub" \
  secrets/generated/minas-tirith/bramble-relay-token.age
```

These values are typed only this once, because every device paired later
gets relay, ICE URL and token from the pairing code.

## imladris joins

imladris runs the same desktop app as the laptops, but it has no screen, so
`bramble-sleepwalker.service` starts the app hidden under Xvfb. The app
runs inside a D-Bus session with gnome-keyring, because in the kernel
keyring the device's sync key does not survive a reboot, and sync then
stops with `this device's sync key is missing`. HOME is
`/var/lib/bramble-sleepwalker` on the dataset
`fast/services/bramble-sleepwalker`, so vault, keyring and config are
snapshotted hourly by sanoid and copied to warm1.

The repo holds no master password, so imladris cannot unlock the vault by
itself. After every start of the unit (reboot, deploy, crash) the vault
waits at the lock screen, and imladris does not sync until someone unlocks
it by hand in the viewer below. Nothing announces the restart, and the
unit is `active` whether the vault is locked or not, so use the journal
line in [Check](#check) to tell. For the vault to stay open until the next
restart, Settings → General → Auto-lock timeout stays at
`Until Bramble quits`.

The keyring, unlike the vault, has no password, so it opens at start
without one. What that exposes is limited by what the keyring holds: the
device's sync keys, not the vault key. A copy of the dataset (disk or
snapshot) can therefore join the sync group as imladris and remove the
other devices from it, but it opens no entry. After such a loss, see
[A lost device](#a-lost-device).

Both the unlock and a pairing need the app's window. To open it, from
elster or penrose:

```sh
bramble-sleepwalker-view
```

The command opens one ssh connection to imladris. That connection carries
the tunnel to port 5901 and runs `sudo bramble-sleepwalker-screen` there,
which gives the app window plus x11vnc on imladris's loopback. The viewer
opens once x11vnc answers. Closing the viewer ends the session, and x11vnc
with it.

To unlock, type the master password in the viewer. To pair, open
Settings → Sync → Join a device there. The pairing code cannot be pasted:
a clipboard pushed by the viewer crashes the app (WebKitGTK under Xvfb),
so x11vnc runs with `-nosel` and the viewer's clipboard never reaches it.
A helper types the code as keystrokes instead. Put the code in
`/dev/shm/bramble-code` on imladris, click the code field in the viewer,
then on imladris:

```sh
sudo bramble-sleepwalker-type < /dev/shm/bramble-code
rm /dev/shm/bramble-code
```

The code goes through a file because sudo asks for a password, so stdin
cannot come straight through ssh.

## Mailbox

The mailbox keeps changes for a device that is offline and deletes each one
once every device has it, so its data is not a backup. While imladris runs,
most changes reach the others through it anyway, so the mailbox matters
for the time imladris is down.

The mailbox is set on one device only, because the setting syncs to every
paired device. Do it after the first pairing: the fields stay disabled
until the vault has a sync group. Settings → Sync → Mailbox → Self-hosted,
server `http://[<ygg addr>]:7401`, token from
`secrets/generated/minas-tirith/bramble-mailbox-token.age`.

## Who can do what

Entries are encrypted on the devices under the vault key, which the master
password opens, so relay and mailbox carry ciphertext only. The table
lists who gets what, from the outside in.

| who | gets | does not get |
| --- | --- | --- |
| the WAN | nothing: no port is open | |
| any yggdrasil node | `/` and `/health` | the rest, without a token |
| a token holder | a connection to relay and mailbox | a sync session, data |
| root on minas-tirith | both tokens, who syncs when | entries |
| root on imladris | every entry while the vault is open | |
| a copy of a disk or dataset | that device's sync keys | entries |

On `ygg0` both ports are open to the whole mesh, so there the token is the
only gate. Every device that was ever paired holds both tokens, so a
device removed from the sync group still passes that gate
([A lost device](#a-lost-device)).

The last row has one more consequence. A copy of a disk or dataset also
holds the sealed vault, so the master password can be guessed against it
offline.

## A lost device

There are three steps, and each next one is for a worse case.

The first step is always done. On another device: Settings → Sync, the
lost device's menu → Remove. The lost device then stops syncing with the
rest. It still keeps its copy of the vault and both tokens, and the tokens
let it connect to relay and mailbox, though not sync.

To shut it out of relay and mailbox too, replace both tokens. For the
mailbox, upstream's order is the app first, the server second
(`services/mailbox/README.md` there).

Neither step changes the copy of the vault that the lost device already
holds. So if the master password may be known, Settings → Security →
Rotate secret gives the vault a new key for what is saved from then on.
After that every other device has to pair again: Settings → Sync → Pair
again.

## When something is down

Each device works from its own copy, so no outage below takes the
passwords away. What stops is sync or the backup.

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

Expected: `active` three times, then the line `ICE connection state
changed: connected`, then `200` twice. The journal query reads only the
unit's current run, and the line appears only after the manual unlock, so
no line means the vault is still locked.

Prometheus probes relay and mailbox as `bramble-relay` and
`bramble-mailbox` (`probe_success`, `docs/monitoring.md`).
