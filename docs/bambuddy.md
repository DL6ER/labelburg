# Bambuddy

[Bambuddy](https://github.com/maziggy/bambuddy) manages Bambu Lab 3D printers and their filament spools, and makes spool labels with the brand, material, color and a QR code that opens the spool in Bambuddy. Bambuddy prints them on a Brother QL in the network by itself; Labelburg prints them on any of its printers.

## In Bambuddy

With sign-in turned on in Bambuddy, create an API key in its settings under "API Keys", with "Read Status" allowed. Without sign-in, no key is needed. Set the "External URL" in the settings under Network to the address your phone opens Bambuddy at, so that the QR codes lead there.

For a single label without a script, download it in Bambuddy and open it in the label designer.

## Printing

A script gets the labels from Bambuddy and passes them on to Labelburg:

```bash
curl -f -X POST http://<bambuddy>:8000/api/v1/inventory/labels \
  -H "X-API-Key: $BAMBUDDY_KEY" -H 'Content-Type: application/json' \
  -d '{"spool_ids": [12, 13], "template": "box_62x29", "monochrome": true}' -o spools.pdf &&
curl --fail-with-body -X POST http://<host>:8013/labeldesigner/api/print \
  -F print_type=image -F image=@spools.pdf -F pdf_pages=all
```

`spool_ids` are the numbers of the spools, e.g., `12` for the spool `#12`, each on a label of its own; for spools kept in Spoolman, the address is `/api/v1/spoolman/labels` with their Spoolman numbers. `box_62x29` fits 62 mm tape, and Bambuddy also has `box_40x30`, `ams_holder_74x33` and `ams_holder_75x55`. For endless tape of another width, `"template": "roll", "roll": {"tape": "29", "length_mm": 50}` draws labels of 50 mm on 29 mm tape; `tape` is `12`, `29`, `38`, `50`, `54` or `62`, `length_mm` 20 to 200. `monochrome` leaves out the color swatch, which a black and white printer prints as a gray block.

The labels are placed on the tape in the printer; `-F printer=...` picks another printer, see the [API](api.md). A name for `<host>` outside the home network, e.g., `labels.example.com`, has to be listed in [`HOSTS`](setup.md#host-names) of Labelburg. With [`LABELBURG_PASSWORD`](setup.md#password) set, the second request also sends `-H "Authorization: Bearer $LABELBURG_PASSWORD"`.
