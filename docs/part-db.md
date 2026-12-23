# Part-DB

[Part-DB](https://github.com/Part-DB/Part-DB-server) keeps track of electronic parts and where they are stored, and makes labels for parts, part lots and storage locations as PDF, with a QR code or barcode. Labelburg prints these PDFs on your label printer.

## In Part-DB

1. Make a label profile with the size of your labels, e.g., 62 mm wide and 29 mm high for 62 mm tape, and save it. Its number is in the address of the label dialog once it is selected, e.g., `/en/label/1/dialog` for profile `1`.
2. Give the user the permissions "Access API" and "Manage API tokens" under API, "Create labels", "Read profiles" and "Create profiles" under Labels, and "View" of the parts or storage locations to label. Then create an API token in the user settings under "API tokens".

For a single label without a script, download it in Part-DB's label dialog and open the PDF in the label designer.

## Printing

A script gets the label from Part-DB and passes it on to Labelburg:

```bash
curl -f -X POST http://<part-db>/api/labels/generate \
  -H "Authorization: Bearer $PARTDB_TOKEN" -H 'Content-Type: application/json' \
  -d '{"profileId": 1, "elementIds": "12"}' -o label.pdf &&
curl --fail-with-body -X POST http://<host>:8013/labeldesigner/api/print \
  -F print_type=image -F image=@label.pdf -F pdf_pages=all
```

`elementIds` is the ID of the part, part lot or storage location the profile is made for, or several, e.g., `12,14,20-25`, each on a label of its own. The QR code on the label opens the address the script reached Part-DB at, so use one your phone reaches as well, not `localhost`.

The label is placed on the tape in the printer; `-F printer=...` picks another printer, see the [API](api.md). A name for `<host>` outside the home network, e.g., `labels.example.com`, has to be listed in [`HOSTS`](setup.md#host-names) of Labelburg. With [`LABELBURG_PASSWORD`](setup.md#password) set, the second request also sends `-H "Authorization: Bearer $LABELBURG_PASSWORD"`.
