"""Electrical math: a Python port of the Electrician Calc app's engine (lib/feature/engine/{electrical,sizing,wire,
nec_tables,iec_tables}.dart, Dart → Python).

Lengths are metres and areas mm² inside; the server converts feet, AWG and kcmil at the edges, as the app's UI does.

- Voltage drop, IEC 60364-5-52 Annex G: ΔU = b · (ρ1 · L / S · cos φ + λ · L · sin φ) · Ib, λ = 0.08 mΩ/m, b = 2 for
  DC and single phase, √3 for three phase. ρ1 is 0.0225 (Cu) / 0.036 (Al) Ω·mm²/m for IEC and 1.25 × ρ20 for NEC
  (equal to the NEC K factor 12.9 Ω·cmil/ft for copper within 0.5 %).
- Wire size: NEC 210.19(A)(1), 240.4(B) and (D), 240.6(A), Table 310.16 with 310.15(B)(1) and (C)(1); IEC 60364-5-52
  Tables B.52.2–B.52.5, B.52.10–B.52.13 (method E), B.52.14, B.52.17. Then upsized until the drop is in the limit.
- Conduit fill: NEC Chapter 9 Tables 1, 4, 5 and Note 7 (the way Annex C is built). Box fill: NEC 314.16(B).
Reference data: NFPA 70 (NEC) 2023 and IEC 60364-5-52:2009 / -5-54, as the app ships them. Pure functions, no I/O.
"""
import math
from dataclasses import dataclass

# ─── Conductors and voltage drop ─────────────────────────────────────────────

# Resistivity at 20 °C and the IEC 60364-5-52 G.52.2 value in normal service, Ω·mm²/m.
RHO20 = {"copper": 0.017241, "aluminum": 0.028264}
RHO_IEC = {"copper": 0.0225, "aluminum": 0.036}
REACTANCE_PER_METRE = 0.00008  # λ, Ω/m
FEET = 0.3048


def rho_operating(conductor: str, iec: bool) -> float:
    return RHO_IEC[conductor] if iec else RHO20[conductor] * 1.25


def sin_phi(pf: float) -> float:
    return math.sqrt(max(0.0, 1 - pf * pf))


def drop_factor(supply: str) -> float:
    return math.sqrt(3) if supply == "three" else 2.0


def current_from_power(supply: str, watts: float, volts: float, pf: float = 1) -> float:
    if supply == "dc":
        return watts / volts
    if supply == "single":
        return watts / (volts * pf)
    return watts / (math.sqrt(3) * volts * pf)


def ohms_per_metre(conductor: str, area: float, pf: float, ac: bool, iec: bool) -> float:
    """Impedance per metre of one conductor, projected on the load power factor."""
    return rho_operating(conductor, iec) / area * (pf if ac else 1) + (REACTANCE_PER_METRE * sin_phi(pf) if ac else 0)


@dataclass(frozen=True)
class Drop:
    volts: float
    percent: float
    end_voltage: float


def voltage_drop(supply: str, conductor: str, area: float, length: float, amps: float, volts: float, iec: bool,
                 pf: float = 1, parallel: int = 1) -> Drop:
    z = ohms_per_metre(conductor, area * parallel, pf, ac=supply != "dc", iec=iec)
    dv = drop_factor(supply) * amps * length * z
    return Drop(dv, dv / volts * 100, volts - dv)


def cable_loss(supply: str, conductor: str, area: float, length: float, amps: float, iec: bool,
               parallel: int = 1) -> float:
    """I²R in both wires (DC, 1-phase) or all three lines, W."""
    n = 3 if supply == "three" else 2
    return n * amps * amps * rho_operating(conductor, iec) * length / (area * parallel)


def max_length(supply: str, conductor: str, area: float, amps: float, volts: float, max_percent: float, iec: bool,
               pf: float = 1) -> float:
    """Longest run, m, that keeps the drop within max_percent."""
    z = ohms_per_metre(conductor, area, pf, ac=supply != "dc", iec=iec)
    return volts * max_percent / 100 / (drop_factor(supply) * amps * z)


