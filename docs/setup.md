# Setup

Everything to set Labelburg up in depth. You do not need it to design and print labels; the [installation](../README.md#get-started) is enough for that.

## Settings

| Environment variable | Meaning | Default |
|---|---|---|
| `PRINTER_PRINTER` | The printer, see [Printer addresses](#printer-addresses) | `?` |
| `PRINTER_MODEL` | Model of a printer that does not report it, e.g. a network printer. Models of other makers than Brother are named with their maker, e.g. `PUQU/Q00`, `Epson/ESC-POS` (`Epson/ESC-POS-180` for a receipt printer with a 180 dpi head, e.g. a TM-T88), `TSC/TSPL` (`TSC/TSPL-300` for a TSPL printer with a 300 dpi head), `Zebra/ZPL` (`Zebra/ZPL-300` for a ZPL printer with a 300 dpi head), `DYMO/LabelWriter-450` (also the 450 Turbo and the label side of the 450 Duo, `DYMO/LabelWriter-450-Twin-Turbo`, `DYMO/LabelWriter-4XL` and `DYMO/LabelWriter-SE450` for the others of the LabelWriter 450 series, `DYMO/LabelWriter-550`, `DYMO/LabelWriter-550-Turbo`, `DYMO/LabelWriter-5XL` and `DYMO/LabelWriter-Wireless` for the 550 series and the LabelWriter Wireless) or `DYMO/LabelManager-PnP` (`DYMO/LabelManager-280`, `DYMO/LabelManager-420P` and `DYMO/LabelManager-PC-II` for the other LabelManager tape printers, `DYMO/LabelWriter-450-Duo-Tape` for the tape side of the LabelWriter 450 Duo), Brother ones with or without it (`Brother/QL-800`), cat printers by their Bluetooth name, e.g., `Cat/GB01` or `Cat/MX06`. Phomemo printers are `Phomemo/M02`, `Phomemo/M02Pro`, `Phomemo/T02`, `Phomemo/M110`, `Phomemo/M120`, `Phomemo/M220`, `Phomemo/M421`, `Phomemo/D30`, `Phomemo/D35` and `Phomemo/Q30`. Supvan printers, also sold as Katasymbol, are `Supvan/T50` (all of the T50 series, e.g. the T50M Pro), `Supvan/T80`, `Supvan/E10` (also the T1, T10, T10 Plus, T10 Pro, T11, T12, A10 Plus and A10 Pro), `Supvan/E11` and `Supvan/E12`. Brother's TD-2 and TD-4 printers are `TD-2020`, `TD-2120N`, `TD-2125N`, `TD-2125NWB`, `TD-2130N`, `TD-2135N`, `TD-2135NWB`, `TD-2310D`, `TD-2320D`, `TD-2320DSA`, `TD-2350D` and `TD-2350DSA` (each with `-300` for the one with a 300 dpi head, e.g. `TD-2310D-300`), `TD-4210D`, `TD-4215D`, `TD-4410D`, `TD-4415D`, `TD-4420DN`, `TD-4425DN`, `TD-4455DNWB`, `TD-4520DN`, `TD-4525DN`, `TD-4550DNWB` and `TD-4555DNWB`; their RD rolls are the label sizes `td2-`, `td23-` and `td4-<width>[x<length>]` of each series, `td4-300-102x152` and the like for 300 dpi. `Other/IPP` is an "Other printer" on IPP (`Other/IPP-203` for one with a 203 dpi head). A printer that reports its model keeps it, unless the model given is of a driver that takes it too, e.g. `Zebra/ZPL` for one that also speaks TSPL, or is the same printer of the other resolution where the printer names none, e.g. `Zebra/ZPL-300` for one that reports `Zebra/ZPL`. A printer known only from a list of device IDs, not by its commands, keeps the model given; left unset, the device ID decides. | `QL-800` |
| `PRINTERS` | Several printers of different models instead of `PRINTER_PRINTER` and `PRINTER_MODEL`, as `<model>=<printer>`, comma-separated, e.g., `QL-700=usb://0x04f9:0x2042,QL-1100=file:///dev/usb/lp1,PUQU/Q00=bt://<MAC>`, the models as for `PRINTER_MODEL`. A name in front, e.g., `Kitchen:QL-700=usb://0x04f9:0x2042`, is shown in the label designer, and requests may choose the printer by it (`printer=Kitchen`). There is no detection, each printer keeps its model and its own printer settings, requests that name no printer go to the first one. The demo printer is offered only when listed, e.g., `QL-700=simulation`. | none |
| `ADD_PRINTERS` | Where printers the search does not find may be added in the Settings of the label designer: `local` only in your own network (private addresses, `localhost`, 100.64.0.0/10 as on Tailscale, which also holds the carrier-grade NAT of your provider, and names like `printer.local` that lead there), `any` also elsewhere, `off` not at all, printers added before are then not used. The same holds for network printers that requests name by their address, e.g., `tcp://<host>`, and that are neither configured, added nor found by the search. Anyone who can open Labelburg can add printers, with `LABELBURG_PASSWORD` set anyone who knows it, and the answers of Identify show them which hosts and ports exist there, the refusals of requests whether a name exists and is local. | `local` |
| `LABEL_DEFAULT_SIZE` | Label size the label designer starts with when the printer does not report its roll, e.g., the demo printer. The name tells the kind: `62` or `102` is endless tape, `62x29` or `103x164` die-cut labels, `d24` round ones. | `62` |
| `LABEL_DEFAULT_ORIENTATION` | `standard` or `rotated` | `standard` |
| `LABEL_TEMPLATE_ENV_VARS` | Environment variables labels may insert with `{{env:<var>}}`, comma-separated. All others stay empty, so that nobody can read secrets of the server through a label. | none |
| `LABELBURG_PASSWORD` | A password for the label designer and the API, see [Password](#password) | none |
| `WEBHOOK_PASSWORD` | Turns on the webhook, see [API](api.md) | off |
| `PAPERLESS_URL`, `PAPERLESS_TOKEN` | Address and API token of Paperless-ngx, whose next archive serial number `[ASN]` continues from, see [Paperless-ngx](paperless.md) | none |
| `HOSTS` | Further host names Labelburg answers besides those of the home network, comma-separated, e.g., `labels.example.com` or `.example.com` with its subdomains, see [Host names](#host-names). `MCP_HOSTS`, its former name, still works. | none |
| `TRUSTED_HOSTS` | Only these host names, comma-separated, e.g., `labels.local,192.168.0.10`, instead of those of the home network and `HOSTS` | none |
| `PROXY_COUNT` | Number of reverse proxies in front of the server, e.g. to serve the label designer below a path, see [Reverse proxy](reverse-proxy.md). Only then the `X-Forwarded-*` headers they set are used, others could fake them. | `0` |
| `PRINT_MAX_COUNT` | Most labels per print request | `100` |
| `MCP_ENABLED` | `false` to turn off the [MCP endpoint](mcp.md) for AI assistants | `true` |
| `MCP_MAX_COUNT` | Most labels per call of an [AI assistant](mcp.md) | `10` |
| `MCP_TOKEN` | A token the [MCP endpoint](mcp.md#token) then asks for as `Authorization: Bearer <token>` | none |
| `MAX_CONTENT_LENGTH` | Largest request in bytes, e.g. for uploaded images | 32 MB |
| `FONT_FOLDER` | Folder with more fonts, see [Fonts](#fonts) | none |
| `SYSTEM_FONTS` | `false` to offer only the fonts of `FONT_FOLDER`, not those installed on the system | `true` |
| `LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` | `WARNING` |
| `SERVER_PORT` | Port the server listens on with `python3 run.py`, e.g. for several instances on one host. The container always uses 8013, map another port with `ports:`. | `8013` |

Other settings, e.g. the default font and margins, go into `instance/application.py`, see [`config.py`](../config.py). Environment variables take precedence over it. An invalid value stops the server at startup with a message naming the variable.

## Password

With `LABELBURG_PASSWORD` set, e.g., in a shared network, Labelburg asks for it: browsers sign in once and stay signed in for a year, programs send it with each request, see [API](api.md#password). After five wrong passwords from one address within a minute, it is refused for a minute. This slows down guessing in the home network. A server reachable from the internet belongs behind a [reverse proxy](reverse-proxy.md) that limits requests itself, with `PROXY_COUNT` set, so that each client counts by its own address, not by the proxy's. A new password signs everyone out, "Sign out" in the Settings under About signs out one browser. What a phone shares with the installed app while signed out is not kept; share it again after signing in. The webhook keeps `WEBHOOK_PASSWORD`, and the [MCP endpoint](mcp.md#token) keeps `MCP_TOKEN` where it is set. Spaces around it, `MCP_TOKEN` and `WEBHOOK_PASSWORD` are left out. Sign-ins are signed with `SECRET_KEY` of `instance/application.py`, else with a key made once and kept in `.secret_key` in the folder of the labels. Over plain http the password crosses the network readable; from outside the home network use https, see [Reverse proxy](reverse-proxy.md).

## Host names

Labelburg answers only requests for the names a home network uses, IP addresses, single-label names (e.g., `printserver`) and names ending in `.local`, `.lan`, `.home`, `.home.arpa`, `.internal`, `.localdomain` or `.fritz.box`, and for those listed in `HOSTS`. That protects against DNS rebinding, where a website points its own name at your server to use it through your browser. Other names go into `HOSTS`, e.g., of a domain of your own, behind a [reverse proxy](reverse-proxy.md), of Tailscale (`*.ts.net`) or of dynamic DNS like DuckDNS or `synology.me`.

## Printer addresses

| Address | Printer |
|---|---|
| `?` | Printers found automatically: on USB, also ones plugged in later, and on the network, see [Network printers](#network-printers) |
| `file:///dev/usb/lp<N>` | A USB printer, Linux only |
| `usb://<vendor>:<product>[/<serial number>]` | A Brother, Epson, Niimbot B1, Phomemo, Supvan T50 or T80, TSPL, ZPL or DYMO printer on USB, also on macOS. On Windows untested, PyUSB needs the WinUSB driver for the printer, e.g. installed with Zadig. The serial number tells printers of the same model apart. |
| `tcp://<host>` | A network printer, an IPv6 address in brackets |
| `vc500w://<host>` | A VC-500W on the network |
| `usbip://<host>` | A USB printer another device shares, see [USB/IP](usbip.md) |
| `ipp://<host>[:<port>][/<path>]` | An "Other printer" on IPP, e.g. one LPrint drives, or an "Office printer" (model `Other/Office`), `/ipp/print` if the path is left out. `ipps://` alike over TLS, without checking the certificate, which printers make themselves. See [Network printers](#network-printers). |
| `cups://<queue>` | A queue of CUPS on the same computer, the same as `ipp://localhost:631/printers/<queue>`. From a container, a queue the CUPS of the host shares is `ipp://<host>:631/printers/<queue>`. Queues that ask for a login cannot be used. |
| `bt://<MAC>[/<RFCOMM channel>]` | A Nelko P21, Niimbot D110_M, Brother PT-P710BT, PT-P910BT, PT-D460BT, PT-D610BT, PT-E310BT or PT-E560BT, TSPL label printer or ESC/POS receipt printer on Bluetooth, channel 1 if left out, another Niimbot printer on Bluetooth LE, a cat printer on Bluetooth LE, or a PUQU Q00, Q1, AQ20 or Reekon P1 Tagger: on Bluetooth LE by the address it has there, on classic Bluetooth with its channel, `bt://<MAC>/2`. A D110_M, the Brother printers and the TSPL and ESC/POS printers have to be paired with the computer, a P21, the other Niimbot printers, a cat printer and a PUQU on Bluetooth LE need no pairing. A Phomemo M02, M02 Pro, T02, M110, M120, M220, D30, D35 or Q30 is reached over Bluetooth LE without pairing, all but the Q30 also over classic Bluetooth where the address names a channel, e.g. `bt://<MAC>/1`, a Phomemo M421 always, on channel 1 if left out. A Supvan printer is reached over Bluetooth LE without pairing, a T50, T80 or E10 also over classic Bluetooth where the address names a channel. In a container only with `network_mode: host`. Bluetooth LE needs Python 3.14 or newer, as in the container. |
| `serial:///dev/ttyACM<N>` | A Phomemo printer that is a serial port on USB, e.g. an M02 or T02 of `4c4a:4155`, Linux only, through PyUSB also as `usb://0x4c4a:0x4155`. Both only in `PRINTER_PRINTER` or `PRINTERS`, requests cannot name them. |
| `simulation` | The demo printer, which saves the labels as PNG files in `simulated_labels` (the newest 100) instead of printing them. Its model and roll are chosen in the Settings of the label designer, else it is `PRINTER_MODEL` or the model listed with it in `PRINTERS`. |

The [installation](../README.md#get-started) gives the container all of USB, the network and Bluetooth, so that it finds printers by itself, also a Niimbot B1, a Nelko P21, a PUQU Q00, a Reekon P1 Tagger, a cat printer, a Phomemo printer that names its model or a Supvan printer nearby on Bluetooth and, when the label designer looks for printers, a Brother PT-P710BT, PT-P910BT, PT-D460BT or PT-D610BT on Bluetooth, and an Epson TM-P20, TM-P20II, TM-P60II, TM-P80, TM-P80II, TM-m10, TM-m30, TM-m30II, TM-m30III or TM-m50 on Bluetooth by the name it has at first, which prints once paired with the computer. Other Bluetooth printers are set up by their `bt://` address, paired with the computer first where they need it. `/dev/usb` holds the printers as `/dev/usb/lp<N>`, `/dev/bus/usb` the USB devices that `usb://<vendor>:<product>` printers are reached through. A printer gets a new device there each time it is plugged in or switched on, so the folder is mounted rather than single devices given. Without `privileged`, the container may use them with `device_cgroup_rules: ['c 189:* rmw']` next to the volume.

To give it a single printer instead, map that one and name it:

``` yaml
services:
  labelburg:
    image: ghcr.io/dl6er/labelburg:latest
    container_name: labelburg
    restart: always
    ports:
      - "8013:8013"
    devices:
      - "/dev/usb/lp0:/dev/usb/lp0"
    volumes:
      - ./labels:/app/labels
    environment:
      - PRINTER_MODEL=QL-800
      - PRINTER_PRINTER=file:///dev/usb/lp0
```

Address each printer in one way only (e.g. always `file:///dev/usb/lp0`). Two addresses of the same printer are not recognized as one, and their jobs could get in each other's way.

A DYMO LabelWriter 550, 550 Turbo or 5XL is found on USB by its device ID or product ID, the 550 Turbo and 5XL on the network where they announce themselves; a LabelWriter Wireless by its device ID on USB. On Wi-Fi, and where the search does not find a 550 Turbo or 5XL, name it in `PRINTERS`, e.g., `DYMO/LabelWriter-Wireless=tcp://<IP address>`: the Settings do not add a DYMO by its address, which may be a computer that shares one. The 550 series prints on genuine DYMO rolls only, which it knows by their chip, and tells when it refuses a roll. Each label of a job is printed once the printer answered for the label before it, as it requires.

A DYMO LabelManager PnP, 280, 420P or PC II is found on USB by the product IDs [labelle](https://github.com/labelle-org/labelle) lists, e.g. `usb://0x0922:0x1002` for a PnP, also as `/dev/usb/lp<N>`. One that shows a USB drive and a HID interface instead of a printer interface, as a PnP that is not switched to printing does (`0x1001`), is printed on over the HID interface, as labelle does, and the drive is left alone; one that shows the USB drive only is refused, `usb_modeswitch` switches it on Linux. The tape is set by hand in the Settings: 6, 9 or 12 mm, on a 420P also 19 mm, on a PC II 9, 12 or 24 mm. Only the PnP is known to tell whether a cassette is in. On a 280 or 420P, set the same tape on the printer, it leaves out what lies beyond the tape set there. Each label is followed by 16 mm of tape and cut off with the cutter of the printer, which leaves 8 mm blank at both ends.

A DYMO LabelWriter 450 Duo is two printers on USB, e.g. `/dev/usb/lp0` for its labels and `/dev/usb/lp1` for its tapes, and each is found by the name it tells. In Docker, pass both devices to the container. The tape side is printed on as `/dev/usb/lp<N>` only: `usb://0x0922:0x0023` is the label side. Set the tape by hand in the Settings: 6, 9, 12, 19 or 24 mm. The printer cuts the tape itself and leaves 8.6 mm blank at both ends of a label.

A Supvan printer, also sold as Katasymbol, is found nearby on Bluetooth LE by the name it advertises, e.g. `T0117A2410211517` for a T50M Pro, and needs no pairing there. A T50, T80 or E10 also prints over classic Bluetooth once paired, where its address names a channel, e.g. `bt://<MAC>/1`; a T50 or T80 also on USB, e.g. `usb://0x1820:0x2073`, found by its product ID. The size of the labels is read from the tag of the roll. A roll without a tag prints on a T50 or T80 on USB: it is told the label size chosen, as Supvan's desktop editor does, a roll with its tag is never written over; on Bluetooth such a roll is refused. The E16, T16 and A16 speak another protocol and are refused.

## Network printers

Network printers are found when they announce themselves like for Bonjour, which in Docker needs `network_mode: host`, or by a known MAC address prefix in the ARP table. Add others in the Settings of the label designer, or with `tcp://<IP address>` in `PRINTER_PRINTER` or `PRINTERS`, and please open an issue. Network printers report their model, the loaded labels and errors over SNMP (UDP port 161) like to Brother's apps, with the same status as over USB, or else over IPP (port 631), which e.g. on the QL-810W names neither the cause of every error nor endless rolls. Jobs are not sent while a printer reports an error, and an error after a job is shown like for USB printers. Printers that answer neither only take print jobs on port 9100 and report nothing. A TSC printer added in the Settings is also known by its SNMP system description. A Niimbot K3W on the network answers neither: it is set up as `tcp://<IP address>` in `PRINTER_PRINTER` with `PRINTER_MODEL` `Niimbot/K3_W`, or as `Niimbot/K3_W=tcp://<IP address>` in `PRINTERS`.

A network printer no driver prints on, but that takes print jobs over IPP, is added in the Settings as "Other printer" at `ipp://<host>/ipp/print`, and nothing is sent to its port 9100. An `ipp://`, `ipps://` or `cups://` address given there is always taken as one. It prints the common die-cut labels as the Zebra driver does and DYMO's, made at the resolution the printer reports, 203 or 300 dpi (300 where it reports none), and sent as PWG raster in gray (or of black dots only) where it takes that at this resolution, else as PNG or PDF, which it scales to its own. The labels loaded are known only where the printer reports them (`media-col-ready`, as LPrint does), inch sizes as the nearest of these within 1 mm; the job is sent for the loaded media of the same size, without margins and not scaled. Cutting is as set up on the printer, Labelburg cannot choose it. Errors are those of `printer-state-reasons`, and a job ends as its `job-state` tells. The time a job still takes is a rough guess, and there is no calibration.

An office printer, one that tells A4 or US Letter paper over IPP and no labels, is added as "Office printer" (`Other/Office`), also at an `ipp://` address. It prints sheets of labels, `sheet-<product>`, e.g. `sheet-l7160`, A4 ones first, as their makers lay them out (`app/labeldesigner/drivers/ipp/catalog.py`), and `sheet-a4`, a whole A4 page. Each sheet is a page in gray at 300 dpi, sent as PWG raster, to a printer of 600 dpi only scaled dot by dot, else as PNG or PDF; the page is asked for by `media-col` where the printer takes it, else by its name (`iso_a4_210x297mm`, `na_letter_8.5x11in`), not scaled, on one side and without margins where the printer allows that, else with its smallest ones. A page the printer names no paper for is not sent. A print starts at any label of a sheet (`sheet_start`), and where it ends on a sheet partly used is kept for the printer and the sheet (`continue_at` of the printer settings), which `sheet_start=next` goes on at, worked out when the job prints, after the jobs queued before it; `printer_status` counts those in. The label designer asks before it prints on such a sheet. Plain paper (`cut_lines`) gets thin gray lines around the labels to cut along, dotted on a printer of black dots only. A test sheet lines up the labels: the numbers read where its scales cross the cuts move them, in steps of 0.25 mm and by at most 5 mm. One whole sheet may be more labels than `PRINT_MAX_COUNT`.

## Fonts

The label designer offers all `.ttf` and `.otf` fonts it finds in the system font folders when it starts. The image comes with DejaVu, Droid, FreeFont, Liberation, Noto and Inconsolata. To add a font, add it in the Settings under Fonts: it is kept in `.fonts` in the folder of the labels and can be used at once. For many fonts, mount a folder with them, e.g. `./fonts:/usr/local/share/fonts/custom:ro`, and restart the container. A saved label whose font is not installed is shown and printed with the default font, and the preview says so. Characters a font has no glyph for, e.g. emoji, are drawn with the first of DejaVu Sans, Noto Sans Symbols 2, Noto Sans Symbols, Noto Sans Math, FreeSerif and the black and white Noto Emoji of Labelburg that has them. To offer only a few fonts, put them (or links to them) into a folder, set `FONT_FOLDER` to it and `SYSTEM_FONTS=false`, and set the default font in `instance/application.py` to one of them.

## Image tags

| Tag | Contains | Changes |
|---|---|---|
| `latest` | the newest release | with every release |
| `1` | the newest `1.x` release | with every release of the `1` series |
| `1.0` | the newest `1.0.x` release | with every release of the `1.0` series |
| `1.0.1` | exactly this release | never |
| `dev` | the current state of `master` | with every change and every night |

`latest` is the right choice for most installations. `dev` gets new features and fixes first, e.g. to test a fix from an issue before it is released, but it may also break things. Pre-releases (e.g. `1.1.0-rc.1`) only get their exact tag. All releases are listed on the [releases page](https://github.com/DL6ER/labelburg/releases). Every tag is also pushed as `ghcr.io/dl6er/brother-ql-web`, the name of the images until v3.0.0, so existing installations keep getting updates.
