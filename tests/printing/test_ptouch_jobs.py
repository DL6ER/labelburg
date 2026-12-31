"""The commands of P-touch jobs as Brother's raster command references give
them, the PT-E550W/P750W/P710BT reference and that of the PT-P900 series:
https://download.brother.com/welcome/docp100064/cv_pte550wp750wp710bt_eng_raster_102.pdf
https://download.brother.com/welcome/docp100407/cv_ptp900_eng_raster_102.pdf"""
import packbits
import pytest
from PIL import Image

from app.labeldesigner import refusals
from app.labeldesigner.drivers.brother.commands import Raster
from app.labeldesigner.drivers.brother.labels import BY_ID
from app.labeldesigner.drivers.brother.raster import _add_job, convert
from app.labeldesigner.printer import PrinterQueue

TUBE_TOO_LONG = 'Labels on heat-shrink tube can be at most 500 mm long'


def expanded_modes(data: bytes) -> list[int]:
    """The parameters of each ESC i K of a job."""
    return [data[at + 3] for at in range(len(data)) if data.startswith(b'\x1b\x69\x4b', at)]


def told_pages(data: bytes) -> list[int]:
    """The page each ESC i z of a job tells (n9)."""
    return [data[at + 11] for at in range(len(data)) if data.startswith(b'\x1b\x69\x7a', at)]


@pytest.mark.parametrize('half_cut, flags', [(False, 0x48), (True, 0x4c)])
def test_pt_p900w_prints_at_high_resolution_in_bit_6(half_cut, flags):
    # High-resolution printing is bit 6 of ESC i K (p. 36), no chain printing
    # bit 3 and half cut bit 2; twice the lines along the tape
    raster = Raster('PT-P900W')
    convert(raster, [Image.new('1', (2 * 454, 4), 1)], 'pt36', rotate=0, dpi_600=True, half_cut=half_cut, compress=True)
    assert expanded_modes(raster.data) == [flags]
    # Media type 09h, laminated tape, and its flag (p. 33): 4 lines, a single page
    assert b'\x1b\x69\x7a\xce\x09\x24\x00\x04\x00\x00\x00\x02\x00' in raster.data


@pytest.mark.parametrize('model', ['PT-P900W', 'PT-P950NW'])
def test_pt_p900_series_prints_normally_without_bit_6_nor_media_type(model):
    raster = Raster(model)
    convert(raster, [Image.new('1', (454, 4), 1)], 'pt36', rotate=0, half_cut=False)
    assert expanded_modes(raster.data) == [0x08]
    assert b'\x1b\x69\x7a\xcc\x00\x24\x00\x04\x00\x00\x00\x02\x00' in raster.data


@pytest.mark.parametrize('model, label_size, labels, pages', [
    # 0 for the first page, 1 for others, 2 for the last and for a single one (p. 34)
    *((model, 'pt36', labels, pages) for model in ('PT-P900', 'PT-P900W', 'PT-P950NW', 'PT-P910BT')
      for labels, pages in ((1, [2]), (2, [0, 2]), (3, [0, 1, 2]))),
    # On heat-shrink tube too, its width compared or not
    ('PT-P900W', 'hs11.7-360', 3, [0, 1, 2]), ('PT-P900W', 'hs9-360', 3, [0, 1, 2]),
    # The other references name no last page
    ('PT-E550W', 'pt12', 1, [0]), ('PT-P710BT', 'pt12', 3, [0, 1, 1]), ('QL-800', '62', 1, [0]), ('QL-1100', '62', 3, [0, 1, 1]),
    ('TD-4520DN', 'td4-300-58', 2, [0, 1])])
def test_print_information_tells_the_page(model, label_size, labels, pages):
    raster = Raster(model)
    width, length = BY_ID[label_size].dots_printable
    convert(raster, [Image.new('1', (width, length or 200), 1)] * labels, label_size, rotate=0)
    assert told_pages(raster.data) == pages


@pytest.mark.parametrize('labels, pages', [(1, [2]), (2, [0, 2])])
def test_chain_printing_tells_the_last_page_too(labels, pages):
    # Chain printing is told in ESC i K alone, the reference makes no exception for it (p. 34)
    raster = Raster('PT-P900W')
    convert(raster, [Image.new('1', (454, 200), 1)] * labels, 'pt36', rotate=0, half_cut=False, chain=True)
    assert (told_pages(raster.data), expanded_modes(raster.data)) == (pages, [0x00] * labels)


@pytest.mark.parametrize('model', ['PT-P900', 'PT-P900W', 'PT-P950NW', 'PT-P910BT'])
@pytest.mark.parametrize('label_size, width, left, dots, right', [
    # The pins of the left margin, print area and right margin (p. 20), 3.5 mm tape is told as 4 (p. 26)
    ('pt3.5', 4, 248, 48, 264), ('pt6-360', 6, 240, 64, 256), ('pt9-360', 9, 219, 106, 235), ('pt12-360', 12, 197, 150, 213),
    ('18', 18, 155, 234, 171), ('pt24-360', 24, 112, 320, 128), ('pt36', 36, 45, 454, 61)])
