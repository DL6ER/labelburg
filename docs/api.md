# API

Print and manage labels from your own programs.

Everything the label designer does is also available as a REST API. It is described in OpenAPI format in [`app/labeldesigner/openapi.json`](../app/labeldesigner/openapi.json), which a running server also serves at `/labeldesigner/api/openapi.json` for tools like Swagger UI, Postman or code generators.

```bash
# Print a text label (lines of text as JSON, without "font" the font of new labels is used)
curl -X POST http://localhost:8013/labeldesigner/api/print \
  -F label_size=62 -F 'text=[{"text": "Hello", "size": "70"}]'

# Print the first page of a PDF on a 103 x 164 mm label
curl -X POST http://localhost:8013/labeldesigner/api/print \
  -F label_size=103x164 -F model=QL-1100 -F print_type=image -F image=@label.pdf

# Generate the label image without printing
curl -X POST http://localhost:8013/labeldesigner/api/preview \
  -F 'text=[{"text": "Hello", "size": "70"}]' -o label.png

# Print a label for each line of plants.txt, e.g. "Basil x 20" 20 times
curl -X POST http://localhost:8013/labeldesigner/api/print \
  -F 'text=[{"text": "{{blank:Plant}}", "size": "70"}]' -F 'list=<plants.txt'

# Print 5 labels on an A4 sheet of Avery L7160 in an office printer, from its 7th label on
curl -X POST http://localhost:8013/labeldesigner/api/print \
  -F printer=ipp://192.168.1.90/ipp/print -F model=Other/Office -F label_size=sheet-l7160 \
  -F sheet_start=7 -F print_count=5 -F 'text=[{"text": "Hello", "size": "70"}]'

# Status of the printers
curl http://localhost:8013/labeldesigner/api/printer_status

# Print images with the webhook (needs WEBHOOK_PASSWORD)
curl -X POST http://localhost:8013/labeldesigner/api/webhook/print \
  -H "Authorization: Bearer $WEBHOOK_PASSWORD" -F label_size=62 -F images=@label.png
```

