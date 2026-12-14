# Rolling back to an earlier version

If an update breaks something, you can go back to the version you had before.
Your settings, saved headsets and SSH keys are kept: they live in Frame
Control's data folder, not in the app.

## From the app

Open **Settings → Privacy & updates** and click **Roll back to 0.4.x**. The
app asks first, then installs that version the same way it installs updates:
the installer's SHA-256 must match both the release's `update.json` and its
[`SHA256SUMS`](../README.md#is-it-safe-check-your-download) before anything is
replaced. Then Frame Control restarts on the older version.

- The version offered is the one you updated from. If the app doesn't know it
  (a fresh install), it's the newest published release older than yours.
- The version you rolled back from isn't offered again. The next newer
  release is offered as usual. **Check for updates** still shows it if you ask.
- Frame Control keeps the previous AppImage on Linux, and the last two
  installers it downloaded on Windows and macOS. A rollback to one of those
  needs no download, so it also works offline.

Frame Control also offers the rollback by itself, in a banner and, if needed,
in a dialog when it starts:

- **The version didn't start properly the last two times.** It might crash,
  or its page might never appear. The dialog appears at the next start,
  before the page has to work.
- **The version was withdrawn.** If a release turns out to be broken, the
  maintainer withdraws it. Copies running it then show the banner, and other
  copies are never offered it.

If Frame Control can't start at all, its error page has a **Roll Back to an
Earlier Version…** button.

The app can't replace itself if it was installed from the `.deb`, from the
Windows `.zip`, or is still running from the macOS disk image. Then the rollback
button opens the release page instead; install from there as below.

## By hand

1. Open the [releases page](https://github.com/saphid/frame-control/releases)
   and choose the version you want. Pick a published release, not one marked
   **WITHDRAWN**.
2. Under **Assets**, download your installer and `SHA256SUMS`, and
   [check the download](../README.md#is-it-safe-check-your-download).
3. Install it:

   | You have | Do this |
   |---|---|
   | **Windows** installer | Quit Frame Control (also from the tray), then run `Frame-Control-Setup-x64.exe`. It installs over the newer version. |
   | **Windows** `.zip` | Quit Frame Control, delete the old folder, and extract the older `.zip` in its place. |
   | **macOS** | Quit Frame Control. Open the `.dmg` and drag **Frame Control** to **Applications**, and choose **Replace**. |
   | **Linux** AppImage | Quit Frame Control. Replace your AppImage with the older one, then run `chmod +x Frame-Control-linux-*.AppImage`. |
   | **Linux** `.deb` | `sudo apt install --allow-downgrades ./Frame-Control-linux-amd64.deb` (`arm64` on ARM). |

4. Open Frame Control. After a rollback by hand it doesn't offer the newer
   version again either, until a newer release is out.

Version 0.4.67 and earlier don't have this feature. If you go back to one of
those, it can offer the newer version again. Click **Later** on its banner.

## Tell us what broke

Use **Report a problem** in **Privacy & updates** or the
[Discord](https://discord.gg/eq8VMhqGYw), and say which version broke. With
usage statistics on, the app also sends one coarse `update_health` event
after each update, so a broken release shows up quickly; see
[privacy.md](privacy.md#usage-events) for its exact fields.