# ─── Breakers ────────────────────────────────────────────────────────────────

IEC_BREAKERS = [6, 10, 13, 16, 20, 25, 32, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400]
NEC_BREAKERS = [15, 20, 25, 30, 35, 40, 45, 50, 60, 70, 80, 90, 100, 110, 125, 150, 175, 200,
                225, 250, 300, 350, 400, 450, 500, 600]  # 240.6(A)


def breaker_for(amps: float, ratings: list[int]) -> int | None:
    for r in ratings:
        if r >= amps - 1e-9:
            return r
    return None


# ─── AWG / metric ────────────────────────────────────────────────────────────

IEC_CABLE_SIZES = [1.5, 2.5, 4, 6, 10, 16, 25, 35, 50, 70, 95, 120, 150, 185, 240]
IEC_ALL_SIZES = [0.5, 0.75, 1, *IEC_CABLE_SIZES, 300]
COMMON_AWG = [24, 22, 20, 18, 16, 14, 12, 10, 8, 6, 4, 3, 2, 1, 0, -1, -2, -3]
MM2_PER_CMIL = 0.000506707


def awg_to_mm2(gauge: int) -> float:
    """Gauges 0, 00, 000, 0000 are 0, -1, -2, -3."""
    d = awg_diameter_mm(gauge)
    return math.pi / 4 * d * d


def awg_diameter_mm(gauge: int) -> float:
    return 0.127 * 92 ** ((36 - gauge) / 39)


def awg_label(gauge: int) -> str:
    return f"{gauge} AWG" if gauge > 0 else f"{'0' * (1 - gauge)} AWG"


def metric_at_least(mm2: float) -> float | None:
    for s in IEC_ALL_SIZES:
        if s >= mm2 - 1e-6:
            return s
    return None


def awg_at_least(mm2: float) -> int | None:
    for g in COMMON_AWG:
        if awg_to_mm2(g) >= mm2 - 1e-6:
            return g
    return None


def fmt_mm2(v: float) -> str:
    return f"{v:g}"


# ─── NEC tables (NFPA 70, 2023) ──────────────────────────────────────────────

NEC_SIZES = ["14", "12", "10", "8", "6", "4", "3", "2", "1", "1/0", "2/0", "3/0", "4/0", "250", "300", "350", "400",
             "500"]
NEC_SMALL_SIZES = ["18", "16"]
NEC_CMIL = {  # Chapter 9 Table 8
    "18": 1620, "16": 2580, "14": 4110, "12": 6530, "10": 10380, "8": 16510, "6": 26240, "4": 41740, "3": 52620,
    "2": 66360, "1": 83690, "1/0": 105600, "2/0": 133100, "3/0": 167800, "4/0": 211600, "250": 250000,
    "300": 300000, "350": 350000, "400": 400000, "500": 500000,
}


def nec_label(size: str) -> str:
    return f"{size} kcmil" if size.isdigit() and int(size) >= 250 else f"{size} AWG"


def nec_mm2(size: str) -> float:
    return NEC_CMIL[size] * MM2_PER_CMIL


# Table 310.16, indexed like NEC_SIZES; 0 = not listed.
_CU = {
    60: [15, 20, 30, 40, 55, 70, 85, 95, 110, 125, 145, 165, 195, 215, 240, 260, 280, 320],
    75: [20, 25, 35, 50, 65, 85, 100, 115, 130, 150, 175, 200, 230, 255, 285, 310, 335, 380],
    90: [25, 30, 40, 55, 75, 95, 115, 130, 145, 170, 195, 225, 260, 290, 320, 350, 380, 430],
}
_AL = {
    60: [0, 15, 25, 35, 40, 55, 65, 75, 85, 100, 115, 130, 150, 170, 195, 210, 225, 260],
    75: [0, 20, 30, 40, 50, 65, 75, 90, 100, 120, 135, 155, 180, 205, 230, 250, 270, 310],
    90: [0, 25, 35, 45, 55, 75, 85, 100, 115, 135, 150, 175, 205, 230, 260, 280, 305, 350],
}


