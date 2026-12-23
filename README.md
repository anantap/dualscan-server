# Dual Scan server

Control a Konica Minolta Dimage Scan Dual IV from an iPad. A small computer next to
the scanner (an Intel Compute Stick works) runs the scanner; the iPad shows the page,
over Wi-Fi.

It works like Dual Scan for the Mac: the strip is previewed as soon as the holder is in,
you pick frames for the scan queue, the raw 16-bit scans wait on the stick while you work on the roll, and you make
a base edit (negative to positive, exposure, contrast, colour) live on the iPad.
You see the strip that's in the scanner; earlier ones stay in the roll, and Whole roll on the Export tab exports
them with the corrections they had. A strip ejects by itself once it's scanned, so correct it before its last scan.
Exports (JPEG, 16-bit TIFF or the raw scan) are rendered at full size on the stick and
download to the Files app: one file as it is, several as one zip. To put a single photo in
Photos, tap "Save to Photos instead" on the Export tab and touch and hold it.

## Setting up the stick

The whole way, from Windows on the stick to scanning to the NAS, step by step: [docs/INSTALL.md](docs/INSTALL.md). In short:

1. Install Debian 13 on it (the netinst image, no desktop; tick "SSH server" if you like),
   with Wi-Fi on your home network.
2. Log in and run:

   ```
   wget -qO- https://raw.githubusercontent.com/anantap/dualscan-server/main/install.sh | sudo bash
   ```

   The first time builds the scanner driver, which takes 10 to 20 minutes on a Compute Stick.
   Running it again later updates everything.
3. Plug in the scanner, turn it on, and open **http://dualscan.local** on the iPad.
   In Safari: Share › Add to Home Screen, and it opens like an app.

### Keyboard

With a keyboard on the iPad it works like a Noritsu: correct a frame in fixed steps, then on to
the next. `?` shows the keys.

| Keys | |
|---|---|
| `Q` / `A` | cyan + / − (less / more red) |
| `W` / `S` | magenta + / − (less / more green) |
| `E` / `D` | yellow + / − (less / more blue) |
| `R` / `F` | density + / − (darker / lighter) |
| `T` / `G` | contrast + / − |
| `Y` / `H` | blacks + / − |
| `U` / `J` | whites + / − |
| `I` / `K` | saturation + / − |
| `Shift` with those | five steps at once |
| `←` `→` | previous, next frame |
| `1` to `6` | a frame of the strip in the scanner |
| `Return` | accept: next frame |
| `Space` | in or out of the scan queue |
| `X` | skip, unskip |
| `⌘Return` | scan the queue, or pause it |
| `[` `]` | rotate left, right |
| `⌫` | reset the correction |
| `V` | same correction as the previous frame |
| `⌘C` `⌘V` | copy, paste the correction (to all selected frames) |
| `⌘Z` `⇧⌘Z` | undo, redo, per frame |
| `⌘E` | the Export tab, and once there: export |
| `↑` `↓` | pick a setting |
| `+` `−` | change that setting; `0` puts it back to 0 |
| `Z` `⇧Z` | zoom in, out (or pinch the photo, and drag it) |
| `L` | Dial view: the settings without sliders |
| `⇧⌘E` | eject |
| `Esc` | close a window |

The keys go by their place on a US keyboard. A C/M/Y/D step is about 1/10 stop (`CMY_STEP`, in both
`converter.js` and `imaging.py`); one of contrast, blacks, whites or saturation is 2, and one of
temperature, tint or exposure is 5 (`SETTINGS` in `app.js`). What each
key does is the `ACTIONS` table in `app.js`, so another input can call the same.

### Ulanzi Dial

A Ulanzi Dial D100H (over Bluetooth, to the stick) corrects without looking down. Slide the switch
under it to a free channel and press Pair under `?` › Dial. Dial view then comes and goes with it.

| Dial | |
|---|---|
| turn, press the knob | change the setting, put it back to 0 |
| left side | previous, next setting; hold one and turn the knob to zoom |
| right side | undo, redo; hold them to reset the frame, or take the previous frame's correction |
| top left, top right | previous, next frame; hold top right to eject |
| top middle | the big button under the photo (Add to queue, Scan, Pause); held: the small one beside it |

With two pages open it works on the one you touched last. The iPad doesn't count it as use, so set
Auto-Lock to Never while you scan.

### Wi-Fi or Direct

The Connection button switches between the two:

- **Wi-Fi**: the stick and the iPad are on the same network, such as your home's.
- **Direct**: the stick makes its own network, "Dual Scan", and the iPad joins that. It works
  anywhere, without internet. `install.sh` asks for its password, and the page shows it.

The page is at http://dualscan.local either way (or http://10.42.0.1 on Direct). When the stick
finds no Wi-Fi it knows for a minute, it goes to Direct by itself, and looks for Wi-Fi again every
five minutes while nobody uses the page. Under Connection you can also save a Wi-Fi for later.

Turn the stick off with the power button in the page's top bar, not by pulling the plug.

Updates come over the air: the stick looks on GitHub for a newer version at start-up and
every six hours, and the page then shows an Update button (not while it scans). The stick
fetches the new version, runs `install.sh` again and restarts; the page reloads by itself.
A stick installed before this feature needs `install.sh` run by hand once.

## Scanning to a NAS

With a NAS share mounted at `/mnt/nas`, every roll gets its own folder on the NAS when it
starts, `YYYY-MM-DD_<roll name>` (`_2`, `_3`, … if you start two rolls with the same name on
one day), and each frame is saved there as it's scanned, never on the stick. If the NAS can't
be reached when a roll starts, or goes away mid-roll, the page says so in a red bar and
nothing is scanned until it's back (**Try again**). The frame that couldn't be saved goes back
in the queue. Nothing falls back to the stick's own disk. **⋯ › Library** browses the folders
on the share.

