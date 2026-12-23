# Features

What the label designer does, in detail.

- **Text:** font, size, alignment, line and letter spacing for each line, capitals, inverted text, checkboxes for to-do lists, red text on black/red labels and any color on the VC-500W. Long lines wrap, and the text can shrink to fit the label or grow as large as fits, at the top, in the middle or at the bottom of die-cut labels. Emoji and symbols, e.g., check marks, stars and arrows, can be typed right into the text. Arabic, Hebrew and other right-to-left text runs from right to left, each line in the direction of its first letter. Fonts of your own are added in the Settings under Fonts, as TTF or OTF files, and can be used at once.
- **Codes:** QR, DataMatrix, Micro QR, Aztec and PDF417 codes, a long, flat QR code for narrow tape, and barcodes like EAN, UPC, Code 128, Code 39, ITF, GS1-128 and ISBN, alone or with text. Labelburg tells you when a code may be too small to scan.
- **Pictures:** photos, drawings and PDFs, dropped, chosen or pasted, several at once, alone or with text and a code, the text beside the picture or in it, with an outline or a glow so that it stands out. Labelburg fits, crops and turns them and makes them black and white (or black and red) for the printer, and on the VC-500W it prints photos in their own colors and can make faint drawings stronger.
- **Filled in when printing:** blanks Labelburg asks for when you print, e.g., a name or a choice from a list, numbers that count up from label to label, e.g., "Box 1 of 6", and today's date or a date some days ahead, e.g., "best before", with months and weekdays [in your language](languages.md).
- **Print a list:** a label for each line, e.g., plant tags for 20 plant names. Choose "Print a list" at the arrow beside Print and type or paste one name per line, "Basil x 20" prints 20 of one, while a size like "M3 x 10" stays part of the name. Lines pasted from a spreadsheet fill the blanks of the label in order, one cell each, an empty cell leaves its blank as filled in; a label without blanks takes the line as its text. A list prints up to 100 labels at once, more where `PRINT_MAX_COUNT` in the [Settings](setup.md#settings) allows them.
- **Icons:** 7400 icons, e.g., a light bulb, and symbols of screws, nuts, washers and electronic parts for workshop bins, next to the text, found by name.
- **Labels:** save your labels, group them by tags and print them again, pass them on as files, or start from one of about 790 ready-made labels in English and German, e.g., addresses, safety signs, hazard labels, name badges, price tags, pictures for kids and Christmas.
- **Printing:** copies, cut after every label, only after the last one or not at all, half cuts and chain printing on P-touch printers, labels of a fixed length, borders, round labels, flags that fold around a cable, mirrored for clear tape behind glass, which end of a label comes out first, a sharper slow mode and a faster one. While a job prints, Labelburg shows how long it still takes. Labels sent while the printer is busy wait in a queue shown at the print message, also when Labelburg restarts, and waiting ones can be removed. Every label printed, from any browser or program, can be printed again from the list of printed labels. A last label left in the printer, e.g., after printing without a cut, comes out with "Feed and cut" at the printer in the Settings. Labels that come out off to one side on a Niimbot B1 are lined up with a calibration label: choose "Calibrate printer" at the printer in the Settings. Labelburg stays connected to a printer on Bluetooth while a label designer is open in front, and finds it again by itself once it is switched back on. A printer set to save energy, at the printer in the Settings, is connected only to print or to look for printers.
- **Easy to use:** a preview that shows the label as it will come out, templates that show the text you type in them, search, undo and dark mode. It works on phones and can be installed like an app, which on Android also takes pictures, PDFs and links from the share menu.
- **Several printers:** use several printers at once, each with a name of your choice and the same settings in every browser, or try everything without a printer on the demo printer, as any printer Labelburg supports.
- **Password:** an optional password for a shared network, see [Setup](setup.md#password).
- **Print link:** a saved label has a link to a small page of its own with its preview, its blanks and one Print button, e.g., for the home screen of a phone or an NFC tag. Choose the label under Templates, then "Use from anywhere". Opening the link never prints, and `?Box=3` at its end fills in the blank "Box".
- **Scan to print:** hold a code under a barcode scanner or the camera and its label prints, see [Scan to print](scan.md).
- **Other programs:** e.g., [Grocy](grocy.md), [Homebox](homebox.md), [Part-DB](part-db.md) and [Bambuddy](bambuddy.md) can print their labels through Labelburg, [Home Assistant](home-assistant.md) prints yours from a button, an NFC tag or by voice, labels with the next archive serial number for [Paperless-ngx](paperless.md) stick on your paper documents, and [AI assistants](mcp.md) can find, fill in and print your labels for you.

## More about the label designer

Besides blanks, counters and dates, labels can insert the number of labels printed together (`{{total}}`, e.g., `Box {{counter}} of {{total}}` for Box 1 of 6 to Box 6 of 6), archive serial numbers for [Paperless-ngx](paperless.md) (`{{asn}}`), UUIDs, random strings and the environment variables listed in `LABEL_TEMPLATE_ENV_VARS`, in the text and in codes. Icons are inserted as `{{mdi:<name>}}`, e.g. `{{mdi:lightbulb}}`, with the names of the [Material Design Icons](https://pictogrammers.com/library/mdi/), fasteners as `{{fastener:<name>}}`, e.g. `{{fastener:head-torx}}`, and electronic components as `{{electronic:<name>}}`, e.g. `{{electronic:resistor-iec-standard}}`. In the label designer, `[` offers them all, and "What the variables do" explains them.

A counter of a saved label can continue from its last print: switch on "Continue from the last print" in the counter's settings, or write `{{counter:001:1:continue}}`. Every print of the saved label goes on from there, from the label designer, the API, a scan, MCP or Homebox, and the next number can be set in the same place. A print takes its numbers before it prints, like `{{asn}}`, so a print that fails at the printer, or is removed from the queue while it waits, has used them up, one refused before it is queued gives them back. Homebox takes the number when it prints, so two labels it asks for before either prints show the same number. A label that is not saved counts from its start each time.

Images can be PNG, JPG, WEBP, AVIF, GIF, TIFF, BMP and many more formats. A PDF gives one label per page if you like.

The browser offers to install the label designer as an app only over HTTPS, e.g., behind a [reverse proxy](reverse-proxy.md) that adds it.

## Screenshots

| Saved and ready-made labels | Image with text |
|---|---|
| ![Saved and ready-made labels](../screenshots/image2.png) | ![Image with text](../screenshots/image3.png) |
| **Barcodes** | **Your text in the templates, in dark mode** |
| ![Barcodes](../screenshots/image4.png) | ![Your text in the templates, in dark mode](../screenshots/image6.png) |
| **Blanks, filled in when printing** | **Printer settings** |
| ![Blanks, filled in when printing](../screenshots/image7.png) | ![Printer settings](../screenshots/image8.png) |