def nec_ampacity(copper: bool, temp: int) -> list[float]:
    return (_CU if copper else _AL)[temp]


def nec_small_conductor_max(size: str, copper: bool) -> float | None:
    """240.4(D) limit on the overcurrent device, A."""
    return ({"14": 15.0, "12": 20.0, "10": 30.0} if copper else {"12": 15.0, "10": 25.0}).get(size)


def nec_max_current(size: str, copper: bool) -> float | None:
    """Table 310.16 at 75 °C capped by 240.4(D); 18 / 16 AWG copper 7 / 10 A. None for unlisted aluminium."""
    if copper and size == "18":
        return 7
    if copper and size == "16":
        return 10
    if size not in NEC_SIZES:
        return None
    a = nec_ampacity(copper, 75)[NEC_SIZES.index(size)]
    if a == 0:
        return None
    small = nec_small_conductor_max(size, copper)
    return a if small is None else min(small, a)


# Table 310.15(B)(1), based on 30 °C; rows end at AMBIENT_TEMPS (≤10, 11–15, … 56–60 °C).
AMBIENT_TEMPS = [10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60]
_NEC_AMBIENT = {
    60: [1.29, 1.22, 1.15, 1.08, 1.00, 0.91, 0.82, 0.71, 0.58, 0.41, 0],
    75: [1.20, 1.15, 1.11, 1.05, 1.00, 0.94, 0.88, 0.82, 0.75, 0.67, 0.58],
    90: [1.15, 1.12, 1.08, 1.04, 1.00, 0.96, 0.91, 0.87, 0.82, 0.76, 0.71],
}


def nec_temp_factor(temp: int, ambient_index: int) -> float:
    return _NEC_AMBIENT[temp][ambient_index]


NEC_CONDUCTOR_COUNTS = [3, 6, 9, 20, 30, 40, 41]  # Table 310.15(C)(1) rows
_NEC_ADJ = {3: 1.00, 6: 0.80, 9: 0.70, 20: 0.50, 30: 0.45, 40: 0.40, 41: 0.35}
_NEC_ROW_LABEL = {3: "1–3", 6: "4–6", 9: "7–9", 20: "10–20", 30: "21–30", 40: "31–40", 41: "41+"}


def nec_conductor_row(n: int) -> int:
    for r in NEC_CONDUCTOR_COUNTS:
        if n <= r:
            return r
    return 41


def nec_adjustment(row: int) -> float:
    return _NEC_ADJ[row]


@dataclass(frozen=True)
class NecWire:
    label: str
    insulation: int  # column for derating
    limit: int  # highest column for the final ampacity


NEC_WIRES = {
    "nm-b": NecWire("NM-B (Romex)", 90, 60),  # 334.80
    "uf-b": NecWire("UF-B", 60, 60),
    "thw-thwn": NecWire("THW / THWN", 75, 75),
    "thhn-thwn-2-xhhw-2": NecWire("THHN / THWN-2 / XHHW-2", 90, 75),
    "ser-use-2": NecWire("SER / USE-2", 90, 75),
}

# Table 250.122: (copper, aluminium) EGC by OCPD rating.
NEC_EGC = {15: ("14", "12"), 20: ("12", "10"), 60: ("10", "8"), 100: ("8", "6"), 200: ("6", "4"), 300: ("4", "2"),
           400: ("3", "1"), 500: ("2", "1/0"), 600: ("1", "2/0"), 800: ("1/0", "3/0"), 1000: ("2/0", "4/0"),
           1200: ("3/0", "250")}


def nec_egc_for(ocpd: int, copper: bool) -> str | None:
    for k, v in NEC_EGC.items():
        if ocpd <= k:
            return v[0] if copper else v[1]
    return None


