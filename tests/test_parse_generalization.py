"""Generalisation of the plate / slip readers beyond the project's own 'KEY: VALUE' labels.

Fixtures are synthetic (box geometry built in code, or plates rendered with PIL into tmp_path); no real benchmark image
is used here. Three groups:
  * pure text: multilingual lexicon + token-shape rules (generic_line_fields, generic_header_fields)
  * pure geometry: label -> value pairing on hand-built boxes (right, below/table, rotated, unit traps, ambiguity)
  * OCR end-to-end on rendered layouts + negative tests (blank / noise images never yield a value)
"""
from __future__ import annotations

import math

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from siteproof.perception import layout
from siteproof.perception import lexicon as lex
from siteproof.perception.parse_plate import generic_line_fields, parse_plate
from siteproof.perception.parse_slip import generic_header_fields, header_fields, header_pairs


# ------------------------------------------------------------------------------------------------ text: plate lexicon
@pytest.mark.parametrize("line,field,value", [
    ("A 1.67/0.97 NO.1212073091", "serial", "1212073091"),          # bare NO. after a rating, value glued
    ("NO. 1212073091", "serial", "1212073091"),
    ("FABR.-NR. 1104 802", "serial", "1104 802"),                    # digit groups kept as printed
    ("SERIENNUMMER: AB12345", "serial", "AB12345"),
    ("N° DE SÉRIE 778812", "serial", "778812"),
    ("S/N 4471-22", "serial", "4471-22"),
    ("TYP NKT 115-4", "model", "NKT 115-4"),
    ("TYPE: 1LA7083", "model", "1LA7083"),
    ("MODELO X-2200", "model", "X-2200"),
    ("SPANNUNG 400 V", "voltage_v", "400"),
    ("TENSION 230/400", "voltage_v", "230/400"),
    ("600 VOLTS", "voltage_v", "600"),
    ("380/220 V 50 HZ", "voltage_v", "380/220"),
    ("FREQUENZ 50", "freq_hz", "50"),
    ("3 PH", "phases", "3"),
    ("PHASE 3", "phases", "3"),
    ("0.37 KW", "capacity", "0.37 KW"),
    ("KW 115", "capacity", "115 KW"),
])
def test_generic_line_fields_reads(line, field, value):
    assert generic_line_fields(line).get(field) == value


@pytest.mark.parametrize("line,field", [
    ("MODEL NO. 123456", "serial"),          # NO. qualified by MODEL
    ("PART NO. 364551", "serial"),
    ("TEL NO. 18004387373", "serial"),
    ("CONTRACT NO 5312112100", "serial"),
    ("CONTRAT N 5312112100", "serial"),      # bare 'N' is never a key
    ("ORDER NO. 4500012345", "serial"),
    ("NO. OF POLES 4", "serial"),
    ("SERVICE CALL 1-800-438-7373", "serial"),
    ("DATE 2015.08.24", "serial"),
    ("TYPEDG182/81FRF050", "model"),         # key glued to a letter run: value boundary untrusted
    ("NFPA TYPE II", "model"),               # no digit: not a model designation
    ("TYPE 3", "model"),                     # bare number next to TYPE
    ("KW0.37HP0.5IP55", "capacity"),         # two readings of the same glued run: refuse
    ("15.75 KV", "voltage_v"),               # decimal kV: no integer voltage invented from the fraction
    ("166 A", "voltage_v"),
    ("2730 RPM", "freq_hz"),
    ("FREQ 1500", "freq_hz"),                # implausible frequency
])
def test_generic_line_fields_refuses(line, field):
    assert field not in generic_line_fields(line)


def test_shape_classifiers():
    assert lex.is_serial_shape("50681H54116024")
    assert not lex.is_serial_shape("2015.08.24")
    assert not lex.is_serial_shape("230/400")
    assert not lex.is_serial_shape("12.3")
    assert not lex.is_serial_shape("ABCDEF1")
    assert lex.is_model_shape("YFS205S-125W-46/50C") and lex.is_model_shape("DG 182/8")
    assert not lex.is_model_shape("NO") and not lex.is_model_shape("HI") and not lex.is_model_shape("2730")
    assert lex.voltage_value("230/400.") == "230/400" and lex.voltage_value("6300 V") == "6300"
    assert lex.voltage_value("1.67/0.97") is None and lex.voltage_value("3") is None
    assert lex.freq_value("50") == "50" and lex.freq_value("50 HZ") == "50" and lex.freq_value("55") is None


