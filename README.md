# Stylus98

Stylus98 is a lightweight, Classic 98-style Linux desktop app for watching an iPhone through UxPlay and positioning a stylus with a GRBL CNC. The initial target hardware is the Genmitsu 3018-PRO with GRBL 1.1.

## Run the Linux release

The x86-64 build targets Ubuntu 26.04. Install the desktop runtime dependencies:

```bash
sudo apt install uxplay avahi-daemon gstreamer1.0-plugins-base \
  gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav \
  gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 libxcb-cursor0 psmisc
```

Download `stylus98-linux-x86_64` from [Releases](https://github.com/qdaicho/stylus98/releases/latest), then run:

```bash
chmod +x stylus98-linux-x86_64
./stylus98-linux-x86_64
```

Stylus98 checks GitHub Releases on startup and from **Help → Check for updates**. Where the portable executable is writable, it can install a newer release after checking the asset size and SHA-256 digest supplied by GitHub. Accept the update to download, install, and restart from the app. If the CNC is busy, wait for it to report Idle and use **Help → Restart to finish update**. In-app installation requires the compiled executable in a writable directory.

## Connect

- Plug the iPhone into the PC over USB and open Stylus98. By default, detecting the iPhone starts the AirPlay receiver. You can also start the receiver manually.
- On the iPhone, go to **Control Center → Screen Mirroring → Stylus98**. Enter the PIN shown in the receiver log or the app's pairing line. The phone and PC need AirPlay connectivity on the local network. USB is the receiver trigger. The screen stream travels over AirPlay, then over loopback into the preview.
- Close Candle or any other serial sender. Select the GRBL port and click **Connect**. Stylus98 uses 115200 baud. On Ubuntu, the account typically needs membership in `dialout`.
- **Home** sends `$H`. Put the phone aside before homing. Homing requires installed, tested switches and correct GRBL homing configuration. The optional **Enable homing** control changes only `$22`. If the router lacks switches, jog and set the work origin manually.

## Calibrate and tap

Secure the phone, align it in portrait with +X to the right and +Y toward the top, and use a compliant capacitive stylus with the spindle off. Set G54 XY zero at the intersection of the lower and left **active display** edges. Set Z zero where the tip just touches the glass and confirm +Z lifts. Ensure the phone is flat, the axes have travel and the entire path is clear. Enter the active screen dimensions rather than the case dimensions. The initial values estimate the iPhone 16 Pro's active rectangle from Apple's reported resolution and pixel density.

Click a point in the live preview. The inner gutter snaps to the nearest screen edge, including corners. Verify the indicated XY target and arm the calibration checkbox after zeroing, then click **Tap selected point**. The app lifts the stylus, moves to the target, moves quickly to 0.35 mm above the glass, slows for the final approach to Z zero, briefly dwells, then retracts. XY travel defaults to 1,000 mm/min and Z clearance defaults to 600 mm/min. Both are adjustable in the app and GRBL still applies its configured speeds and acceleration limits. Manual Z jogging is capped at 300 mm/min. Test with a soft setup first. If the preview has stopped receiving frames, verify the target on the phone before confirming the tap. The router cannot sense stylus pressure. **Feed hold / cancel jog** is a controller command. Use the machine's physical stop or power cutoff if needed.

The app provides individual target selection and taps. `tap_commands()` and the GRBL transport are the starting points for later automation.

## Develop and build

Install the runtime dependencies above plus `python3-gi python3-venv python3-dev build-essential patchelf`. Use the distribution Python for its GStreamer bindings.

```bash
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python stylus98.py
.venv/bin/pip install Nuitka==4.4.3 ordered-set zstandard
./build.sh
QT_QPA_PLATFORM=offscreen build/stylus98-linux-x86_64 --smoke
```

To publish a new release, update `VERSION` in `updates.py`, commit the change, and push the matching version tag. The release workflow builds the executable with Nuitka, smoke-tests it, and attaches the binary and checksum to GitHub Releases.