def nec_egc_upsized(ocpd: int, copper: bool, minimum: str, installed: str) -> str | None:
    """250.122(B): the EGC grows with the ungrounded conductors' circular mils, never beyond them."""
    base = nec_egc_for(ocpd, copper)
    if base is None or minimum == installed:
        return base
    need = NEC_CMIL[base] * NEC_CMIL[installed] / NEC_CMIL[minimum]
    size = next((s for s in NEC_SIZES if NEC_CMIL[s] >= need - 1e-6), installed)
    return installed if NEC_CMIL[size] > NEC_CMIL[installed] else size


# Chapter 9 Table 5: THHN / THWN-2 area with insulation, in².
THHN_AREA = {"14": 0.0097, "12": 0.0133, "10": 0.0211, "8": 0.0366, "6": 0.0507, "4": 0.0824, "3": 0.0973,
             "2": 0.1158, "1": 0.1562, "1/0": 0.1855, "2/0": 0.2223, "3/0": 0.2679, "4/0": 0.3237, "250": 0.3970,
             "300": 0.4608, "350": 0.5242, "400": 0.5863, "500": 0.7073}
TRADE_SIZES = ["1/2", "3/4", "1", "1-1/4", "1-1/2", "2", "2-1/2", "3", "3-1/2", "4"]
RACEWAYS = {"emt": "EMT", "pvc-40": "PVC Schedule 40"}
# Chapter 9 Table 4: total internal area, in², indexed like TRADE_SIZES.
RACEWAY_AREA = {
    "emt": [0.304, 0.533, 0.864, 1.496, 2.036, 3.356, 5.858, 8.846, 11.545, 14.753],
    "pvc-40": [0.285, 0.508, 0.832, 1.453, 1.986, 3.291, 4.695, 7.268, 9.737, 12.554],
}


def nec_fill_limit(conductors: int) -> float:
    """Chapter 9 Table 1."""
    return 0.53 if conductors == 1 else 0.31 if conductors == 2 else 0.40


# Table 314.16(B)(1): volume per conductor, in³.
BOX_VOLUME_PER_CONDUCTOR = {"18": 1.50, "16": 1.75, "14": 2.00, "12": 2.25, "10": 2.50, "8": 3.00, "6": 5.00}
# Table 314.16(A): common metal boxes, in³, smallest first.
METAL_BOXES = [
    ("3 × 2 × 2 in device", 10.0), ("3 × 2 × 2½ in device", 12.5), ("4 in square × 1¼ in", 18.0),
    ("3 × 2 × 3½ in device", 18.0), ("4 in square × 1½ in", 21.0), ("4 in round/octagon × 2⅛ in", 21.5),
    ("4 11/16 in square × 1¼ in", 25.5), ("4 11/16 in square × 1½ in", 29.5), ("4 in square × 2⅛ in", 30.3),
    ("4 11/16 in square × 2⅛ in", 42.0),
]

# ─── IEC tables (IEC 60364-5-52:2009, copper, 30 °C air) ─────────────────────

