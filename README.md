# Desktop control for GNOME Wayland

A small MCP server. It lets an MCP client see your GNOME desktop and use the mouse
and keyboard on it. It works through the normal GNOME screen sharing dialog.

- It talks over stdin and stdout only. It opens no network port.
- It needs no root, no uinput and no extra packages from pip.
- It needs system Python 3 with Pillow and PyGObject, and the GNOME desktop portal
  (`python3-pil`, `python3-gi`, `xdg-desktop-portal-gnome`).

## Add it to an MCP client

Add a stdio server with this command. Use the full path to this folder:

```sh
/usr/bin/python3 -I -B /path/to/opensky/server.py
```

It is meant for the moments when a window, menu or pop-up blocks the work and no
command can do it.

Do not allow the input tools without asking. Approve each call.

## Tools

| Tool | What it does |
| --- | --- |
| `screenshot` | Shows the screen. The first call opens GNOME's dialog. |
| `click` | Left or right click, 1 to 3 times. |
| `move` | Moves the pointer. |
| `scroll` | Scrolls up or down, 1 to 10 steps. |
| `type_text` | Types up to 2000 characters. Can click the text field first. |
| `press_key` | Presses a key or a shortcut, such as `ctrl+l`. Can click first. |
| `stop` | Ends screen sharing. |

In GNOME's dialog, choose one display and turn on "Allow Remote Interaction".
Positions are pixels in the last screenshot. Each action returns a new screenshot, or
the same picture with "No visible change". The pointer is not in the picture. Its
position is in the text.

## Green pointer

GNOME has one pointer, so the server moves yours. To see when it does, make a green
copy of your pointer theme once:

```sh
/usr/bin/python3 -I make_green_pointer.py
```

The pointer is then green while the server sends input, and for 1.5 seconds after. The
helper changes the GNOME setting `cursor-theme` for that time and sets it back. If it is
killed and the pointer stays green, run
`gsettings reset org.gnome.desktop.interface cursor-theme`. Without the green theme,
nothing changes.

## How to stop

- Click the screen sharing icon in the GNOME top bar and stop sharing.
- Or call the `stop` tool.
- Or close the MCP client. If the client cancels a running action, sharing ends too.
- Sharing also ends after 5 minutes without a tool call.

After a stop, input tools do not work. The next `screenshot` asks you again.

## Safety rules

- GNOME asks for permission in every session. No permission token is requested,
  saved or logged.
- Typed text and screenshots are not logged or written to disk.
- Enter, Ctrl+J, Ctrl+M and line breaks are refused, unless `submit` is true. With
  `submit`, `type_text` also presses Enter once at the end.
- Control characters are refused. This includes Tab in `type_text`.
- Input is refused while you use the mouse or keyboard. The server waits up to
  1.5 seconds for you to finish, because the key press that approves a call counts too.
- The helper clicks only when GNOME confirms the pointer position.

## Risks

- This is your real desktop, not a sandbox. A wrong click can delete, send or buy
  something. `submit` protects only against Enter. Space, a click, Ctrl+D or a paste
  shortcut can also start an action.
- The client can see everything on the shared display. Close private windows first.
- Text on the screen, such as a web page, can try to give the client instructions.
- If the client runs in a terminal on the same display, input can go to that terminal.
  It could even answer the client's own permission question.
- The check for your activity needs a moment (about 0.2 seconds). It can miss input
  that comes at the same time.

## Known limits

- One display at a time. Vertical scroll only.
- It can type only characters that the active keyboard layout has. It does not use the
  clipboard.
- With fractional display scaling, GNOME may not confirm some positions. The click is
  then refused.

## Tests

```sh
/usr/bin/python3 -B -m unittest discover -s tests -v
```

The tests use a fake helper. They share no screen and send no input.

## Vendored files

`vendor/gnome-portal.py` and `vendor/pipewire.py` come from
[saadkamal/opensky](https://github.com/saadkamal/opensky), commit
`1740d9ebdb0a1999cabd8ae53bee2277654dc150`. They are under the MIT License, see
`LICENSE`. Keep that file with them.

`pipewire.py` is unchanged. `gnome-portal.py` has these edits:

1. `persist_mode` is 0 (`ASK_EVERY_TIME`) and not 2 (`KEEP_UNTIL_REVOKED`), so GNOME
   asks in every session and gives no restore token.
2. `layout_keys` also reads the AltGr level of the layout. On a French keyboard this is
   needed for characters such as `@`, `#` and `{`.
3. If GNOME stops reporting input activity, the session closes. Before, the check for
   an active user would have stopped without a sign.
4. Parts that this server does not use are removed: hiding Opensky's bar, clipboard
   paste and restoring a saved permission.
5. The pointer is green while the helper sends input (`Mark`).