# ------------------------------------------------------------------------------------------------ text: slip lexicon
@pytest.mark.parametrize("row,field,value", [
    ("ORDER NO. 4500123456", "po_number", "4500123456"),
    ("YOUR ORDER NO: PO-7781", "po_number", "PO-7781"),
    ("P.O. NO. 88-1203", "po_number", "88-1203"),
    ("PURCHASE ORDER 7700123", "po_number", "7700123"),
    ("BESTELL-NR.: 77-1234", "po_number", "77-1234"),
    ("IHRE BESTELLUNG NR. 556677", "po_number", "556677"),
    ("AUFTRAGS-NR. 2023-0411", "po_number", "2023-0411"),
    ("N° DE COMMANDE 991204", "po_number", "991204"),
    ("Nº PEDIDO 45120", "po_number", "45120"),
    ("LIEFERSCHEIN NR. 109827", "slip_no", "109827"),
    ("DELIVERY NOTE NO 55102", "slip_no", "55102"),
    ("LIBRERIA EDITORIAL NO051663", "slip_no", "051663"),
    ("DATUM: 29.11.1951", "date", "29.11.1951"),
    ("FECHA 10/04/69", "date", "10/04/69"),
])
def test_generic_header_fields_reads(row, field, value):
    assert generic_header_fields(row).get(field) == value


@pytest.mark.parametrize("row,field", [
    ("BEST.-NR. 650112 VORDRUCK-LEITVERLAG", "po_number"),     # ambiguous abbreviation (form-printer catalogue no.)
    ("BEST.-NR. 650112 VORDRUCK-LEITVERLAG", "slip_no"),
    ("ORDER DATE 12.03.2020", "po_number"),                    # the token after the key must be the value
    ("IHRE AUFTR. NR.", "po_number"),                          # key with an empty field
    ("FAHRZEUG NR. 4471", "slip_no"),                          # vehicle number is not the delivery-note number
    ("TEL. NO. 0049 30 1234567", "slip_no"),
    ("PO BOX 1234", "po_number"),                              # a post-office box is not a purchase order
    ("ORDER NO. 12.03.20", "po_number"),                       # date-shaped
    ("IN ORDER TO RECEIVE 1200", "po_number"),
])
def test_generic_header_fields_refuses(row, field):
    assert field not in generic_header_fields(row)


def test_header_fields_spec_format_unchanged():
    """The SPEC-format slip header keeps precedence: generic keys only fill fields it did not find."""
    out = header_fields(["CUSTOMER PO: PO-2024-0117 ORDER NO. 4500"])
    assert out["po_number"] == "PO-2024-0117"


# ------------------------------------------------------------------------------------------------ geometry
def box(cx, cy, w, h, angle=0.0):
    return dict(center=(cx, cy), w=w, h=h, angle=angle,
                bbox=[int(cx - w / 2), int(cy - h / 2), int(cx + w / 2), int(cy + h / 2)])


def rot(items, deg, about=(500, 500)):
    """Rotate box centres about a point and set the text angle (a plate photographed at an angle)."""
    th = math.radians(deg)
    out = []
    for t, (cx, cy, w, h) in items:
        dx, dy = cx - about[0], cy - about[1]
        out.append((t, (about[0] + dx * math.cos(th) - dy * math.sin(th), about[1] + dx * math.sin(th) + dy * math.cos(th), w, h, deg)))
    return out


def build(items):
    view, geom = [], {}
    for i, (t, g) in enumerate(items):
        geom[i] = box(*g)
        view.append((i, t))
    return view, geom


TWO_COLUMN = [("TYP", (120, 100, 90, 40)), ("NKT 115-4", (420, 100, 300, 44)),
              ("FABR.-NR.", (150, 170, 150, 40)), ("8834551", (400, 170, 220, 44)),
              ("SPANNUNG", (150, 240, 160, 40)), ("400", (360, 240, 120, 44))]


def test_pairing_label_left_value_right():
    view, geom = build([(t, g) for t, g in TWO_COLUMN])
    out = layout.pair_fields(view, geom)
    assert out["model"] == ("NKT 115-4", 1)
    assert out["serial"] == ("8834551", 3)
    assert out["voltage_v"] == ("400", 5)


