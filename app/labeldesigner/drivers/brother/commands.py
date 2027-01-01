"""The raster commands of the Brother QL and P-touch printers, after the
raster module of brother_ql by Philipp Klaus and Brother's raster command
references, e.g. that of the PT-E550W, PT-P750W and PT-P710BT:
https://download.brother.com/welcome/docp100064/cv_pte550wp750wp710bt_eng_raster_102.pdf
and those of the TD printers, see models.py."""

import struct
from dataclasses import dataclass

import packbits
from PIL import Image

from .models import HALF_CUTTERS, MODELS, TD_PRINTERS, TWO_TIMERS


@dataclass(frozen=True)
class SettingFrame:
    """What Brother sends before a setting it writes or asks for (start) and
    after it (set_end, asked_end), empty for nothing, and how long the
    printer is silent in seconds before it is asked (settled): an answer it
    still had to give would be taken for that of the setting."""
    start: bytes
    set_end: bytes
    asked_end: bytes
    settled: float


# Brother's Printer Setting Tool: ESC @ and ESC i a 01 (raster mode) before,
# ESC i a FF after, following ESC ~ S where it wrote one
SETTING_TOOL = SettingFrame(b'\x1b\x40\x1b\x69\x61\x01', b'\x1b\x7e\x53\x1b\x69\x61\xff', b'\x1b\x69\x61\xff', 0.2)
# The utility of the QL-700 driver: raster mode before, which its jobs go
# without (mode_setting), nothing after, and it asks half a second later.
# Brother's Printer Setting Tool has no QL-700.
DRIVER_UTILITY = SettingFrame(b'\x1b\x69\x61\x01', b'', b'', 0.5)
SETTING_FRAMES = {'QL-700': DRIVER_UTILITY}


def setting_frame(model: str) -> SettingFrame:
    return SETTING_FRAMES.get(model, SETTING_TOOL)


def switch_off_commands(model: str, value: int) -> tuple[bytes, bytes]:
    """How a printer of the model is told to switch itself off after value
    times 10 minutes unused, 0 never, and asked for it, as Brother's software
    does: ESC i U A 00 value and ESC i U A 01, each with 00 for the timer of
    the AC adapter after the 00 or 01 where it has two, see TWO_TIMERS. Of
    those ESC i U A 02 00 00 follows the value, as the tool always sends it,
    02 with the timer; Brother does not document it."""
    if model in TWO_TIMERS:
        return b'\x1b\x69\x55\x41\x00\x00' + bytes([value]) + b'\x1b\x69\x55\x41\x02\x00\x00', b'\x1b\x69\x55\x41\x01\x00'
    return b'\x1b\x69\x55\x41\x00' + bytes([value]), b'\x1b\x69\x55\x41\x01'


class RasterError(Exception):
    """Raster data that does not fit the printer."""


