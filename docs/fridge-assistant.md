# Fridge Assistant

[Fridge Assistant](https://github.com/MaxGramser/fridge_assistant) keeps track of what is in the fridge and freezer in Home Assistant, and prints a sticker for each item with its name, a barcode, the day it was stored and the day to eat it by. Labelburg takes the place of its label printer add-on: Fridge Assistant draws the sticker for the label in your printer, and Labelburg prints it.

## Fridge Assistant's settings

In Home Assistant, open Settings, "Devices & services", Fridge Assistant and "Configure". Turn on "Enable label printer" and set "Label Printer add-on URL" to the address of Labelburg:

```
http://<host>:8013/labeldesigner/api/fridge-assistant
```

A name for `<host>` outside the home network, e.g., `labels.example.com`, has to be listed in [`HOSTS`](setup.md#host-names) of Labelburg. With [`LABELBURG_PASSWORD`](setup.md#password) set, it goes into the address, `http://labelburg:<password>@<host>:8013/labeldesigner/api/fridge-assistant`, which Fridge Assistant sends by HTTP Basic.

## The printer

Fridge Assistant prints on the printer the label designer starts with: the first one of `PRINTERS`, the one of `PRINTER_PRINTER`, or the first one found. It draws its sticker for the label in that printer, as tall as its own 54 x 101 mm sticker in proportion on endless tape. Labels are printed in the quality set in the printer settings, cut and leaving the printer as set there.

The `printer` of its `fridge_assistant.print_sticker` action picks another one, named as `/labeldesigner/api/fridge-assistant/printers` lists them. Printing is answered once the sticker is accepted into the queue of the printer, not when it is printed; the outcome can be read at `GET /labeldesigner/api/queue/<id>`, see the [API](api.md).

## Trying it

Without Fridge Assistant, ask for the printers as it does, and print a picture:

```bash
curl http://localhost:8013/labeldesigner/api/fridge-assistant/printers
curl -X POST http://localhost:8013/labeldesigner/api/fridge-assistant/print -F file=@sticker.png -F copies=1
```
