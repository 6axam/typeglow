# Kitty integration

Kitty 0.49+ can render Typeglow with a shader pipeline. It detects newly changed white pixels during user activity and fades their glow over 900 ms. The original terminal pixels remain visible, and terminal text is not sent to the overlay process.

Install Kitty and `slangc` (the `shader-slang` package on Arch), then launch:

```sh
./integrations/kitty/typeglow-kitty
```

The launcher prepares a runtime copy of the pipeline. The Typeglow bar toggle updates managed Kitty windows that use that exact pipeline. To make the launcher the default for new desktop-launched Kitty windows, use `python3 tools/enable_kitty.py` after reviewing the script; it backs up the previous user desktop entry. Existing Kitty windows need to be reopened through the launcher.

This is an approximation, not character-level input tracking. Program output during user activity can glow too. Large scene changes clear the history, but the shader does not receive exact scroll events. The first character after a period of inactivity can be missed. Passwords with terminal echo disabled have no visible glyphs to illuminate.