def test_tapes_of_the_pt_p900_series_print_as_the_reference_places_them(model, label_size, width, left, dots, right):
    raster = Raster(model)
    convert(raster, [Image.new('1', (dots, 1), 0)], label_size, rotate=0, compress=True)
    data = bytes(raster.data)
    # TZe tape is told by its width alone, media type 00h without its flag (p. 33)
    at = data.index(b'\x1b\x69\x7a')
    assert data[at + 3:at + 7] == bytes([0xcc, 0x00, width, 0x00])
    line = packbits.decode(data[data.index(b'\x47', data.index(b'\x4d\x02')) + 3:-1])
    pins = ''.join(f'{byte:08b}' for byte in line)
    assert pins == '0' * right + '1' * dots + '0' * left


@pytest.mark.parametrize('models, dpi, label_size, media, left, dots, right', [
    # The pins of the left margin, print area and right margin (p. 21 of both references) and the
    # width told in print information, None where it is not to be compared
    *((('PT-E550W', 'PT-P700', 'PT-P750W', 'PT-P710BT'), 180, *tube) for tube in (
        ('hs5.8', 6, 50, 28, 50), ('hs8.8', 9, 40, 48, 40), ('hs11.7', 12, 31, 66, 31), ('hs17.7', 18, 11, 106, 11), ('hs23.6', 24, 0, 128, 0),
        ('hs5.2', None, 54, 20, 54), ('hs9', None, 42, 44, 42), ('hs11.2', None, 39, 50, 39), ('hs21', None, 4, 120, 4))),
    *((('PT-P900', 'PT-P900W', 'PT-P950NW'), 360, *tube) for tube in (
        ('hs5.8-360', 6, 244, 56, 260), ('hs8.8-360', 9, 224, 96, 240), ('hs11.7-360', 12, 206, 132, 222), ('hs17.7-360', 18, 166, 212, 182),
        ('hs23.6-360', 24, 144, 256, 160), ('hs5.2-360', None, 252, 40, 268), ('hs9-360', None, 228, 88, 244),
        ('hs11.2-360', None, 222, 100, 238), ('hs21-360', None, 152, 240, 168), ('hs31', None, 92, 360, 108)))])
def test_heat_shrink_tube_prints_as_the_references_place_it(models, dpi, label_size, media, left, dots, right):
    for model in models:
        raster = Raster(model)
        convert(raster, [Image.new('1', (dots, 1), 0)], label_size, rotate=0, compress=True)
        data = bytes(raster.data)
        at = data.index(b'\x1b\x69\x7a')
        assert (data[at + 3], data[at + 4]) == (0xcc if media else 0xc8, 0) and media in (None, data[at + 5])
        line = packbits.decode(data[data.index(b'\x47', data.index(b'\x4d\x02')) + 3:-1])
        assert ''.join(f'{byte:08b}' for byte in line) == '0' * right + '1' * dots + '0' * left
        # At most 500 mm long, also where the status does not tell the tube
        with pytest.raises(ValueError, match=f'^{TUBE_TOO_LONG}$'):
            convert(Raster(model), [Image.new('1', (dots, round(500 / 25.4 * dpi) + 1), 1)], label_size, rotate=0)


@pytest.mark.parametrize('model, counts, cuts', [
    # ESC i A counts 1 to 99 labels (p. 34): cut after 99, and after the last without chain printing (p. 33)
    ('PT-E550W', [99] * 150, [0x40] * 150),
    # Its reference has no ESC i A: only the last page is told to cut
    ('PT-P700', [], [0x00] * 149 + [0x40]),
])
def test_cut_once_after_more_labels_than_esc_i_a_counts(model, counts, cuts):
    raster = Raster(model)
    job = {'settings': (0, False, False, False), 'images': [Image.new('1', (70, 2), 1)] * 150, 'cuts': [False] * 150}
    _add_job(PrinterQueue(model, 'file:///dev/usb/lp0', 'pt12'), raster, job)
    assert [raster.data[at + 3] for at in range(len(raster.data)) if raster.data.startswith(b'\x1b\x69\x41', at)] == counts
    assert [raster.data[at + 3] for at in range(len(raster.data)) if raster.data.startswith(b'\x1b\x69\x4d', at)] == cuts
    assert expanded_modes(raster.data) == [0x0c if model == 'PT-E550W' else 0x08] * 150


def test_pt_p700_is_not_told_to_half_cut():
    # It has no half cutter: no chain printing alone, where it was told 0Ch
    raster = Raster('PT-P700')
    convert(raster, [Image.new('1', (70, 2), 1)], 'pt12', rotate=0, half_cut=True)
    assert expanded_modes(raster.data) == [0x08]


@pytest.mark.parametrize('model, label_size, width, longest', [
    # 500 mm of heat-shrink tube, 3543 lines at 180 dpi (p. 18), 7087 at 360 dpi (p. 18)
    ('PT-P710BT', 'pt12', 70, 3543), ('PT-E550W', 'pt12', 70, 3543), ('PT-P900W', 'pt36', 454, 7087)])
def test_labels_on_heat_shrink_tube_are_at_most_500_mm_long(model, label_size, width, longest):
    convert(Raster(model), [Image.new('1', (width, longest), 1)], label_size, rotate=0, tube=True)
    with pytest.raises(ValueError, match=f'^{TUBE_TOO_LONG}$'):
        convert(Raster(model), [Image.new('1', (width, longest + 1), 1)], label_size, rotate=0, tube=True)
    # On TZe tape up to 1000 mm
    convert(Raster(model), [Image.new('1', (width, longest + 1), 1)], label_size, rotate=0)
    assert TUBE_TOO_LONG in refusals.MESSAGES
