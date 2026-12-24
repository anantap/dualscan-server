# Dual Scan server

Control a Konica Minolta Dimage Scan Dual IV from an iPad. A small computer next to
the scanner (an Intel Compute Stick works) runs the scanner; the iPad shows the page,
over Wi-Fi.

It works like Dual Scan for the Mac: the strip is previewed as soon as the holder is in,
you pick frames for the scan queue, the raw 16-bit scans wait on the stick while you work on the roll, and you make
a base edit (negative to positive, exposure, contrast, colour) live on the iPad.
Exports (JPEG, 16-bit TIFF or the raw scan) are rendered at full size on the stick and
download to the Files app: one file as it is, several as one zip. To put a single photo in
Photos, tap "Save to Photos instead" on the Export tab and touch and hold it.

## Setting up the stick

The whole way, from Windows on the stick to the first scan, step by step: [docs/INSTALL.md](docs/INSTALL.md). In short:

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

### Backup stick

Plug a USB stick named **Backup** (ExFAT or FAT) into the Compute Stick, and every frame is
copied to it as it's scanned: the raw scan (16-bit TIFF) in a folder per roll,
`<date>_<roll>`, with `roll.json` holding the film and your corrections. Exports (to Files
or Photos) leave a copy in the roll's `Export` folder. Without the stick Dual Scan scans as
usual and says "No backup"; plug it in later and it catches up. Eject it from ⋯ › **Eject the
backup stick**. New roll only deletes scans from the Compute Stick without asking once
they're on the backup stick.

To make a stick ready, erase it on a Mac (Disk Utility: ExFAT, GUID Partition Map, name
`Backup`), or on the Compute Stick, with the USB stick as `sda` in `lsblk`:

```sh
sudo apt install -y exfatprogs
printf 'label: gpt\ntype=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7\n' | sudo /usr/sbin/sfdisk /dev/sda
sudo /usr/sbin/mkfs.exfat -L Backup /dev/sda1
```

`install.sh` mounts a stick with that name at `/media/backup` whenever it's plugged in (a
udev rule and a systemd mount unit). Dual Scan only writes there while a stick is really
mounted; unmounted, the folder belongs to root.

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
  - `backup.py` copies scans and exports to the backup stick in the background,
  - `web.py` serves the page, the API and a stream of state changes.
- `web/` is the page. `converter.js` is the same negative conversion as the Mac app
  (and `imaging.py`); the iPad edits on a copy of about 2000 pixels and the stick renders
  the full-size export with the same numbers.
- The stick only holds the roll you are working on, in `/var/lib/dualscan/<date> <roll>/`.
  Tapping New roll deletes the previous roll's files, so export what you want to keep first,
  or let the backup stick keep them. A roll left behind by a crash is cleared at start-up.
- The stick's 2 GB of memory is soldered on. `install.sh` turns on zram, compressed memory that
  stretches it to about 3 GB when an export needs more, instead of swapping to the eMMC.

## Trying it without the scanner

```
cd server
python3 -m dualscan --simulate --data /tmp/rolls
```

and open http://localhost:8080. `--speed 0.2` makes the simulated scanner five times faster.
`--backup /tmp/usb --backup-unchecked` takes a plain folder for the backup stick.

The tests run the same way, without the scanner: `python3 -m unittest discover tests`.

## The online demo

`demo/build.sh OUT` builds the page as static files that run without the stick, at
https://ananta.work/dualscan. `demo/fake-stick.js` stands in for the stick in the browser: it
answers the page's requests like `web.py` and `controller.py`, with the simulated Dual IV of
`scanner.py`, so `web/` goes in unchanged. Exports are made in the browser from the 2000-pixel
copy, and the network, the Dial, updates and turning off are left out. To refresh the demo,
build it into the `dualscan` folder of the ananta-work repository and push that.