INSTALL_METHODS = {
    "A1": "Single cores in conduit in an insulated wall",
    "A2": "Multi-core cable in conduit in an insulated wall",
    "B1": "Single cores in conduit or trunking on a wall",
    "B2": "Multi-core cable in conduit or trunking on a wall",
    "C": "Cable clipped direct to a wall or ceiling",
    "E": "Multi-core cable on a perforated tray, in free air",
}
_PVC2 = {
    "A1": [14.5, 19.5, 26, 34, 46, 61, 80, 99, 119, 151, 182, 210, 240, 273, 321],
    "A2": [14, 18.5, 25, 32, 43, 57, 75, 92, 110, 139, 167, 192, 219, 248, 291],
    "B1": [17.5, 24, 32, 41, 57, 76, 101, 125, 151, 192, 232, 269, 300, 341, 400],
    "B2": [16.5, 23, 30, 38, 52, 69, 90, 111, 133, 168, 201, 232, 258, 294, 344],
    "C": [19.5, 27, 36, 46, 63, 85, 112, 138, 168, 213, 258, 299, 344, 392, 461],
    "E": [22, 30, 40, 51, 70, 94, 119, 148, 180, 232, 282, 328, 379, 434, 514],
}
_PVC3 = {
    "A1": [13.5, 18, 24, 31, 42, 56, 73, 89, 108, 136, 164, 188, 216, 245, 286],
    "A2": [13, 17.5, 23, 29, 39, 52, 68, 83, 99, 125, 150, 172, 196, 223, 261],
    "B1": [15.5, 21, 28, 36, 50, 68, 89, 110, 134, 171, 207, 239, 262, 296, 346],
    "B2": [15, 20, 27, 34, 46, 62, 80, 99, 118, 149, 179, 206, 225, 255, 297],
    "C": [17.5, 24, 32, 41, 57, 76, 96, 119, 144, 184, 223, 259, 299, 341, 403],
    "E": [18.5, 25, 34, 43, 60, 80, 101, 126, 153, 196, 238, 276, 319, 364, 430],
}
_XLPE2 = {
    "A1": [19, 26, 35, 45, 61, 81, 106, 131, 158, 200, 241, 278, 318, 362, 424],
    "A2": [18.5, 25, 33, 42, 57, 76, 99, 121, 145, 183, 220, 253, 290, 329, 386],
    "B1": [23, 31, 42, 54, 75, 100, 133, 164, 198, 253, 306, 354, 393, 449, 528],
    "B2": [22, 30, 40, 51, 69, 91, 119, 146, 175, 221, 265, 305, 334, 384, 459],
    "C": [24, 33, 45, 58, 80, 107, 138, 171, 209, 269, 328, 382, 441, 506, 599],
    "E": [26, 36, 49, 63, 86, 115, 149, 185, 225, 289, 352, 410, 473, 542, 641],
}
_XLPE3 = {
    "A1": [17, 23, 31, 40, 54, 73, 95, 117, 141, 179, 216, 249, 285, 324, 380],
    "A2": [16.5, 22, 30, 38, 51, 68, 89, 109, 130, 164, 197, 227, 259, 295, 346],
    "B1": [20, 28, 37, 48, 66, 88, 117, 144, 175, 222, 269, 312, 342, 384, 450],
    "B2": [19.5, 26, 35, 44, 60, 80, 105, 128, 154, 194, 233, 268, 300, 340, 398],
    "C": [22, 30, 40, 52, 71, 96, 119, 147, 179, 229, 278, 322, 371, 424, 500],
    "E": [23, 32, 42, 54, 75, 100, 127, 158, 192, 246, 298, 346, 399, 456, 538],
}


def iec_ampacity(insulation: str, method: str, loaded: int) -> list[float]:
    three = loaded >= 3
    if insulation == "pvc":
        return (_PVC3 if three else _PVC2)[method]
    return (_XLPE3 if three else _XLPE2)[method]


# Table B.52.14, indexed like AMBIENT_TEMPS.
_TEMP_PVC = [1.22, 1.17, 1.12, 1.06, 1.00, 0.94, 0.87, 0.79, 0.71, 0.61, 0.50]
_TEMP_XLPE = [1.15, 1.12, 1.08, 1.04, 1.00, 0.96, 0.91, 0.87, 0.82, 0.76, 0.71]


def iec_temp_factor(insulation: str, ambient: int) -> float:
    return (_TEMP_PVC if insulation == "pvc" else _TEMP_XLPE)[AMBIENT_TEMPS.index(ambient)]


# Table B.52.17 item 1: bunched in air, on a surface, embedded or enclosed.
IEC_GROUP = {1: 1.00, 2: 0.80, 3: 0.70, 4: 0.65, 5: 0.60, 6: 0.57, 7: 0.54, 8: 0.52, 9: 0.50, 12: 0.45, 16: 0.41,
             20: 0.38}


def iec_pe_by_table(line_area: float) -> float:
    """IEC 60364-5-54 Table 54.2, same material as the line conductor."""
    if line_area <= 16:
        return line_area
    if line_area <= 35:
        return 16
    half = line_area / 2
    return next((s for s in IEC_ALL_SIZES if s >= half - 1e-9), half)


