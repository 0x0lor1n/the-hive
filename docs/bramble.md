# Bramble

Password manager. It replaced KeePassXC and a `.kdbx` that Syncthing
carried between the devices.

![Bramble hosts and traffic](bramble.svg)

| profile | hosts | runs |
| --- | --- | --- |
| `bramble-client` | elster, penrose | desktop app |
| `bramble-relay` | minas-tirith | relay, port 7400 |
| `bramble-mailbox` | minas-tirith | mailbox, port 7401 |
| `bramble-sleepwalker` | imladris | headless member, the vault's backup |

## Network

Every device reaches the relay and the mailbox at one address, the router's
yggdrasil address. Laptops and the phone use it at home as well, so the
same URLs work on any network. Since yggdrasil encrypts end to end, plain
`ws://` and `http://` are enough on that path. The exception is imladris:
it uses the same address but runs no yggdrasil node, so its requests cross
the LAN unencrypted, tokens included.

Both services ask for a token, kept in `secrets/generated/minas-tirith/`.

Devices sync over a connection to each other, not through the relay. Two
laptops on different networks do that over UDP between their ygg
addresses. The phone is the exception: it syncs through the relay only.

## First device

*Initialized from the KeePassXC database (.kdbx).*

On elster, once:

1. Create a vault, then Import → KeePass (.kdbx).
2. Settings → Sync → Devices → Advanced:
   - Nostr relay URL: `ws://[<ygg addr>]:7400/?token=<relay token>`
   - TURN / ICE servers URL: the same with `http://` and `/ice-servers`
     before `?token=`

## imladris joins

imladris runs the same desktop app as the laptops, hidden, as
`bramble-sleepwalker.service`. Its vault, keyring and config live on
`fast/services/bramble-sleepwalker`, so they are snapshotted hourly by
sanoid and copied to warm1.

The repo holds no master password, so imladris cannot unlock the vault by
itself. After every start of the unit (reboot, deploy, crash) the vault
waits at the lock screen, and imladris does not sync until someone unlocks
it by hand in the viewer below. Nothing announces the restart, and the
unit is `active` whether the vault is locked or not. For the vault to
stay open until the next restart, Settings → General → Auto-lock timeout
stays at `Until Bramble quits`.

The keyring, unlike the vault, has no password, so it opens at start
without one. What a copy of it gives away is in
[Who can do what](#who-can-do-what).

Both the unlock and a pairing need the app's window. To open it, from
elster or penrose:

```sh
bramble-sleepwalker-view
```

To unlock, type the master password in the viewer. To pair, open
Settings → Sync → Join a device there. The pairing code cannot be pasted,
because a paste crashes the app, so a helper types it instead. Put the code in
`/dev/shm/bramble-code` on imladris, click the code field in the viewer,
then on imladris:

```sh
sudo bramble-sleepwalker-type < /dev/shm/bramble-code
rm /dev/shm/bramble-code
```

## Mailbox

The mailbox keeps changes for a device that is offline and deletes each one
once every device has it, so its data is not a backup.

The mailbox is set on one device only, because the setting syncs to every
paired device. Do it after the first pairing: the fields stay disabled
until the vault has a sync group. Settings → Sync → Mailbox → Self-hosted,
server `http://[<ygg addr>]:7401` and the mailbox token.

## Who can do what

Entries are encrypted on the devices under the vault key, which the master
password opens, so relay and mailbox carry ciphertext only.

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

With the sync keys from the last row, a copy can join the sync group as
that device and remove the others from it. It also holds the sealed vault,
so the master password can be guessed against it offline.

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

## Restore from a snapshot

A deleted entry is deleted on every device, and the app has no undo for
it. It comes back from a snapshot of imladris's vault, opened as a second
vault next to the current one. A snapshot taken while imladris was locked
holds the vault as of its last sync, which may be older than the
snapshot's date.

As root on imladris, pack the snapshot into the app's backup format:

```sh
snap=autosnap_2026-12-20_00:00:08_daily
cd "/var/lib/bramble-sleepwalker/.zfs/snapshot/$snap"
cd .local/share/app.bramble.desktop
d=$(mktemp -d)
cp vaults/*.vlt "$d/vault.bramble"
cp -r blobs/* "$d/blobs"
cd "$d"
nix shell nixpkgs#zip -c zip -0 -X -D -r restored.bramble vault.bramble blobs
```

Copy `restored.bramble` to a laptop. In the app there: vault switcher →
Add a vault → Restore from backup, with the master password from the
snapshot's date. The restored vault does not sync, so an entry reaches
the other devices only after Move to another vault, on the entry itself,
puts it into the current vault. Then delete the restored vault and the
files.
