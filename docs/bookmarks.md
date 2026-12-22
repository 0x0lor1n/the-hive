# Bookmarks

One set of bookmarks on the laptops and the phone, synced by floccus
through a file on imladris.

![Bookmark hosts and traffic](bookmarks.svg)

| client | host | what floccus syncs |
| --- | --- | --- |
| Firefox | elster, penrose | all bookmarks |
| Edge | elster | the folder `floccus` on the Favorites bar |
| floccus app | pip-boy | the whole set, shown in the app itself |

In Edge, a favorite outside that folder stays in that one browser and has
no backup, because Edge's own favorites sync is switched off by policy.
Otherwise the shared set would also go to the work Microsoft account.

The phone has a separate app because Firefox for Android, and so IronFox,
gives extensions no access to bookmarks. IronFox's own bookmarks are
therefore not part of the set.

## Network

Every client uses one address, the router's yggdrasil address, at home as
well, so the same URL works on any network. Yggdrasil encrypts the way to
the router, so plain `http://` is enough there. From the router to imladris
the requests cross the LAN unencrypted, password included.

The port is open to the whole yggdrasil mesh, so the password is the only
gate. Whoever has it can read, change and delete the shared file, so after
a lost device the password has to change on imladris and in every client.
The file itself is not encrypted on imladris.

## Add a browser

Firefox and Edge on the workstations get the extension by policy. The
profile inside floccus cannot be set from nix, so it is entered once per
browser:

1. In Edge, create an empty folder for the shared set. Whatever is in the
   synced folder joins the set.
2. In floccus: Add Profile → WebDAV share.
   - WebDAV URL: `http://[<ygg addr>]:5000/`
   - user `floccus`, the password from Bramble
   - bookmarks file `bookmarks.xbel`, format XBEL, no passphrase
3. Choose what to sync: all bookmarks in Firefox, the new folder in Edge.

If floccus does not appear in a new Firefox profile, look at DNS over HTTPS
in the privacy settings first. Firefox downloads the extension itself, and
its default DoH server is Mullvad with no fallback, so while Mullvad is
down nothing installs.

## Add a phone

Install floccus from F-Droid and add the same profile as in step 2 above.
Links open in the phone's browser. To add a page to the set, share it from
the browser to floccus.

Error E017 means that the app did not reach the server. The first thing to
check is that the Yggdrasil app is connected. Android runs one VPN at a
time, so another VPN switches it off.

## Restore from a snapshot

A bookmark deleted in one browser disappears from all of them at the next
sync. It is still in the hourly snapshots of the file on imladris. To see
which addresses a snapshot has and the current file does not, as root on
imladris:

```sh
snap=autosnap_2026-12-22_01:00:06_daily
cd /var/lib/dufs
urls() { grep -o 'href="[^"]*"' "$1" | sort; }
comm -23 <(urls ".zfs/snapshot/$snap/bookmarks.xbel") <(urls bookmarks.xbel)
```

Add the ones you need in any browser, inside the synced folder, and floccus
carries them to the other clients. In the output `&amp;` stands for `&`.
