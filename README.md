# Typeglow

A small typing effect for Omarchy and Hyprland. Typeglow adds a soft glow to the outline of each newly typed character, then fades it out. The application still draws the text; Typeglow draws a click-through Wayland overlay on top.

![Typeglow on a Qt text field](preview.png)

This is an early release. It works where an application exposes reliable character positions through AT-SPI; it will skip fields where it cannot verify those positions. The Rust backend handles accessibility events, geometry, capture and animation state. Quickshell renders the overlay. Kitty has a separate GPU shader integration.

## Requirements

- Hyprland on Wayland, with `grim` supporting `-T` to capture a foreign toplevel
- Quickshell with `QtQuick.Effects`, `at-spi2-core`, and `grim`
- Rust and Cargo to build from source
- Python 3 only for the optional Omarchy installer and test tools
- For the Kitty integration: Kitty 0.49+ and `slangc` (`shader-slang` on Arch)

On Arch/Omarchy, install any missing dependencies with your package manager. Check `grim -h` for the `-T` option before using the overlay.

## Build and run

The [latest release](https://github.com/6axam/typeglow/releases/latest) includes a prebuilt archive for x86-64 Arch/Omarchy. Extract it and run `./typeglow start` from the extracted directory. It is dynamically linked against system libraries; build from source if it does not match your system.

```bash
git clone https://github.com/6axam/typeglow.git
cd typeglow
cargo build --release --locked --manifest-path rust-mask/Cargo.toml
./typeglow start
./typeglow status
./typeglow stop
```

Run these commands inside the Hyprland session. `./typeglow run` runs in the foreground; stop it with Ctrl+C. If the Omarchy plugin is already installed, the project launcher delegates to the installed copy.

### Omarchy bar widget

After building, install the plugin with:

```bash
python3 tools/install_omarchy.py
```

The installer copies the service to `~/.config/omarchy/plugins/maks.typeglow`, backs up the bar configuration, and adds a movable toggle to the center section. It preserves the existing center anchor. It refuses to overwrite an existing Typeglow plugin. The widget restores the last on/off state when the bar starts.

The installed configuration is `~/.config/omarchy/plugins/maks.typeglow/service/config.json`. Toggle the effect off and on after editing it. An optional Kitty launcher can be installed with `python3 tools/enable_kitty.py`; it changes the user desktop entry and applies to new Kitty windows. Review that script before running it.

## Configuration

Edit `config.json` in the active service directory, then restart Typeglow. The defaults are:

| Setting | Default | Description |
| --- | --- | --- |
| `color` | `#fff0c9` | Glow color in `#RRGGBB` format |
| `intensity` | `1.0` | Intensity, from 0 to 1 |
| `duration` | `900` | Fade duration per character, in milliseconds |
| `radius` | `7` | Blur radius in logical pixels |
| `settle_ms` | `1` | Delay before querying the updated layout; increase if characters are skipped |
| `max_glows` | `96` | Maximum simultaneous character glows |
| `include_classes` | `[]` | Optional Hyprland window-class allowlist; empty allows all supported applications |

A separate configuration can be supplied with `TYPEGLOW_CONFIG=/absolute/path/config.json` when starting the service.

## Application support

- **Qt fields:** tested on `QLineEdit` and `QTextEdit`, including Cyrillic, insertion in the middle, Backspace, newlines, focus changes, scrolling and moving a window. A Qt 6.12 `QPlainTextEdit` field exposed unreliable coordinates and was skipped.
- **Chromium-based apps:** accessibility must be enabled by the application. Opera GX and Codex were tested with separate accessibility-enabled profiles before the Rust backend rewrite; the current backend has not been independently rechecked in those apps. A full application restart may be needed after enabling accessibility.
- **Telegram Desktop:** a search field was tested before the Rust rewrite. The message composer has not been verified.
- **Kitty:** uses a separate shader, not AT-SPI. See [the Kitty notes](integrations/kitty/README.md) for setup and limitations.

Application support depends on accessibility metadata and geometry, not just the toolkit. Scaled, rotated and multiple displays have not been tested thoroughly.

## How it works

Typeglow listens for accessibility events from the active editable field, checks the active window and character bounds, and captures a small region of the application surface with `grim`. It extracts a mask of each new character and passes the masks to a transparent, input-free layer-shell window. Each mask has its own fade timer. Changes of focus or window geometry clear stale glows.

Password fields are skipped. A character is briefly queried to identify whitespace; typed text is not logged or persisted. Captured pixels and masks stay in memory and are discarded after use. No keyboard interception is used.

The capture step starts `grim` for each batch and waits for a frame, so the `settle_ms` setting is not the total input-to-glow latency. The Kitty shader detects changed pixels during user activity and may also illuminate program output.

## Checks

The optional Qt fixture requires `python-pyqt6`, `python-atspi`, and `python-gobject`:

```bash
./typeglow start
/usr/bin/python tools/live_check.py
```

It opens its own test window and exercises insertion, deletion, independent fades, focus, password exclusion, scrolling and window movement. It does not type into your existing applications. For troubleshooting, stop the service and run `TYPEGLOW_DIAGNOSTIC=1 ./typeglow run`; diagnostics do not include typed text.