On the Synology (DSM 6.2, Control Panel):
1. **File Services › SMB:** turn SMB on. Under **Advanced Settings**, set the maximum SMB
   protocol to **SMB3**.
2. **User:** make a user for the stick, for example `dualscan`, with **read/write** access to
   the shared folder the scans go to, for example `photo`.
3. Give the NAS a fixed address: a DHCP reservation in your router, for example `192.168.1.20`.

On the stick, after `install.sh` (it installs `cifs-utils` and makes the `dualscan` user):

```sh
# The NAS login, readable by root only
sudo install -m 600 -o root -g root /dev/null /etc/dualscan-nas.cred
sudo nano /etc/dualscan-nas.cred
```

with two lines in it:

```
username=dualscan
password=the-password
```

Then the mount point. `chattr +i` makes the empty folder read-only, even for root, so with the
share not mounted nothing can be written to `/mnt/nas` on the stick by mistake. Mounting the
share over it still works.

```sh
sudo mkdir -p /mnt/nas
sudo chattr +i /mnt/nas
```

Add this as one line to `/etc/fstab` (`sudo nano /etc/fstab`), with your NAS's address and
shared folder:

```
//192.168.1.20/photo  /mnt/nas  cifs  credentials=/etc/dualscan-nas.cred,vers=3.0,uid=dualscan,gid=dualscan,file_mode=0640,dir_mode=0750,iocharset=utf8,_netdev,nofail,x-systemd.automount,x-systemd.mount-timeout=20  0  0
```

- `x-systemd.automount` mounts the share the first time it's used and again after the NAS
  was off, so the stick starts quickly even when the NAS is asleep.
- `nofail` lets the stick start without the NAS.
- `uid`/`gid` make the files the `dualscan` user's.

Mount it and check:

```sh
sudo systemctl daemon-reload
sudo systemctl restart remote-fs.target
ls /mnt/nas                  # mounts it; shows the shared folder
findmnt /mnt/nas             # should say cifs
```

Then run the installer once more, or press Update on the iPad. It sees the `/mnt/nas` line in
`/etc/fstab` and starts Dual Scan with `--nas /mnt/nas`:

```sh
sudo /opt/dualscan/src/install.sh
```

If `mount` says `error(95)` or `Operation not supported`, the NAS doesn't offer SMB3: set it in
DSM as above, or change `vers=3.0` to `vers=2.1`. `error(13)` / `Permission denied` is the
user name or password, or the user has no write access to the shared folder.

What's on the NAS for each roll:
- `Roll01_01_raw.tif`, … the raw scans (linear 16-bit TIFF, as the Mac app makes them);
- `.dualscan/`: the copies the iPad edits on, and the edits (`roll.json`), so the library
  shows the roll the way you left it.

The library's pictures are made on the stick and kept in `/var/lib/dualscan/cache/library`
(2 GB at most; `--cache-size` changes it), so opening the library again reads only the list of
folders from the NAS. Folders Dual Scan didn't make are shown too, with their JPEG, PNG and
8-bit TIFF files.

## How it works

- `scripts/build-sane.sh` builds SANE's `avision` driver from a pinned master commit
  (the Dual IV is not in a SANE release yet) with our patch, into `/opt/dualscan/sane`.
- `server/dualscan/` is the server, in Python with NumPy and Pillow (Debian packages):
  - `sane.py` talks to the driver through ctypes,
  - `controller.py` owns the scanner (one thread) and the roll,
  - `imaging.py` writes TIFFs and renders exports,
  - `exports.py` names the downloads and zips them while they download,
  - `network.py` switches between Wi-Fi and Direct, through NetworkManager,
  - `dial.py` pairs the Ulanzi Dial through BlueZ and turns its keys into the page's actions,
  - `web.py` serves the page, the API and a stream of state changes.
- `web/` is the page. `converter.js` is the same negative conversion as the Mac app
  (and `imaging.py`); the iPad edits on a copy of about 2000 pixels and the stick renders
  the full-size export with the same numbers.
- The stick only holds the roll you are working on, in `/var/lib/dualscan/<date> <roll>/`.
  Tapping New roll deletes the previous roll's files, so export what you want to keep first
  (until then you can export again). A roll left behind by a crash is cleared at start-up.
- The stick's 2 GB of memory is soldered on. `install.sh` turns on zram, compressed memory that
  stretches it to about 3 GB when an export needs more, instead of swapping to the eMMC.

## Trying it without the scanner

```
cd server
python3 -m dualscan --simulate --data /tmp/rolls
```

and open http://localhost:8080. `--speed 0.2` makes the simulated scanner five times faster.
Add `--nas /tmp/nas --nas-unchecked` to try scanning to a NAS with a plain folder (`/tmp/nas` has to exist).

The tests run the same way, without the scanner: `python3 -m unittest discover tests`.

## The online demo

`demo/build.sh OUT` builds the page as static files that run without the stick, at
https://ananta.work/dualscan. `demo/fake-stick.js` stands in for the stick in the browser: it
answers the page's requests like `web.py` and `controller.py`, with the simulated Dual IV of
`scanner.py`, so `web/` goes in unchanged. Exports are made in the browser from the 2000-pixel
copy, and the network, the Dial, updates and turning off are left out. To refresh the demo,
build it into the `dualscan` folder of the ananta-work repository and push that.
