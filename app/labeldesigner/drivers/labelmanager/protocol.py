"""The D1 tape commands of DYMO's LabelManager printers, as DYMO's
"LabelWriter 450 Series Printers Technical Reference Manual" (Rev. 10/09,
here "the reference") describes them for the tape side of the LabelWriter
Duo in its Appendix B, and as labelle (https://github.com/labelle-org/labelle,
src/labelle/lib/devices/dymo_labeler.py of commit 5e8f1e5d, Apache-2.0),
LPrint (lprint-dymo.c of commit 54f1c462, Apache-2.0) and thermal-label's
d1-core (https://github.com/thermal-label/d1-core, src/protocol.ts and
src/status.ts of commit 16126795, MIT) send them to a LabelManager: the tape
type, the pins skipped and the bytes of each row, each row after SYN, blank
rows that feed the print past the cutter, ESC E, which cuts on the Duo, and
ESC A for the status byte, which also paces a job."""

from .. import backends
from ..dymo import protocol as dymo_protocol
from ..dymo.protocol import Connection, NoAnswer, Printing, asked, never_answered, polled

ESC = b'\x1b'
NUL = b'\x00'
# NUL that LPrint sends before a job to clear the input (rstartjob)
SYNC = NUL * 23
# Heat for the tape type, 0 black on white or clear (the reference, p. 24),
# as labelle (_tape_color(0)) and LPrint send it for any tape
TAPE_TYPE = ESC + b'C' + bytes([0])
# Pins skipped, in bytes, before the data of each row (p. 23); always sent,
# a printer keeps the last one otherwise (thermal-label, protocol.ts)
DOT_TAB = ESC + b'B'
# Bytes of each row; at 0 each SYN feeds a blank row (p. 23)
BYTES_PER_LINE = ESC + b'D'
# A row of dots follows (p. 24)
SYN = b'\x16'
# Cut the tape with the automatic cutter (p. 25)
CUT = ESC + b'E'
# Get the status byte (p. 25)
STATUS = ESC + b'A'

# How long it may take to print the rows sent before an ESC A, in s: labelle
# waits a second for 64 rows (synwait=64, read() at PyUSB's default timeout)
PRINT_WAIT = 5
# Rows at most before the printer is asked again within a job, so that no
# write waits on it for long (labelle, dymo_labeler.py, _send_command)
ROWS_PER_ANSWER = 64

# Bits of the status byte (p. 25; thermal-label checked them on a PnP,
# status.ts): a cassette is in, the cutter is jammed, any other error, e.g.
# a stalled motor or jammed tape
CASSETTE = 0x40
CUTTER_JAM = 0x10
ERROR = 0x04
NO_TAPE_TEXT = 'No tape cassette is in the printer'
CUTTER_TEXT = 'The cutter is jammed, mind its blade as you free it'
ERROR_TEXT = 'The tape is stuck, open the printer and check the cassette'
# A printer that shows only the USB drive it is set up from, see connect()
USB_DRIVE_TEXT = 'The printer shows up as a USB drive only, switch it to printing first'
# The tape side of a Duo on usb://, which opens its label side
LABEL_SIDE_TEXT = "Add the Duo's tape side by its /dev/usb/lp address"
TEXTS = (NO_TAPE_TEXT, CUTTER_TEXT, ERROR_TEXT, USB_DRIVE_TEXT, LABEL_SIDE_TEXT)


class UsbDrive(OSError):
    """A printer that shows neither a printer nor a HID interface."""

    def __init__(self):
        super().__init__(USB_DRIVE_TEXT)


def label(rows: list[bytes], dot_tab: int, feed: int, cut: bool = False) -> list[bytes]:
    """One label as its parts: the tape type, the dot tab and the bytes of
    its rows, each row after SYN, then feed blank rows (labelle,
    _raw_print_label() and _skip_lines(); thermal-label,
    buildPrinterStream()), then the cut."""
    width = len(rows[0]) if rows else 0
    return ([TAPE_TYPE + DOT_TAB + bytes([dot_tab]) + BYTES_PER_LINE + bytes([width])] + [SYN + row for row in rows]
            + [BYTES_PER_LINE + bytes([0])] + [SYN] * feed + [CUT] * cut)


def pieces(labels: list[list[bytes]]) -> list[bytes]:
    """The labels in pieces of ROWS_PER_ANSWER rows at most, blank ones too,
    each sent once the printer answered the ESC A after the one before, as
    labelle sends a job."""
    found, piece, rows = [], [], 0
    for part in (part for parts in labels for part in parts):
        if part.startswith(SYN):
            if rows == ROWS_PER_ANSWER:
                found.append(b''.join(piece))
                piece, rows = [], 0
            rows += 1
        piece.append(part)
    return found + [b''.join(piece)]


def errors(status: int, cassette: bool = True) -> list[str]:
    """What the status byte tells is wrong, the general error only where no
    other bit tells why (as thermal-label reads it, parseStatus()). cassette:
    whether the printer is known to tell by its bit that a cassette is in."""
    found = [] if status & CASSETTE or not cassette else [NO_TAPE_TEXT]
    if status & CUTTER_JAM:
        found.append(CUTTER_TEXT)
    return found or ([ERROR_TEXT] if status & ERROR else [])


def connect(device: str) -> Connection:
    """As a LabelWriter, also on the HID interface of a PnP not switched to
    printing, as dymoprint printed (commit e9a2010); with neither, UsbDrive."""
    try:
        return dymo_protocol.connect(device)
    except backends.NoInterface as e:
        raise UsbDrive() from e


def status(c: Connection, key: str, job: bool = False, **then) -> int:
    """See dymo.protocol.asked(), a job waiting as long as for a piece: the
    printer answers once it printed. SYNC first ends a row a broken-off job
    left, so ESC A is a command."""
    return asked(c, key, SYNC + STATUS, 0, job, wait=PRINT_WAIT if job else None, **then)


def printed(c: Connection, key: str, size: int = 1) -> int:
    """The status byte once the printer printed what came before, see
    status(). Nothing dropped first: an empty read on PyUSB stops the head.
    But where an answer has more bytes, on usblp only, what came late of the
    one before, see dymo.protocol.whole()."""
    return asked(c, key, STATUS, 0, fresh=True, wait=PRINT_WAIT, drop=size > 1, size=size)