@pytest.mark.parametrize("deg", [-12, -6, 6, 12])
def test_pairing_survives_rotation(deg):
    view, geom = build(rot(TWO_COLUMN, deg))
    out = layout.pair_fields(view, geom)
    assert {k: v[0] for k, v in out.items()} == {"model": "NKT 115-4", "serial": "8834551", "voltage_v": "400"}


def test_pairing_table_header_values_below():
    """Header row VOLT | PHASE | FREQ., a translated unit row, then the values (bilingual compressor plate layout)."""
    items = [("VOLT", (190, 100, 80, 36)), ("PHASE", (430, 100, 100, 36)), ("FREQ.", (670, 100, 90, 36)),
             ("电压（V)", (190, 140, 80, 36)), ("相数", (430, 140, 60, 36)), ("频率（Hz)", (670, 140, 90, 36)),
             ("380/415", (205, 185, 180, 42)), ("3", (434, 188, 28, 40)), ("50", (668, 186, 56, 36))]
    view, geom = build(items)
    out = layout.pair_fields(view, geom)
    assert out["voltage_v"][0] == "380/415" and out["phases"][0] == "3" and out["freq_hz"][0] == "50"


def test_unit_never_takes_value_on_its_right():
    """European plate: '<faint volts> V  166 A'. The 'V' unit must not read the amps as the voltage."""
    items = [("V", (580, 590, 46, 50)), ("166", (850, 580, 105, 62)), ("A", (980, 590, 40, 50))]
    view, geom = build(items)
    assert "voltage_v" not in layout.pair_fields(view, geom)


def test_unit_takes_adjacent_value_on_its_left():
    items = [("6300", (300, 100, 140, 50)), ("V", (420, 100, 40, 50))]
    view, geom = build(items)
    assert layout.pair_fields(view, geom)["voltage_v"][0] == "6300"


def test_key_never_jumps_over_a_box():
    """'SERIAL' followed by a non-value box: no pairing with the serial-looking box further right."""
    items = [("SERIAL", (100, 100, 140, 40)), ("SEE LABEL", (330, 100, 200, 40)), ("A123456", (560, 100, 160, 40))]
    view, geom = build(items)
    assert "serial" not in layout.pair_fields(view, geom)


def test_value_too_far_or_wrong_scale_is_not_paired():
    gap = (layout.RIGHT_GAP + 1) * 40
    far = [("SERIAL", (100, 100, 140, 40)), ("A123456", (100 + 70 + gap + 80, 100, 160, 40))]
    view, geom = build(far)
    assert "serial" not in layout.pair_fields(view, geom)
    huge = [("SERIAL", (100, 100, 140, 40)), ("A123456", (330, 100, 400, 140))]
    view, geom = build(huge)
    assert "serial" not in layout.pair_fields(view, geom)


def test_two_labels_one_value_is_ambiguous():
    items = [("MODEL", (100, 100, 120, 40)), ("A-2200", (260, 130, 140, 42)), ("TYPE", (100, 160, 110, 40))]
    view, geom = build(items)
    out = layout.pair_fields(view, geom)
    assert "model" not in out


def test_bare_no_label_qualified_by_left_neighbour_is_not_serial():
    items = [("PART", (100, 100, 100, 40)), ("NO.", (190, 100, 60, 40)), ("364551", (330, 100, 150, 40))]
    view, geom = build(items)
    assert "serial" not in layout.pair_fields(view, geom)


def test_parse_plate_spec_format_keeps_precedence():
    """The project's own 'KEY: VALUE' labels still win; generic/geometric only fill missing fields."""
    items = [("MODEL: HT-AC300", (300, 100, 400, 40)), ("S/N: HT3-24-0117", (300, 160, 420, 40)),
             ("TYPE", (100, 230, 100, 40)), ("ZZ-999", (300, 230, 160, 40)), ("VOLTS: 480  PH: 3  HZ: 60", (350, 300, 600, 40))]
    view, geom = build(items)
    out = {k: v[0] for k, v in parse_plate(view, geom).items()}
    assert out["model"] == "HT-AC300" and out["serial"] == "HT3-24-0117"
    assert out["voltage_v"] == "480" and out["phases"] == "3" and out["freq_hz"] == "60"


def test_slip_header_pairs_label_above_and_beside():
    items = [("ORDER NO.", (150, 100, 160, 36)), ("4500123456", (160, 150, 200, 38)),
             ("LIEFERSCHEIN NR.", (600, 100, 260, 36)), ("109827", (820, 100, 120, 38))]
    view, geom = build(items)
    out = header_pairs(view, geom)
    assert out["po_number"][0] == "4500123456" and out["slip_no"][0] == "109827"


