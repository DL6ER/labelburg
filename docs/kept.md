# Kept

[Kept](https://keptinventory.info) keeps track of your things, boxes and places, and gives each a label with a short ID and a QR code that leads back to it. Its label webhook sends the label to Labelburg, which prints it with a saved label of yours.

## The label

Make a label in the label designer and save it, e.g., as `Kept`. These blanks take what Kept sends:

| Blank | Content |
|---|---|
| `[name]` | The name of the thing, box or place. |
| `[short_code]` | Its short ID, e.g., `K7D2QX`. |
| `[label_url]` | What the QR code opens in Kept, as the content of a QR code. |
| `[path]` | Where it is, e.g., `Home / Garage / Shelf 2`. |
| `[location.name]` | The name of the location. |

A name with dots takes a value inside one of the objects Kept sends, e.g., `[details.brand]` or `[details.model]` of a thing. Kept's "Print" asks for the number of copies, Labelburg prints that many. The label is printed on the tape in the printer, as in the label designer: one saved for another tape is placed on it.

## Kept's settings

In Kept, open the settings of the location, "Label webhook", and set it up with the name the label is saved under:

| Field | Value |
|---|---|
| Webhook address | `http://<host>:8013/labeldesigner/api/kept/Kept` |
| Header name | `Authorization`, only with `LABELBURG_PASSWORD` |
| Secret | `Bearer <password>`, only with `LABELBURG_PASSWORD` |

Kept sends to an address in the home network only once an admin turns on "Allow private addresses" in Kept's Admin settings. A name for `<host>` outside the home network, e.g., `labels.example.com`, has to be listed in [`HOSTS`](setup.md#host-names) of Labelburg. The labels are printed on the configured printer; `?printer=...` at the end of the address picks another one, see the [API](api.md).

"Test webhook" checks the label as it would print and prints nothing. Kept's answer means the label was accepted into the queue of the printer, not that it is printed yet; the outcome can be read at `GET /labeldesigner/api/queue/<id>`, see the [API](api.md).

## Trying it

Without Kept, send what it sends:

```bash
curl -X POST http://localhost:8013/labeldesigner/api/kept/Kept \
  -H 'Content-Type: application/json' \
  -d '{"name": "Cordless drill", "short_code": "K7D2QX", "label_url": "https://kept.example/l/K7D2QX", "path": ["Home", "Garage"], "copies": 1}'
```

With [`LABELBURG_PASSWORD`](setup.md#password) set, the request also sends `-H "Authorization: Bearer $LABELBURG_PASSWORD"`.