# ─── Wire sizing ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Size:
    id: str  # NEC size ("12", "1/0", "250") or metric mm² as text
    label: str
    mm2: float


def nec_size(s: str) -> Size:
    return Size(s, nec_label(s), nec_mm2(s))


def metric_size(a: float) -> Size:
    return Size(fmt_mm2(a), f"{fmt_mm2(a)} mm²", a)


@dataclass
class Sizing:
    breaker: int
    derating: float
    steps: list[str]
    by_ampacity: Size | None
    by_drop: Size | None
    size: Size | None
    ampacity: float | None
    drop: Drop | None
    ampacity_rule: str | None = None
    size_if_not_continuous: Size | None = None
    temp_factor: float = 1.0
    group_factor: float = 1.0

    @property
    def basis(self) -> str | None:
        if self.size is None or self.by_ampacity is None or self.by_drop is None:
            return None
        if self.by_drop.mm2 > self.by_ampacity.mm2:
            return "voltage_drop"
        return "both" if self.by_drop == self.by_ampacity else "ampacity"

    @property
    def continuous_raised(self) -> bool:
        return self.size_if_not_continuous is not None and self.size is not None \
            and self.size_if_not_continuous != self.size

    @property
    def drop_governs(self) -> bool:
        return self.by_drop is not None and self.by_ampacity is not None and self.by_drop.mm2 > self.by_ampacity.mm2


def _f(v: float, d: int = 2) -> str:
    s = f"{v:.{d}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def size_basis_lines(r: Sizing, iec: bool, max_drop_percent: float) -> list[str]:
    basis = r.basis
    if basis is None:
        return []
    rule = r.ampacity_rule
    limit = f"{_f(max_drop_percent)} % limit"
    capacity = "Current-carrying capacity" if iec else "Ampacity"
    lines = [{
        "ampacity": f"{capacity} governs ({rule}). Voltage drop alone needs {r.by_drop.label}.",
        "voltage_drop": f"Voltage drop governs ({limit}). {capacity} alone needs {r.by_ampacity.label}.",
        "both": f"{capacity} ({rule}) and voltage drop ({limit}) agree.",
    }[basis]]
    if r.continuous_raised:
        lines.append(f"Continuous load × 1.25 raised the size from {r.size_if_not_continuous.label}.")
    return lines


def _first_by_drop(sizes: list[Size], supply: str, conductor: str, amps: float, volts: float, length: float,
                   pf: float, max_drop: float, iec: bool) -> Size | None:
    for s in sizes:
        if voltage_drop(supply, conductor, s.mm2, length, amps, volts, iec, pf).percent <= max_drop:
            return s
    return None


def cable_size_iec(supply: str, amps: float, volts: float, length: float, method: str, insulation: str,
                   ambient: int, circuits: int, max_drop_percent: float, pf: float = 1) -> Sizing | None:
    """Copper, IEC 60364-5-52: Ib ≤ In ≤ Iz with ambient and grouping correction, then upsized for voltage drop."""
    breaker = breaker_for(amps, IEC_BREAKERS)
    if breaker is None:
        return None
    kt = iec_temp_factor(insulation, ambient)
    kg = IEC_GROUP[circuits]
    loaded = 3 if supply == "three" else 2
    table = iec_ampacity(insulation, method, loaded)
    sizes = [metric_size(a) for a in IEC_CABLE_SIZES]
    by_amp, idx = None, -1
    for i, s in enumerate(sizes):
        if table[i] * kt * kg >= breaker:
            by_amp, idx = s, i
            break
    by_drop = _first_by_drop(sizes, supply, "copper", amps, volts, length, pf, max_drop_percent, True)
    size = None
    if by_amp is not None and by_drop is not None:
        size = by_drop if by_drop.mm2 > by_amp.mm2 else by_amp
    si = -1 if size is None else sizes.index(size)
    ins = "PVC" if insulation == "pvc" else "XLPE"
    steps = [
        f"Ib = {_f(amps)} A → next standard device In = {breaker} A",
        f"k_temp ({ins}, {ambient} °C) = {_f(kt)}, k_group ({circuits}) = {_f(kg)}",
        f"Required tabulated It ≥ In / (k_temp·k_group) = {_f(breaker / (kt * kg), 1)} A",
    ]
    if by_amp is not None:
        steps.append(f"Method {method}, {loaded} loaded conductors: {by_amp.label} has It = {_f(table[idx])} A")
    if by_drop is not None:
        steps.append(f"{by_drop.label} or larger keeps the voltage drop within {_f(max_drop_percent)} %")
    if size is not None:
        steps.append(f"Install {size.label}: the larger of the two")
    return Sizing(
        breaker=breaker, derating=kt * kg, steps=steps, by_ampacity=by_amp, by_drop=by_drop, size=size,
        ampacity=None if si < 0 else table[si] * kt * kg,
        ampacity_rule=f"IEC 60364-5-52, method {method}",
        drop=None if size is None else voltage_drop(supply, "copper", size.mm2, length, amps, volts, True, pf),
        temp_factor=kt, group_factor=kg,
    )


