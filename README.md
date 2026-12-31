# Labelburg

Design and print labels 100% offline. You design them in your browser, on a computer or a phone, and print them on your label printer. Set Labelburg up once on a computer that is always on, e.g., a Raspberry Pi or a home server, and everyone at home or in the office can use it.

![Typing a label and printing it](./screenshots/flow.gif)

**Try it without a printer:** choose any printer below for the demo printer in the Settings and see how your labels come out before you buy one.

<!-- not on the website -->
Free and open source, forever: no cloud, no account, no subscription, no paid version and no app of the printer's maker. Your labels stay on your computer, also through updates.

## Get started

Labelburg runs in [Docker](https://docs.docker.com/get-started/get-docker/) on Linux, e.g., a Raspberry Pi with a 64-bit system, a home server or a NAS. The printer is plugged into that computer, on the same network or nearby on Bluetooth.

Install Docker on the computer, make a folder, e.g., `labelburg`, and save this in it as `docker-compose.yml`:

``` yaml
services:
  labelburg:
    image: ghcr.io/dl6er/labelburg:latest
    container_name: labelburg
    restart: always
    privileged: true
    network_mode: host
    volumes:
      - /dev/usb:/dev/usb
      - /dev/bus/usb:/dev/bus/usb
      - ./labels:/app/labels
    environment:
      - TZ=Europe/Berlin  # your time zone, for dates on labels
```

Switch the printer on and start Labelburg in that folder with `docker compose up -d`. Then open `http://<computer>:8013` in a browser, e.g., `http://192.168.1.10:8013`.

Your labels are saved in the folder `labels`. To update, run `docker compose pull && docker compose up -d`. To report a problem, click "Report a problem" in the Settings under About.

## Printers

| Maker | Printers |
|---|---|
| Brother | QL-500, QL-550, QL-560, QL-570, QL-580N, QL-600, QL-650TD, QL-700, QL-710W, QL-720NW, QL-800, QL-810W, QL-820NWB, QL-1050, QL-1060N, QL-1100, QL-1110NWB, QL-1115NWB |
| Brother | PT-D410, PT-D460BT, PT-D610BT, PT-E310BT, PT-E550W, PT-E560BT, PT-P700, PT-P710BT, PT-P750W, PT-P900, PT-P900W, PT-P910BT, PT-P950NW |
| Brother | TD-2020, TD-2120N, TD-2125N, TD-2125NWB, TD-2130N, TD-2135N, TD-2135NWB, TD-2310D, TD-2320D, TD-2320DSA, TD-2350D, TD-2350DSA, TD-4210D, TD-4215D, TD-4410D, TD-4415D, TD-4420DN, TD-4425DN, TD-4455DNWB, TD-4520DN, TD-4525DN, TD-4550DNWB, TD-4555DNWB |
| Brother | VC-500W in full color, photos in their own colors |
| Cat printer | GB01, GB02, GB03, GT01, MX05, MX06, MX08, MX09, MX10, MX11, PD01, YT01 |
| DYMO | LabelWriter 450, 450 Turbo, 450 Twin Turbo, 450 Duo (label side), 4XL, SE450 |
| DYMO | LabelWriter 550, 550 Turbo, 5XL, Wireless |
| DYMO | LabelManager PnP, 280, 420P, PC II, LabelWriter 450 Duo (tape side) |
| Epson and others | ESC/POS receipt printers, e.g., TM-T20II, TM-T20III, TM-P20, TM-P20II, TM-P60II, TM-P80, TM-P80II, TM-m10, TM-m30, TM-m30II, TM-m30III, TM-m50 |
| Nelko | P21 |
| Niimbot | B1, B1 Pro, B18, B21, B21 C2B, B21 L2B, B21 Pro, B21S, B21S C2B, B3S, B3S_P, B4, D11, D11-H, D11S, D101, D110, D110_M, H1S, K3, K3W, M2-H, M3, N1 |
| Phomemo | D30, D35, M02, M02 Pro, M110, M120, M220, M421, Q30, T02 |
| PUQU | Q00, Q1, AQ20, Reekon P1 Tagger (P1L) |
| Supvan (Katasymbol) | T50M, T50M Plus, T50M Pro, T50 Pro, T50 Plus, T50 Max, T50A, T50S, T50i, A50 Pro, T80M, T80M Pro, T80 Pro, T80S, T80 Max, A80 Pro, E10, E11, E12, T1, T10, T10 Plus, T10 Pro, T11, T12, A10 Plus, A10 Pro |
| TSC and others | TSPL label printers, e.g., Rollo X1038, Marklife X4, Phomemo PM-241-BT, VEVOR Y428BT |
| Zebra and others | ZPL label printers, e.g., GK420t, Datamax E-4204B, 4BARCODE 4B-2054A (Arkscan 2054A), HP KE103 |
| Other printer | Label printers in CUPS, LPrint or AirPrint |
| Office printer | Office printers in CUPS or AirPrint, for A4 or US Letter sheets of labels |

Their labels and connections: [Printers](docs/printers.md).

## What it does

- **Text, codes and pictures:** any font, QR codes and barcodes, photos and PDFs, 7400 icons and emoji.
- **Filled in when printing:** a name to type in, counters like "Box 1 of 6", today's date or a best-before date [in your language](docs/languages.md).
- **Ready-made labels:** about 790 in English and German, e.g., addresses, safety signs, name badges, pictures for kids and Christmas.
- **Printing:** copies, "Print a list" for one label per line, cutting, a print queue, and every label printed can be printed again.
- **Everywhere:** on phones too, installed like an app, in dark mode.
- **Several printers:** on USB, the network or Bluetooth, most found by themselves, the others added in the Settings.
- **[Scan to print](docs/scan.md):** a barcode scanner or the camera prints a label for each code.
- **Other programs:** [Grocy](docs/grocy.md), [Homebox](docs/homebox.md), [Kept](docs/kept.md), [Part-DB](docs/part-db.md), [Bambuddy](docs/bambuddy.md), [Fridge Assistant](docs/fridge-assistant.md), [Home Assistant](docs/home-assistant.md), [Paperless-ngx](docs/paperless.md) and [AI assistants](docs/mcp.md) print through Labelburg.

All features in detail, with screenshots: [Features](docs/features.md).

## More

- [Setup](docs/setup.md): settings, printer addresses, network printers, host names, fonts and image tags
- [API](docs/api.md): print from your own programs
- [USB printer on another device](docs/usbip.md) and [reverse proxy](docs/reverse-proxy.md)
- [Development](docs/development.md): tests and building the image

## Credits and license

Labelburg, called brother_ql_web until v3.0.0, is a fork of [`pklaus/brother_ql_web`](https://github.com/pklaus/brother_ql_web) and carries the printer code of [`pklaus/brother_ql`](https://github.com/pklaus/brother_ql). It is published under the GPLv3, see [LICENSE](./LICENSE). Names of products and companies mentioned here are trademarks of their owners. Labelburg is not affiliated with any of them. The projects it builds on and the licenses of its parts: [Credits](docs/credits.md).
