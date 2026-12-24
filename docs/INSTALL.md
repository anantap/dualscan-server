# Installing Dual Scan on the Compute Stick

From a stick with Windows on it to scanning from the iPad. This takes about an hour, most
of it waiting. You need a screen and a keyboard for the first part only. After that, the
stick sits next to the scanner without them.

## What you need

- The Intel Compute Stick (STK1AW32SC) and its own power adapter. A phone charger is too weak.
- A screen with HDMI, or a USB HDMI capture stick and a Mac (see below), and a USB keyboard.
- An empty USB stick of 1 GB or more, for the installer. It gets erased.
- A computer to put the installer on that stick (the Mac is fine).
- Your home Wi-Fi's name and password.
- A small USB hub, if the keyboard and the installer stick don't both fit in the stick's ports.
- For scanning to the NAS: an account on the Synology that can write to the shared folder.

Installing Debian erases Windows from the stick. Nothing on it is needed afterwards.

## 1. Make the installer

1. Download Debian's **netinst** image for **amd64** (`debian-13.x.x-amd64-netinst.iso`)
   from https://www.debian.org/distrib/netinst. It boots on the Compute Stick even though it
   came with 32-bit Windows.
2. Put it on the USB stick:
   - **On the Mac:** use [balenaEtcher](https://etcher.balena.io): choose the image, choose
     the USB stick, Flash. Or in Terminal, where `diskN` is the USB stick from
     `diskutil list` (check carefully, because this erases it):
     ```sh
     diskutil unmountDisk /dev/diskN
     sudo dd if=debian-13.x.x-amd64-netinst.iso of=/dev/rdiskN bs=4m
     ```
   - **On Windows:** use Rufus, in "DD image" mode.

## 2. Install Debian

### No screen? Use a capture stick and the Mac

A cheap USB HDMI capture stick shows the Compute Stick's screen in a window on the Mac. It
needs no driver, because the Mac sees it as a webcam.

1. Put the Compute Stick's HDMI plug straight into the capture stick's HDMI socket. If the
   two are too bulky side by side, use the short HDMI extension cable from the Compute Stick's box.
2. Plug the capture stick into the Mac, with a USB-C adapter if the Mac only has USB-C.
3. On the Mac, open **QuickTime Player › File › New Movie Recording**. Click the arrow next to
   the record button and choose the capture stick as the camera (often "USB Video"), and
   **Maximum** quality. The window shows the Compute Stick's screen: the BIOS, the F10 menu,
   the installer.
4. The keyboard goes into the **Compute Stick**, not the Mac: the capture stick only carries
   the picture. With the installer stick in too, you may need a small USB hub.
5. Turn the Compute Stick on with the capture stick already connected. If the window stays
   black, turn it off and on again.

A small delay in the picture is normal. Once Dual Scan is installed (section 3), log in from
the Mac's Terminal with `ssh` instead, and put the capture stick away.

### Installing

1. Connect the screen (or the capture stick) and the keyboard, put the installer stick in, and connect power.
2. Turn the stick on and press **F10** repeatedly until the boot menu appears. Choose the
   USB stick, the UEFI entry if there are two. **F2** opens the BIOS settings instead. If you
   want, set **Power › After Power Failure** to **Power On** there, so the stick starts by
   itself when the power comes back. That's handy without a screen.
3. Choose **Install**, not Graphical install, which is slow on the stick.
4. Answer the installer like this:

   | Question | Answer |
   |---|---|
   | Language, location, keyboard | as you like (English and your keyboard layout) |
   | Network | your **Wi-Fi**, with its password. The Wi-Fi firmware is on the image. |
   | Hostname | `dualscan` |
   | Domain name | leave empty |
   | Root password | **leave empty**. Your own user then gets `sudo`, which the rest uses. |
   | Your name, user name, password | your own; remember the password |
   | Partitioning | **Guided – use entire disk**, the internal one (`mmcblk…`, about 32 GB), **all files in one partition**, then **Finish** and **Yes** |
   | Package manager mirror | your country, `deb.debian.org` |
   | Popularity contest | No |
   | Software selection | **untick** "Debian desktop environment" and "GNOME"; **tick** "SSH server" and "standard system utilities" |

5. When it says the installation is complete, take out the USB stick and press Continue.
   The stick restarts into Debian and shows a text login prompt.

## 3. Install Dual Scan

1. Log in with your user name and password.
2. Run:
   ```sh
   wget -qO- https://raw.githubusercontent.com/anantap/dualscan-server/main/install.sh | sudo bash
   ```
3. It first asks for a password for the stick's own Wi-Fi, **"Dual Scan"**. With that
   network the iPad can connect without your home Wi-Fi. Type one of 8 characters or more,
   or press Enter to have one made up. The page shows it later under ⋯ › Connection.
4. Then it runs by itself. The first time it builds the scanner driver, which takes
   **10 to 20 minutes**. At the end it prints the address and restarts the Wi-Fi once. On the
   stick's own screen that does no harm. Over SSH, the connection may drop.

## 4. First scan

1. Connect the Dual IV with USB to the stick and turn the scanner on.
2. On the iPad, on the same Wi-Fi, open **http://dualscan.local** in Safari.
   Then **Share › Add to Home Screen**, and from then on it opens like an app.
3. Put a strip in the holder and slide it in. The page shows the previews.

If `dualscan.local` doesn't open, use the address the installer printed at the end, for
example `http://192.168.1.42`.

## 5. The Ulanzi Dial

1. Slide the switch under the Dial to a free channel.
2. On the iPad: **?** › **Dial** › **Pair**. The Dial is paired with the stick, not with the
   iPad, so it works from any page you have open.

On the iPad, set **Settings › Display & Brightness › Auto-Lock** to **Never** while you scan.
Turning the Dial doesn't count as using the iPad.

## 6. Scanning to the NAS

Do this once the stick works. Until then, rolls stay on the stick, and the stick only keeps
the roll you're working on.

**On the Synology** (DSM 6.2, Control Panel):
1. **File Services:** make sure SMB is on. DSM 6.2 already offers SMB3, its default maximum,
   so if you can't find or change **Advanced Settings › Maximum SMB protocol**, leave it.
2. **Shared Folder:** the folder for the scans, for example `Scans`. Its name goes in the
   fstab line below, with the same capitals.
3. **User:** make a user for the stick, for example `dualscan`, in the `users` group only,
   with **Read/Write** on `Scans` and **No access** on the other shared folders.
4. **A fixed address.** **Control Panel › Network › Network Interface** shows the NAS's
   address, for example `192.168.1.95`. If it says **Static IP**, the NAS keeps that address
   by itself. Either way, reserve it in the router too, so the router never gives it to
   another device:
   - Find the NAS's MAC address under **Info Center › Network**.
   - On a Zyxel router (http://192.168.1.1), go to **☰ › Netwerkinstelling › Thuisnetwerk ›
     Statische DHCP**. Add the MAC address with the NAS's IP address and switch it on. Other
     routers call this a DHCP reservation or a static lease.
   - A warning that the device must reconnect doesn't matter for a NAS with a static IP.

**On the stick** (on its own screen, or over SSH, see below):

```sh
# The NAS login, readable by root only
sudo install -m 600 -o root -g root /dev/null /etc/dualscan-nas.cred
sudo nano /etc/dualscan-nas.cred
```

Type these two lines, with the user and password from step 2, then save with Ctrl-O, Enter,
and close with Ctrl-X:

```
username=dualscan
password=the-password
```

The mount point. `chattr +i` makes the empty folder read-only, so nothing can land on the
stick when the share isn't mounted:

```sh
sudo mkdir -p /mnt/nas
sudo chattr +i /mnt/nas
```

Open `/etc/fstab` with `sudo nano /etc/fstab` and add this at the bottom as **one line**,
with your NAS's address and shared folder:

```
//192.168.1.95/Scans  /mnt/nas  cifs  credentials=/etc/dualscan-nas.cred,vers=3.0,uid=dualscan,gid=dualscan,file_mode=0640,dir_mode=0750,iocharset=utf8,_netdev,nofail,x-systemd.automount,x-systemd.mount-timeout=20  0  0
```

Mount it, check it, and start Dual Scan with the NAS:

```sh
sudo systemctl daemon-reload
sudo systemctl restart remote-fs.target
ls /mnt/nas                       # shows what's in the shared folder
findmnt /mnt/nas                  # the line should say cifs
sudo /opt/dualscan/src/install.sh # sees the fstab line; Dual Scan now saves to the NAS
```

- **Each roll:** gets a folder `YYYY-MM-DD_<roll name>` on the NAS when it starts, and each
  frame is saved there as it's scanned.
- **Exports:** go to Files or Photos on the iPad as always, and a copy goes to the roll's
  `Export` folder on the NAS.
- **⋯ › Library:** shows all the folders on the share.
- **NAS not reachable:** the page shows a red bar and doesn't scan until you press
  **Try again**.

If something goes wrong:
- **`mount error(95)` or "Operation not supported":** the NAS isn't offering SMB3. Set it in DSM
  as above, or change `vers=3.0` to `vers=2.1` in the fstab line.
- **`mount error(13)` or "Permission denied":** the user name or password is wrong, or the
  user can't write to the shared folder.
- **`ls /mnt/nas` hangs and then fails:** the NAS is off or the address is wrong. Try
  `ping 192.168.1.95`.

## 7. Without a screen

Now unplug the screen and keyboard. The stick only needs power and the scanner.

- **Turn it off:** with the power button in the page's top bar, not by pulling the plug.
- **Turn it on:** with the button on the stick, or by itself after a power cut if you set
  that in the BIOS.
- **Log in from the Mac** when you need to, in Terminal:
  ```sh
  ssh your-user-name@dualscan.local
  ```
- **Updates:** the page shows an **Update** button when there's a new version. Press it when
  you're not scanning.
- **Away from home:** ⋯ › **Connection** › **Direct**, then on the iPad join the Wi-Fi
  "Dual Scan". The page is at http://dualscan.local, or http://10.42.0.1. With no known
  Wi-Fi in range, the stick switches to Direct by itself after a minute.
  - With the NAS set up, scanning there stops: Direct has no home network, so the NAS can't
    be reached and the page says so.

## When something's wrong

Over SSH, or on a screen:

| Problem | Try |
|---|---|
| The page doesn't open | `systemctl status dualscan`; the address from `hostname -I` |
| What is it doing? | `journalctl -u dualscan -f` (Ctrl-C to stop) |
| The scanner isn't found | `lsusb` should list `132b:000a`. If not: another cable or port, and turn the scanner off and on |
| Start Dual Scan again | `sudo systemctl restart dualscan` |
| Update by hand | `sudo /opt/dualscan/src/install.sh` |
| The NAS | `findmnt /mnt/nas` and `ls /mnt/nas`; see section 6 |
| Forgot the Direct password | ⋯ › Connection on the page shows it |

The installer can be run again at any time. It changes nothing you've set up, and it
updates Dual Scan.