def cable_size_nec(supply: str, amps: float, continuous: bool, volts: float, length: float, conductor: str,
                   wire: NecWire, terminals: int, ambient_index: int, ccc_row: int, max_drop_percent: float,
                   pf: float = 1) -> Sizing | None:
    """NEC 210.19, 240.4, 240.6 and Table 310.16 with 310.15(B)(1)/(C)(1) derating, then upsized for voltage drop."""
    copper = conductor == "copper"
    design = amps * 1.25 if continuous else amps
    ocpd = breaker_for(design, NEC_BREAKERS)
    if ocpd is None:
        return None
    kt = nec_temp_factor(wire.insulation, ambient_index)
    ka = nec_adjustment(ccc_row)
    insul = nec_ampacity(copper, wire.insulation)
    cap = wire.limit if wire.limit < terminals else terminals
    term = nec_ampacity(copper, cap)
    sizes = [nec_size(s) for s in NEC_SIZES]

    def ampacity_of(i: int) -> float | None:
        return None if insul[i] == 0 else min(insul[i] * kt * ka, term[i])

    column = f"NEC 310.16, {cap} °C column"

    def rejected_by(i: int) -> str | None:
        a = ampacity_of(i)
        if term[i] < design:
            return column
        protects = a >= ocpd or (ocpd <= 800 and (breaker_for(a, NEC_BREAKERS) or 0) >= ocpd)
        if a < amps or not protects:
            return f"NEC 310.16, {wire.insulation} °C column after derating" if insul[i] * kt * ka < term[i] \
                else column
        small = nec_small_conductor_max(NEC_SIZES[i], copper)
        return "NEC 240.4(D) small-conductor limit" if small is not None and ocpd > small else None

    by_amp, rule = None, None
    for i, s in enumerate(sizes):
        if ampacity_of(i) is None:
            continue
        reason = rejected_by(i)
        if reason is not None:
            rule = reason
            continue
        by_amp = s
        rule = rule or column
        break
    if by_amp is None:
        rule = None
    by_drop = _first_by_drop(sizes, supply, conductor, amps, volts, length, pf, max_drop_percent, False)
    size = None
    if by_amp is not None and by_drop is not None:
        size = by_drop if by_drop.mm2 > by_amp.mm2 else by_amp
    si = -1 if size is None else sizes.index(size)
    steps = [
        f"Continuous load: {_f(amps)} A × 125 % = {_f(design)} A → OCPD {ocpd} A" if continuous
        else f"Non-continuous load {_f(amps)} A → OCPD {ocpd} A",
        f"{wire.label}: derate from the {wire.insulation} °C column, final ampacity limited to the {cap} °C column",
        f"Ambient factor {_f(kt)}, {_NEC_ROW_LABEL[ccc_row]} current-carrying conductors × {_f(ka)}",
    ]
    if by_amp is not None:
        steps.append(f"{by_amp.label}: {_f(ampacity_of(sizes.index(by_amp)), 1)} A after derating, "
                     f"protected by {ocpd} A")
    if by_drop is not None:
        steps.append(f"{by_drop.label} or larger keeps the voltage drop within {_f(max_drop_percent)} %")
    if size is not None:
        steps.append(f"Install {size.label}: the larger of the two")
    not_cont = None
    if continuous:
        nc = cable_size_nec(supply, amps, False, volts, length, conductor, wire, terminals, ambient_index, ccc_row,
                            max_drop_percent, pf)
        not_cont = nc.size if nc else None
    return Sizing(
        breaker=ocpd, derating=kt * ka, steps=steps, by_ampacity=by_amp, by_drop=by_drop, size=size,
        ampacity=None if si < 0 else ampacity_of(si), ampacity_rule=rule, size_if_not_continuous=not_cont,
        drop=None if size is None else voltage_drop(supply, conductor, size.mm2, length, amps, volts, False, pf),
        temp_factor=kt, group_factor=ka,
    )


