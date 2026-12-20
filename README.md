# Telegram Bot Notifier by chriz74x

A local web configurator and Python helper for two-way messages between a Commodore 64 and Telegram. Choose one of two C64 transports: a physical NodeMCU ESP8266 modem using UP9600, or VICE's emulated SwiftLink ACIA.

![C64 Telegram Bot Notifier](web/screenshot.png)

## Requirements

- Python 3.10 or later
- CC65 tools `ca65` and `ld65` available on `PATH`
- A Telegram bot token and numeric destination chat ID
- For NodeMCU: a C64 UP9600 Wi-Fi modem configured for AT commands and TCP connections
- For SwiftLink: VICE with ACIA/SwiftLink emulation enabled

The configurator detects whether the host computer runs macOS, Windows, or Linux. It lists active IPv4 interfaces for the NodeMCU build. The VICE build uses the local loopback address and does not ask you to select an interface.

The generated PRG uses the C64 40-column character screen and the supplied 64-glyph character set in [`c64/chars.bin`](c64/chars.bin). Its status and input rows are written directly to fixed screen-memory positions, so they stay on the page without scrolling the top row away. A `REPLY` row shows incoming Telegram text while the program waits at its message prompt.

## Start the configurator

On macOS and Linux, open a terminal in this folder and run:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python run_configurator.py
```

On Windows PowerShell, run:

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python run_configurator.py
```

Install CC65 for your operating system and make sure both `ca65` and `ld65` can be launched from the same terminal. Restart the configurator after installing CC65. The setup page reports whether each tool is available.

Choose **NodeMCU ESP8266 modem (UP9600)** or **VICE emulated SwiftLink (ACIA)**, enter the Telegram bot token and numeric chat ID, then select **Save settings and build … PRG**. The build selection controls which serial driver code is compiled into `runtime/build/tg_telegram_bridge.prg`.

## NodeMCU ESP8266 build

1. Select the active Wi-Fi or Ethernet address that the C64 modem can reach.
2. Build the NodeMCU PRG and select **Start helper bridge**.
3. Load `runtime/build/tg_telegram_bridge.prg` on the C64 and run it using your usual disk or transfer setup.
4. Enter a message at the C64 prompt. The PRG initializes the UP9600 modem, sends its AT commands and opens TCP to the selected computer address on port `25232`. WiFi SIXFOUR reports `NO CARRIER` after `ATH` hangs up an old session, which the PRG recognizes as a successful hangup.
5. From the configured Telegram chat, send a text message to the bot. Its text appears on the C64 `REPLY` row while the program is waiting for another message.

The modem retains its own Wi-Fi firmware and configuration. This package does not flash it. The PRG opens one TCP connection and keeps it open while it waits for messages, allowing the bridge to send replies back. Keep the computer, modem, and helper on the same reachable network. Reserve the selected computer address in the router if possible; rebuild the PRG if that address changes.

## VICE SwiftLink build

Select **VICE emulated SwiftLink (ACIA)**. The generated PRG uses the SwiftLink ACIA at `$DE00`, configures 38400 baud, and writes the message directly to the VICE RS232 socket. It does not send modem AT commands.

Set only these VICE options for this build:

| VICE option | Value |
| --- | --- |
| Enable ACIA RS232 interface emulation | On |
| Device | Serial 3 |
| Base address | `$DE00` |
| IRQ | NMI |
| Emulation mode | Swiftlink |
| Serial 3 device | `127.0.0.1:25232` |
| Serial 3 baud field | `38400` (VICE ignores this field for a TCP socket) |
| Serial 3 IP232 | Off |
| Userport RS232 emulation | Off |

Start the helper bridge on the same computer as VICE, then load the generated PRG and run it. Enter a message and press Return. The PRG sends the text followed by CR/LF to the bridge, reports **SENT TO BRIDGE**, and returns to the prompt for another message. Send a text message from the configured Telegram chat to the bot. While the C64 is waiting at the prompt, the text appears on its `REPLY` row.

The two baud values have different roles. The PRG writes `$1F` to the SwiftLink ACIA control register at `$DE03`. SwiftLink mode doubles the register's 19200 baud value to 38400 for the emulated C64 link. The Serial 3 device is a TCP socket, so VICE ignores its separate baud field. That field applies when Serial 3 points to a physical serial port. VICE documents both the socket device and the physical-port baud setting in its [RS232 manual](https://vice-emu.sourceforge.io/manual/vice.pdf#page=98), and defines SwiftLink's doubled baud rates in its [ACIA source](https://fossies.org/linux/misc/vice-3.10.tar.gz/vice-3.10/src/acia.h).

## Bridge and Telegram setup

The Python helper listens on all IPv4 interfaces at `0.0.0.0:25232`. It receives each C64 line and sends it to Telegram over HTTPS. At the same time, it polls Telegram for incoming text messages and sends them over the open TCP connection to the C64. The operating system firewall may ask whether Python can accept local network connections.

Create a bot with `@BotFather` and paste its bot token into the setup page. Start a conversation with the bot before sending messages to your account. Enter the numeric chat ID for the destination. Group and channel chat IDs can be negative. Usernames are not accepted.

The bot token and chat ID are written to `runtime/bridge_settings.py` on the computer. The `runtime` directory is ignored by Git and must not be committed. The setup page does not return saved credentials to the browser after the build completes.

Telegram replies use the Bot API's [`getUpdates` long polling](https://core.telegram.org/bots/api#getupdates). A bot token cannot use `getUpdates` while a webhook is set. Remove the webhook in the bot's existing hosting setup before starting this bridge if Telegram reports a webhook conflict. Only text messages from the configured numeric chat ID are delivered to the C64. The screen shows the first 30 ASCII characters. Accented or other non-ASCII characters are simplified or replaced to fit the C64 character set. Replies already waiting from before the helper starts are skipped.

If the page reports that TCP port `25232` is already in use, it shows the listener and its process ID. Select **Stop process** to stop a listener owned by your account, then start the bridge. The page asks for confirmation before stopping it. A process owned by another account must be stopped from that account or by the operating system administrator.

## Repository contents

- `run_configurator.py` serves the local setup page, detects interfaces and operating system, saves settings, builds either PRG variant, and starts or stops the helper.
- `bridge.py` keeps C64 connections open, forwards C64 messages to Telegram, and polls Telegram for text replies to send back to the C64.
- `web/` contains the English setup page, styles, and browser behavior.
- `c64/` contains the C64 program template, UP9600 driver, linker configuration, and the driver's license.
- `runtime/` is created on first run and contains local settings and build output.

The C64 screen uses character mode with a black background, green text, and the 64-glyph set from `chars.bin`, loaded at `$2000`. The 40-column layout shows the bridge address, latest result, previous sent message, latest Telegram reply, and connection progress at fixed rows. The `RESULT`, `LAST`, and `REPLY` labels include colons. Keyboard input uses the non-echoing KERNAL `GETIN` routine, and the program draws the input preview directly on its fixed row. Long input messages scroll horizontally within that row. Incoming replies appear while the C64 waits for keyboard input. A short SID tone confirms a send, and a two-note SID chime announces an incoming reply. The NodeMCU build displays modem command progress; the SwiftLink build reports its ACIA and Serial 3 status. Both return to the message prompt after a send attempt.

The UP9600 driver retains the CCGMS BSD 3-Clause license in `c64/LICENSE_CCGMS.txt`;

Charset from C64 game Attack Of The Mutant Camels by Jeff Minter.