class Raster:
    """The commands of a print job for a model, added to data one after the
    other. page_lengths holds the length of each page along the tape in mm:
    how long the printer may take to print it. page_ends holds where each
    page ends in the data, for a model sent page by page, else nothing."""

    def __init__(self, model: str, cutter: bool = False):
        self.model = model
        self.spec = MODELS[model]
        # Of a model whose cutter is an option, whether it is attached
        self.cutting = self.spec.cutting and (cutter or not self.spec.optional_cutter)
        self.ptouch = model.startswith('PT-')
        self.td = model in TD_PRINTERS
        self.data = bytearray()
        self.page_number = 0
        self.page_lengths = []
        self.page_ends = []
        self.compression = False
        # The lines printed since the last cut, which the next cut cuts off
        # with its label
        self.uncut_lines = 0

    @property
    def pixel_width(self) -> int:
        return self.spec.number_bytes_per_row * 8

    def add_switch_mode(self):
        """Raster mode, on printers that have other modes (ESC i a, on the
        PT-D410 ESC i R)."""
        if self.spec.mode_setting:
            self.data += self.spec.mode_command

    def add_invalidate(self):
        """Clear the command buffer."""
        self.data += b'\x00' * self.spec.num_invalidate_bytes

    def add_initialize(self):
        self.page_number = 0
        self.data += b'\x1b\x40'

    def add_status_notification(self):
        """Status messages while printing (ESC i ! 00), on printers that keep
        them off once told so, e.g. by Brother's driver, or that send them
        only when asked to, e.g. the newer TD printers (TD2300 and TD4000,
        ESC i !)."""
        if self.spec.status_notification:
            self.data += b'\x1b\x69\x21\x00'

    def add_status_information(self):
        """Status information request (ESC i S)."""
        self.data += b'\x1b\x69\x53'

    def add_default_mode(self):
        """Back to the default mode after a job (ESC i a FFh), as the newer TD
        printers' references end one (TD2300 and TD4000, 4.1)."""
        if self.spec.default_mode:
            self.data += b'\x1b\x69\x61\xff'

    def add_media_and_quality(self, lines: int, media_type: int | None, width: int, length: int, quality: bool,
                              last_page: bool, check_width: bool = True):
        """Print information (ESC i z). Without a media type, the printer
        checks the width of its media only, with check_width off not even
        that. A TD printer is given the length of die-cut labels only, as in
        the example of a continuous roll (TD2000 2.1), and the quality where
        it takes it. The page is told as the first (0), another (1) or, where
        the model tells it apart, the last one or the only one of the job (2)."""
        given_length = not self.td or length > 0
        quality = quality and self.spec.quality_flag
        flags = 0x80 | (media_type is not None) << 1 | check_width << 2 | given_length << 3 | quality << 6
        self.data += b'\x1b\x69\x7a' + bytes([flags, media_type or 0, width & 0xFF, length & 0xFF])
        page = 2 if last_page and self.spec.tells_last_page else min(self.page_number, 1)
        self.data += struct.pack('<L', lines) + bytes([page, 0])

    def add_autocut(self, on: bool):
        """Whether the printer cuts at all (ESC i M)."""
        if self.cutting:
            self.data += b'\x1b\x69\x4d' + bytes([on << 6])

    def add_cut_every(self, labels: int):
        """Cut after this many labels (ESC i A)."""
        if self.cutting and self.spec.cut_every:
            self.data += b'\x1b\x69\x41' + bytes([labels & 0xFF])

    def add_expanded_mode(self, cut_at_end: bool, dpi_600: bool, two_color: bool, half_cut: bool, chain: bool):
        """ESC i K: on P-touch printers half cuts between labels and chain
        printing, on QL printers the cut after the last label and printing in
        red, on both 600 dpi (high resolution), on TD printers the cut after
        the last label only with the cutter attached."""
        if not self.spec.expanded_mode or self.spec.optional_cutter and not self.cutting:
            return
        if self.ptouch:
            # A printer without a half cutter is not told to half cut
            flags = (half_cut and self.model in HALF_CUTTERS) << 2 | (not chain) << 3
        else:
            flags = cut_at_end << 3 | two_color
        # Bit 6 in the references of the QL-800 and of the P-touch printers
        self.data += b'\x1b\x69\x4b' + bytes([flags | dpi_600 << 6])

    def add_margins(self, dots: int):
        """Feed before and after the label (ESC i d)."""
        self.data += b'\x1b\x69\x64' + struct.pack('<H', dots)

    def add_compression(self, on: bool):
        """TIFF (PackBits) compressed raster lines (M)."""
        if self.spec.compression_support:
            self.compression = on
            self.data += b'\x4d' + bytes([on << 1])

    def add_raster_data(self, image: Image.Image, second_image: Image.Image | None = None):
        """The lines of a binary image, with second_image the red ones."""
        if image.size[0] != self.pixel_width:
            raise RasterError(f'Wrong pixel width: {image.size[0]}, expected {self.pixel_width}')
        images = [image]
        if second_image:
            if image.size != second_image.size:
                raise RasterError(f"First and second image don't have the same dimensions: {image.size} vs {second_image.size}.")
            images.append(second_image)
        flipped = [im.transpose(Image.Transpose.FLIP_LEFT_RIGHT) for im in images]
        frames = [(im if im.mode == '1' else im.convert('1')).tobytes(encoder_name='raw') for im in flipped]
        row_len = image.size[0] // 8
        data = bytearray()
        for start in range(0, len(frames[0]) - row_len + 1, row_len):
            for i, frame in enumerate(frames):
                row = frame[start:start + row_len]
                if self.compression:
                    row = packbits.encode(row)
                if self.ptouch:
                    data += b'\x47' + bytes([len(row) % 256, len(row) // 256])
                else:
                    data += (b'\x77\x01' if i == 0 else b'\x77\x02') if second_image else b'\x67\x00'
                    data += bytes([len(row)])
                data += row
        self.data += data

    def add_alone(self, image: Image.Image, width: int, margin: int):
        """A page of the PT-D460BT family, as ptouch-print sends each copy
        (src/libptouch.c and src/ptouch-print.c, print_img()): raster mode,
        print information without valid flags and as the last page (n9 = 2),
        margins, no compression, the lines and print with feeding."""
        self.add_switch_mode()
        self.data += b'\x1b\x69\x7a' + bytes([0, 0, width & 0xFF, 0]) + struct.pack('<L', image.size[1]) + b'\x02\x00'
        # Followed by M directly, ptouch-print finds the print corrupted otherwise
        self.add_margins(margin)
        self.compression = False
        self.data += b'\x4d\x00'
        self.add_raster_data(image)
        self.add_print()

    def add_print(self, last_page: bool = True):
        self.data += b'\x1a' if last_page else b'\x0c'
        if self.spec.page_by_page:
            self.page_ends.append(len(self.data))
        # The following labels are not the first page of the job
        self.page_number += 1