def test_slip_header_pairs_refuses_non_po_shapes():
    items = [("ORDER NO.", (150, 100, 160, 36)), ("12.03.2020", (160, 150, 200, 38))]
    view, geom = build(items)
    assert "po_number" not in header_pairs(view, geom)


# ------------------------------------------------------------------------------------------------ OCR end-to-end
def _font(size):
    for f in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    pytest.skip("no TrueType font available for rendering")


def render(rows, path, size=(1400, 900), angle=0.0, bg=(205, 205, 200), fg=(25, 25, 25)):
    """rows: [(x, y, text, font_px)] drawn on a plain metal-grey plate, optionally rotated."""
    im = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(im)
    d.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=fg, width=6)
    for x, y, t, px in rows:
        d.text((x, y), t, font=_font(px), fill=fg)
    if angle:
        im = im.rotate(angle, expand=True, fillcolor=(120, 120, 120), resample=Image.BICUBIC)
    im.save(path, quality=95)
    return str(path)


GERMAN_PLATE = [(80, 60, "ELEKTROMOTORENWERK", 64),
                (80, 220, "Typ", 52), (520, 220, "DKR 160-4", 56),
                (80, 330, "Fabr.-Nr.", 52), (520, 330, "4471882", 56),
                (80, 440, "Spannung", 52), (520, 440, "400", 56), (720, 440, "V", 52),
                (80, 550, "Frequenz", 52), (520, 550, "50", 56), (720, 550, "Hz", 52)]


@pytest.fixture(scope="module")
def perceive():
    from siteproof.perception import perceive_plate
    return perceive_plate


@pytest.mark.parametrize("angle", [0.0, 8.0])
def test_rendered_german_two_column_plate(tmp_path, perceive, angle):
    obs = perceive(render(GERMAN_PLATE, tmp_path / f"de_{angle}.jpg", angle=angle))
    f = obs.fields
    assert f["serial"].value == "4471882"
    assert f["model"].value == "DKR 160-4"
    assert f["voltage_v"].value in (None, "400")      # never another number
    assert f["freq_hz"].value in (None, "50")
    for k in ("serial", "model"):
        assert f[k].bbox is not None and f[k].conf > 0


def test_rendered_table_plate(tmp_path, perceive):
    rows = [(80, 60, "SCREW COMPRESSOR", 60), (80, 200, "SERIAL NO.", 44), (520, 200, "77K21A0193", 50),
            (80, 360, "VOLT", 44), (380, 360, "PHASE", 44), (680, 360, "FREQ.", 44),
            (80, 450, "380/415", 50), (420, 450, "3", 50), (700, 450, "50", 50)]
    f = perceive(render(rows, tmp_path / "table.jpg")).fields
    assert f["serial"].value == "77K21A0193"
    assert f["voltage_v"].value in (None, "380/415")
    assert f["phases"].value in (None, "3")
    assert f["freq_hz"].value in (None, "50")
    assert any(f[k].value for k in ("voltage_v", "phases", "freq_hz"))


def test_blank_and_noise_images_yield_no_values(tmp_path, perceive):
    from siteproof.perception import perceive_slip
    blank = tmp_path / "blank.jpg"
    Image.new("RGB", (1200, 900), (210, 210, 210)).save(blank)
    rng = np.random.default_rng(7)
    noise = tmp_path / "noise.jpg"
    Image.fromarray(rng.integers(0, 255, (900, 1200, 3), dtype=np.uint8)).save(noise)
    for p in (blank, noise):
        f = perceive(str(p)).fields
        assert all(r.value is None for r in f.values()), {k: r.value for k, r in f.items() if r.value}
        s = perceive_slip(str(p))
        assert s.po_number.value is None and s.slip_no.value is None and not s.lines


def test_rendered_units_after_values_plate_has_no_fabricated_voltage(tmp_path, perceive):
    """Faint voltage + 'V' unit, then '166 A': the reader may miss the voltage, but must never read 166 as volts."""
    rows = [(80, 60, "GENERATOR", 60), (300, 300, "V", 52), (520, 290, "166", 60), (760, 300, "A", 52),
            (80, 450, "1500", 56), (360, 450, "U/min", 52)]
    f = perceive(render(rows, tmp_path / "units.jpg")).fields
    assert f["voltage_v"].value in (None,)
    assert f["serial"].value is None and f["model"].value is None
