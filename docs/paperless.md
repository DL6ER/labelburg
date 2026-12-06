# Paperless-ngx

[Paperless-ngx](https://docs.paperless-ngx.com) keeps your scanned documents. It can number a paper document by a barcode stuck on it before it is scanned, its archive serial number (ASN), so that the paper can be found again from the scan. Labelburg prints these labels, each with the next free number.

## The label

Start from the demo label "Paperless ASN" in the office category: a QR code with `ASN00042` next to the number. Print as many as you need at once, each gets the next number. `[ASN]` in a line or a code is the number, `[ASN:5]` writes it with 5 digits.

Labelburg remembers the last number it printed. A label printed anew, e.g., from Templates or the editor, gets numbers of its own, so no number is stuck on two documents. A job the printer failed keeps its numbers too, as some of its labels may have come out. Gaps do no harm to Paperless.

A label that tore can be printed again with its own number: "Print again" in the list of printed labels, in the Settings or in Templates, asks whether it keeps its number or takes the next one. With its own numbers it prints only the first labels as they were printed, e.g., one of three copies, not more than before; else it says "Print all its labels again, or choose the next number." Labels still waiting when Labelburg restarts keep their numbers too.

## Paperless's settings

So that the numbers continue where those in Paperless end, give Labelburg the address of Paperless and an API token, which you find in Paperless under "My Profile":

```yaml
    environment:
      - PAPERLESS_URL=http://<host>:8000
      - PAPERLESS_TOKEN=<token>
```

Labelburg then asks Paperless for its next free number before it prints, and takes the higher of that and its own. Without these settings it counts on its own from 1. If Paperless cannot be reached, nothing is printed, as the next number is unknown.

Paperless reads the labels when barcodes and ASNs are turned on in its settings: `PAPERLESS_CONSUMER_ENABLE_BARCODES=true` and `PAPERLESS_CONSUMER_ENABLE_ASN_BARCODE=true`. It takes codes starting with `ASN`, the prefix `PAPERLESS_CONSUMER_ASN_BARCODE_PREFIX` sets.

## Trying it

Print three labels of the demo label:

```bash
curl -X POST 'http://localhost:8013/labeldesigner/api/demos/print?id=office/015-paperless-asn-17x54.json&print_count=3'
```

With [`LABELBURG_PASSWORD`](setup.md#password) set, `curl` needs `-u labelburg:<password>`. The next number not printed yet is kept in the file `.next_asn` in the folder of the labels.

## On a sheet of labels

Without a label printer, the numbers print on an A4 sheet of 189 labels of 25.4 x 10 mm, e.g. Avery L4731REV or Herma 10001, in an office printer. Add the printer in the Settings as "Office printer" and choose the sheet there. A whole sheet prints at once, and a print that leaves the sheet partly used is remembered: the next one goes on at the label after it.

```bash
curl -X POST 'http://localhost:8013/labeldesigner/api/demos/print?id=office/015-paperless-asn-17x54.json&printer=<name of the office printer>&print_count=189&sheet_start=next'
```