# ─── Conduit and box fill ────────────────────────────────────────────────────

@dataclass(frozen=True)
class Fill:
    fill_percent: float
    limit_percent: float
    max_conductors: int
    rounded_up: bool = False
    calculated_max: float = 0

    @property
    def passes(self) -> bool:
        return self.rounded_up or self.fill_percent <= self.limit_percent + 1e-9


MAX_COUNT = 999  # the app's own cap on the search below


def conduit_fill(cable_area: float, count: int, raceway_area: float, note7: bool = False) -> Fill:
    """count identical round cables in a raceway; note7 = Chapter 9 Note 7 (same size: .8 or more rounds up)."""
    def calculated(n: int) -> float:
        return nec_fill_limit(n) * raceway_area / cable_area

    def allowed(n: int) -> int:
        c = calculated(n)
        return math.floor(c) + 1 if note7 and c - math.floor(c) >= 0.8 - 1e-9 else math.floor(c + 1e-9)

    limit = nec_fill_limit(count)
    mx = 0
    while mx < MAX_COUNT and mx + 1 <= allowed(mx + 1):
        mx += 1
    fill = count * cable_area / raceway_area * 100
    return Fill(fill, limit * 100, mx,
                rounded_up=fill > limit * 100 + 1e-9 and 1 <= count <= allowed(count),
                calculated_max=0 if mx == 0 else calculated(mx))


def room_for_more(used_area: float, count: int, wire_area: float, raceway_area: float) -> int:
    more = 0
    while more < MAX_COUNT and used_area + (more + 1) * wire_area <= \
            nec_fill_limit(count + more + 1) * raceway_area + 1e-12:
        more += 1
    return more


def smallest_raceway(cable_area: float, count: int, areas: list[float], note7: bool = False) -> int | None:
    for i, a in enumerate(areas):
        if conduit_fill(cable_area, count, a, note7).passes:
            return i
    return None


def circle_area(d: float) -> float:
    return math.pi / 4 * d * d


@dataclass(frozen=True)
class BoxFill:
    allowances: float
    per_conductor: float
    box_volume: float

    @property
    def required(self) -> float:
        return self.allowances * self.per_conductor

    @property
    def fill_percent(self) -> float:
        return 0 if self.box_volume <= 0 else self.required / self.box_volume * 100

    @property
    def passes(self) -> bool:
        return self.required <= self.box_volume + 1e-9

    @property
    def spare(self) -> int:
        return math.floor((self.box_volume - self.required) / self.per_conductor + 1e-9)


def box_fill(conductors: int, clamps: bool, fittings: int, devices: int, grounds: int, per_conductor: float,
             box_volume: float) -> BoxFill:
    """314.16(B): conductors 1 each, clamps 1 in all, fittings 1 each, devices 2 each, grounds 1 for up to four and
    ¼ for each one more (NEC 2023)."""
    g = 0.0 if grounds <= 0 else 1 + ((grounds - 4) * 0.25 if grounds > 4 else 0)
    n = conductors + (1 if clamps else 0) + fittings + 2 * devices + g
    return BoxFill(float(n), per_conductor, box_volume)