- A request selects a printer with the `printer` parameter: the configured printer, `simulation`, or a printer given as in [Printer addresses](setup.md#printer-addresses). A network printer that is neither configured, added in the Settings nor found by the search prints only at an address `ADD_PRINTERS` allows.
- Every print request is answered at once with `{"success": true, "queued": true, "job": ..., "state": ..., "labels": ..., "title": ...}`: the label is accepted into the queue of its printer, which prints the jobs in turn. `labels` is the number of labels of the job, which `{{total}}` shows, not its pages on a roll with several labels to a page. `title` is the name the queue and the printed labels show for it: the `title` of the request, else its first line as printed, its code or the name of its picture. A job on a sheet of several labels also tells `continue_at`, the label of its sheet the next print goes on at after it, as the printer status does. A queue holds at most 20 waiting jobs per printer, each with up to the usual number of labels; a full one, or one whose waiting jobs hold many large images, answers that the printer is busy. A job the printer does not print, e.g. with the tape used up, holds the jobs behind it until someone presses Continue in the label designer or sends `POST /labeldesigner/api/queue/continue` with `printer`. `GET /labeldesigner/api/queue?printer=<path or name>` lists the queue, `GET /labeldesigner/api/queue/<id>` tells the outcome of a job (`waiting`, `printing`, `printed`, `failed` or `removed`, with the reason), and `POST /labeldesigner/api/queue/<id>/remove` removes a waiting one. The queue is kept in `.print-queue` in the folder of the labels: jobs waiting when the server stops print when it starts again, with their ids and the archive serial numbers they took. The job that printed in that moment is not printed again, its outcome is `unknown`. Where the disk has no room for a job it prints from memory and is lost on a restart.
- The labels printed are kept in `.print-history` in the folder of the labels, the entries of the last year, at most 1000; the images of the oldest go beyond 200 MB. `GET /labeldesigner/api/history` lists them newest first, `limit` of them (60, at most 200), those printed before the entry `before` names for the next ones; `GET /labeldesigner/api/history/<id>/preview.png` is the picture of one, `GET /labeldesigner/api/history/<id>/label` opens one made here as a saved label is loaded, `POST /labeldesigner/api/history/<id>/print` prints one again on the `printer` of the request, with the date it printed and the same archive serial numbers, or with `as_before=0` with today's date and new numbers, `print_count` copies and the values of `blanks` in place of those printed, and `POST /labeldesigner/api/history/clear` removes them all. The files are readable by the server only, but everyone who reaches the label designer sees the list. The label setting `history=0` removes those kept and keeps none.
- `POST /labeldesigner/api/feed` with `printer` feeds and cuts the paper of a Brother QL or P-touch printer or an ESC/POS printer, e.g., to cut off the last label of a job printed without a cut or chain printed, and feeds one label on a ZPL printer. It waits in the queue like a label; `feed` of the printer in `printer_status` tells what it does with the tape in it.
- Labels are printed on the tape in the printer, as in the label designer: a label made for another tape is placed on it.
- `printer_status` lists label printers the search found but cannot print on in `unknown`, each with a report for the form for new printers on GitHub. Printers on USB are only asked for their device ID and serial number, as by the search for printers, nothing else is sent to them, and the report names no serial numbers, addresses or paths, see [New printers](new-printer.md).
- The printer settings of the label designer (the label size set by hand, cutting, which end of the labels leaves first, how the printer finds its labels, the roll of a printer of two, label sheets or plain paper of an office printer, whether a cutter is attached and quality) are kept on the server in `.printers.json` in the folder of the labels, the same for every browser; `/labeldesigner/api/settings` reads and changes them, `printer_status` tells them with each printer, and print requests and previews of the API take what they leave out from them. A label size left out is that of the tape the printer reports, else the label size set by hand, else `LABEL_DEFAULT_SIZE`. How a ZPL or TSPL printer finds its labels, `sensing` (`gap`, `mark` for black marks or `endless` for a continuous roll), goes with each label, on ZPL as `^MNY`, `^MNM` or `^MNN`, on TSPL as `GAP 3 mm,0 mm`, `BLINE 3 mm,0 mm` or `GAP 0,0`; while it is not set nothing is sent, the printer then finds them as last told or as set up on the printer. Printers of the other drivers find their labels by themselves and refuse it. `printer_status` names the roll as set (`roll` of `tape`, and `media_type`), and on a continuous roll the printer measures no labels: the label size is the one set by hand, else that of the label. A DYMO LabelWriter 450 Twin Turbo prints on the roll `side` names (`left` or `right`, `ESC q` with each job), the left one while it is not set; printers of one roll refuse it. A Brother TD-2300D or TD-4D printer cuts only where `cutter` is `1`, its cutter unit attached, and a label on a continuous roll then is at least 20 mm long; not set, its labels are torn off. Other printers refuse it.
- `GET /labeldesigner/api/problem_report` tells the version and each printer with its model, connection and labels in plain words, and the bug form on GitHub with them filled in, which "Report a problem" in the Settings under About opens. It names no addresses, host names, serial numbers, names of printers, files or label texts, and the server sends it nowhere.
- The label settings (how dates are written and in which language, the order of copies of several files, the font of new labels and whether printed labels are kept) are kept in the same file; `/labeldesigner/api/settings/labels` reads and changes them. Requests that leave out `collate`, lines without a font and date blanks without a format take them from there, else the order as sets, the default font and `%Y-%m-%d`. `date_language` (see [Labels in your language](languages.md)) writes the names of months and weekdays (`%a`, `%A`, `%b` or `%h`, `%B`, in capitals with `^` or `#`) of all dates in its language as [CLDR](https://cldr.unicode.org/) has them, else they are English: a month as in a date where the format has the day of the month, e.g., `22 listopada 2026` in Polish, else on its own, `listopad 2026`. A name with a width (`%10B`) or the `E` or `O` modifier, and `%c`, `%x` and `%p`, stay as `strftime()` writes them, in English.
- Requests that print, save or delete labels must be `POST` requests and are refused when a browser sends them from another website, so that a malicious page cannot use your printer. Scripts and `curl` are not affected.
- Text lines may have up to 10000 characters (100000 per label) after the templates are filled in, barcodes up to 1000. Labels and images may have up to 64 million pixels, enough for a 62 mm wide label of about 2 m at 600 dpi. Of PDFs the first page is printed, or the pages `pdf_pages` selects (e.g., `1-3, 5` or `all`), each as a label of its own. Several `image` fields in a print request are printed one after the other. Blanks are filled in from `blanks`, e.g., `{"Room": "Garage"}`, also in saved labels printed by name, or else with their default. A saved label printed by name also takes fields of the request named like its blanks, which is how [Grocy](grocy.md) prints its labels. `list` prints a label for each of its lines, also of a saved label printed by name, a line ending in a count after a word without digits, e.g., `Basil x 20`, that many, while `M3 x 10` prints once, as written. The cells of a line, split at tabs and quoted as a spreadsheet copies them, fill the blanks in order, a label without blanks takes them as its lines of text, and an empty cell leaves its blank as it is. `print_count` copies print each line as often, `{{counter}}` counts all labels of the list, and the preview shows its first line. The `name` of a saved label is the one it is saved under in the label designer, e.g., `Frozen on`, or its file name, with or without `.json`.

## Password

With [`LABELBURG_PASSWORD`](setup.md#password) set, every request sends it, as `Authorization: Bearer <password>` or by HTTP Basic with any user name. A request without it is answered with 401, `WWW-Authenticate: Bearer` and `{"success": false, "message": "Wrong or missing password"}`. After five wrong passwords from one address within a minute, it is refused for a minute with 429 and `"Too many tries. Try again in a minute."`, also with the right one; a signed-in browser goes on. The webhook takes `WEBHOOK_PASSWORD` instead, the [MCP endpoint](mcp.md#token) `MCP_TOKEN` where it is set.

```bash
curl -H "Authorization: Bearer $LABELBURG_PASSWORD" http://localhost:8013/labeldesigner/api/printer_status
curl -u "labelburg:$LABELBURG_PASSWORD" http://localhost:8013/labeldesigner/api/printer_status
```

Programs that take no header send it in the address, which they send by HTTP Basic, e.g., `http://labelburg:<password>@<host>:8013/labeldesigner/api/...`. Characters like `@`, `:` or `/` in the password are written there as `%40`, `%3A` and `%2F`.
