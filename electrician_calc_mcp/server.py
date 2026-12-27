"""Electrician Calc MCP: NEC and IEC wire math as a read-only MCP server (Python MCP SDK 2.x).

    pip install -r requirements.txt && python server.py      # http://127.0.0.1:8000/mcp
    python server.py --stdio                                 # for Claude Desktop, Cursor and other local clients
The Dre Dev MCP host imports this package next to the other apps' servers and mounts build_app() at /electrician-calc.

Pure arithmetic on the user's numbers: nothing is stored, nothing is logged with the inputs, nothing is sent anywhere.
"""
import os
import sys
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import core as e
from .links import AppLinks, WEBSITE_URL, app_links

MAX_AMPS = 10_000
MAX_VOLTS = 100_000
MAX_LENGTH = 100_000  # ft or m: far above any run, low enough that no call can strain the server
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _ro(title: str) -> ToolAnnotations:
    """READ_ONLY with the tool's title: directories (Claude's) read annotations.title."""
    return READ_ONLY.model_copy(update={"title": title})
SAFETY = ("An estimate for planning, not a design approval: the local code edition and amendments, equipment "
          "terminal ratings and the inspector (authority having jurisdiction) decide. Work on live circuits only "
          "if you are qualified to.")

server = MCPServer(
    name="electrician-calc",
    title="Electrician Calc: NEC & IEC Wire Calculator",
    version="0.1.0",
    website_url=WEBSITE_URL,
    instructions=(
        "Electrical wiring math from the NEC (NFPA 70, 2023: AWG, feet, 120/208/240/480 V) and IEC 60364 (mm², "
        "metres, 230/400 V): voltage drop and the smallest wire within the limit, wire and breaker size for a load "
        "and run length with temperature and bundling derating, conduit fill, box fill, and AWG ↔ mm² conversion. "
        "Use the standard the user's country follows (US, Canada-style AWG work: nec; Europe, UK, Asia, Australia: "
        "iec) and ask for the load current, voltage, one-way length or wire size when they are missing rather than "
        "guessing. Give the size with its unit, the breaker, which check decided it, and any warnings. The results "
        "are estimates for planning: the local code edition, terminal ratings and the inspector have the last word."
    ),
)


def _nec_id(text: str) -> str | None:
    """'12', '#12', '12 AWG', '1/0', '00', '250 kcmil', '250 MCM' → the NEC table's id."""
    t = text.strip().lower().replace("awg", "").replace("kcmil", "").replace("mcm", "").replace("ga", "")
    t = t.replace("#", "").replace(" ", "")
    t = {"0": "1/0", "00": "2/0", "000": "3/0", "0000": "4/0"}.get(t, t)
    return t if t in e.NEC_CMIL else None


def _mm2(text: str) -> float | None:
    t = text.strip().lower().replace(",", ".")
    for unit in ("mm²", "mm2", "sq mm", "sqmm", "mm"):
        t = t.replace(unit, "")
    try:
        v = float(t.strip())
    except ValueError:
        return None
    return v if 0 < v < 1e6 and v == v else None


def _gauge(text: str) -> int | None:
    """AWG gauge as the app counts it: 0000 → -3 … 40."""
    t = text.strip().lower().replace("awg", "").replace("#", "").replace(" ", "")
    t = {"1/0": "0", "2/0": "00", "3/0": "000", "4/0": "0000"}.get(t, t)
    if t and set(t) == {"0"} and len(t) <= 4:
        return 1 - len(t)
    if t.isdigit() and 1 <= int(t) <= 40:
        return int(t)
    return None


def _r(x: float, d: int = 2) -> float:
    return round(x, d)


# ─── Voltage drop ────────────────────────────────────────────────────────────

class VoltageDropResult(BaseModel):
    standard: str
    wire: str
    conductor: str
    supply: str
    length: float
    length_unit: str
    drop_volts: float
    drop_percent: float
    voltage_at_load_volts: float
    power_loss_watts: float = Field(description="I²R heat in the conductors")
    limit_percent: float
    within_limit: bool = Field(description="Drop within the limit and (NEC) the wire carries the current; "
                                           "IEC: the drop only, see warnings")
    wire_max_current_amps: float | None = Field(
        None, description="NEC only: Table 310.16 at 75 °C, capped by 240.4(D) for 14–10 AWG, × parallel runs")
    smallest_size_within_limit: str | None = Field(
        description="First standard size that keeps the drop in the limit (and, for NEC, carries the current)")
    max_length_within_limit: float = Field(description="Longest one-way run of this wire at this load, in length_unit")
    motor_start_drop_percent: float | None = None
    steps: list[str]
    warnings: list[str]
    method: str
    safety: str
    more: AppLinks


@server.tool(title="Calculate voltage drop (NEC or IEC)", annotations=_ro("Calculate voltage drop (NEC or IEC)"))
def calculate_voltage_drop(
    wire_size: str = Field(max_length=20, description="NEC: '14', '12 AWG', '1/0', '4/0', '250 kcmil' (18 AWG to "
                                                       "500 kcmil). IEC: mm², e.g. '2.5' or '16 mm²' (0.5 to 300)"),
    amps: float = Field(gt=0, le=MAX_AMPS, allow_inf_nan=False, description="Load current, A"),
    length: float = Field(gt=0, le=MAX_LENGTH, allow_inf_nan=False,
                          description="One-way length of the run (not the loop)"),
    volts: float | None = Field(None, gt=0, le=MAX_VOLTS, allow_inf_nan=False,
                                description="Supply voltage (line-to-line for three phase). Default: NEC 120 V / "
                                            "208 V, IEC 230 V / 400 V, DC 24 V"),
    standard: Literal["nec", "iec"] = Field("nec", description="nec = AWG and feet, iec = mm² and metres"),
    supply: Literal["single", "three", "dc"] = "single",
    conductor: Literal["copper", "aluminum"] = "copper",
    length_unit: Literal["ft", "m"] | None = Field(None, description="Default: ft for NEC, m for IEC"),
    power_factor: float = Field(1, gt=0, le=1, allow_inf_nan=False, description="cos φ of the load (AC only)"),
    parallel_runs: int = Field(1, ge=1, le=10, description="Conductors in parallel per phase"),
    max_drop_percent: float = Field(3, gt=0, le=20, allow_inf_nan=False,
                                    description="Limit: NEC informational note 3 % branch / 5 % total; IEC 60364-5-52 "
                                                "G.52.1 3 % lighting, 5 % other loads"),
    motor_start_multiple: float | None = Field(None, ge=1, le=12, allow_inf_nan=False,
                                               description="For a motor: starting current ÷ running current (6 for "
                                                           "direct-on-line); adds the drop at start"),
) -> VoltageDropResult:
    """Voltage drop in volts and percent, the voltage at the load, the power lost in the wire, the smallest wire
    size that stays within the limit (3 % by default) and the longest run for this wire, for copper or aluminum, DC,
    single-phase or three-phase, in AWG/kcmil and feet (NEC) or mm² and metres (IEC). Formula of IEC 60364-5-52 Annex
    G: ΔU = b · (ρ · L / S · cos φ + x · L · sin φ) · I with b = 2 (DC, single phase) or √3 (three phase), x = 0.08
    mΩ/m, ρ = 0.0225 Ω·mm²/m copper at operating temperature (IEC) or 1.25 × ρ20 (NEC, the same as the K factor
    12.9 Ω·cmil/ft). NEC mode also checks the wire carries the current (Table 310.16 75 °C, 240.4(D))."""
    iec = standard == "iec"
    if iec:
        area = _mm2(wire_size)
        if area not in e.IEC_ALL_SIZES:
            raise ToolError("IEC wire_size must be a standard size in mm²: "
                            + ", ".join(e.fmt_mm2(s) for s in e.IEC_ALL_SIZES) + ".")
        size, sizes = e.metric_size(area), [e.metric_size(s) for s in e.IEC_ALL_SIZES]
    else:
        nid = _nec_id(wire_size)
        if nid is None:
            raise ToolError("NEC wire_size must be 18 AWG to 4/0 AWG or 250–500 kcmil, e.g. '12', '1/0', '250 kcmil'.")
        size, sizes = e.nec_size(nid), [e.nec_size(s) for s in e.NEC_SMALL_SIZES + e.NEC_SIZES]
    unit = length_unit or ("m" if iec else "ft")
    m = length * (e.FEET if unit == "ft" else 1)
    u = volts or (24 if supply == "dc" else (400 if iec else 208) if supply == "three" else (230 if iec else 120))
    pf = 1.0 if supply == "dc" else power_factor
    d = e.voltage_drop(supply, conductor, size.mm2, m, amps, u, iec, pf, parallel_runs)
    if d.volts >= u:
        raise ToolError(f"The drop ({d.volts:.1f} V) is at least the supply voltage: the wire is far too small or "
                        "the run too long for this load. Check the inputs.")

    copper = conductor == "copper"

    def max_current(s: e.Size) -> float | None:
        return None if iec else e.nec_max_current(s.id, copper)

    def carries(s: e.Size) -> bool:
        cap = max_current(s)
        return iec if cap is None else amps <= cap * parallel_runs

    wire_max = max_current(size)
    overloaded = not carries(size)
    ok = d.percent <= max_drop_percent and not overloaded
    minimum = None
    for s in sizes:
        if not carries(s) or (not iec and max_current(s) is None):
            continue
        if e.voltage_drop(supply, conductor, s.mm2, m, amps, u, iec, pf, parallel_runs).percent <= max_drop_percent:
            minimum = s
            break
    z = e.ohms_per_metre(conductor, size.mm2 * parallel_runs, pf, ac=supply != "dc", iec=iec)
    loss = e.cable_loss(supply, conductor, size.mm2, m, amps, iec, parallel_runs)
    longest = e.max_length(supply, conductor, size.mm2 * parallel_runs, amps, u, max_drop_percent, iec, pf)
    start = None
    if motor_start_multiple is not None and supply != "dc":
        # A direct-on-line start: k × I at cos φ ≈ 0.35 (Schneider Electric Electrical Installation Guide, ch. G).
        start = e.voltage_drop(supply, conductor, size.mm2, m, amps * motor_start_multiple, u, iec, 0.35,
                               parallel_runs)
    wire_text = f"{f'{parallel_runs} × ' if parallel_runs > 1 else ''}{size.label} {'Cu' if copper else 'Al'}"
    warnings = []
    if iec:
        warnings.append(f"Voltage drop only: not checked whether the cable can carry {amps:g} A, so no size here is safe "
                        "to install on this result alone. Size it by current-carrying capacity (IEC 60364-5-52) with "
                        "size_wire_for_load.")
    elif wire_max is None:
        warnings.append(f"{wire_text} is not in NEC Table 310.16: it is not permitted for this load.")
    elif overloaded:
        warnings.append(f"{wire_text} is too small for {amps:g} A: it may carry {wire_max * parallel_runs:g} A at "
                        "most (NEC 310.16 75 °C, 240.4(D)).")
    if not ok:
        warnings.append("Even the largest size is not enough: add parallel runs or raise the voltage."
                        if minimum is None else
                        f"Use {minimum.label} or larger: it carries the current and keeps the drop within "
                        f"{max_drop_percent:g} %." if overloaded else
                        f"Use {minimum.label} or larger to stay within {max_drop_percent:g} %.")
    if start is not None and start.percent > 15:
        warnings.append(f"At start the drop reaches {start.percent:.2f} %: above about 15 % the motor may stall and "
                        "lights dip. Use a larger wire or a soft starter.")
    if motor_start_multiple is not None and supply == "dc":
        warnings.append("Motor start drop is for AC supplies only; ignored for DC.")
    b = "√3" if supply == "three" else "2"
    steps = [
        f"ρ = {e.rho_operating(conductor, iec):.4f} Ω·mm²/m at operating temperature, X = 0.08 mΩ/m",
        f"Z = ρ/S·cos φ + X·sin φ = {z * 1000:.3f} mΩ/m",
        f"ΔU = {b} × I × L × Z = {b} × {amps:g} A × {m:.1f} m × {z:.5f} Ω/m = {d.volts:.2f} V",
        f"ΔU% = {d.volts:.2f} / {u:g} × 100 = {d.percent:.2f} %",
    ]
    if not iec:
        steps.append("Wire ampacity: Table 310.16 at the 75 °C column, 240.4(D) for the small sizes; the smallest "
                     "size must carry the load as well")
    if start is not None:
        steps.append(f"Start: {motor_start_multiple:g} × {amps:g} A at cos φ 0.35 → {start.volts:.2f} V = "
                     f"{start.percent:.2f} %")
    return VoltageDropResult(
        standard=standard, wire=wire_text, conductor=conductor, supply=supply, length=length, length_unit=unit,
        drop_volts=_r(d.volts), drop_percent=_r(d.percent), voltage_at_load_volts=_r(d.end_voltage, 1),
        power_loss_watts=_r(loss, 1), limit_percent=max_drop_percent, within_limit=ok,
        wire_max_current_amps=None if wire_max is None else wire_max * parallel_runs,
        smallest_size_within_limit=minimum.label if minimum else None,
        max_length_within_limit=_r(longest / (e.FEET if unit == "ft" else 1), 1),
        motor_start_drop_percent=None if start is None else _r(start.percent),
        steps=steps, warnings=warnings,
        method="IEC 60364-5-52 Annex G with reactance 0.08 mΩ/m; ρ = 0.0225 (Cu) / 0.036 (Al) Ω·mm²/m for IEC, "
               "1.25 × ρ20 for NEC (K = 12.9 Cu, 21.2 Al within 0.5 %). Length is one way; the formula counts the "
               "return path.",
        safety=SAFETY,
        more=app_links("voltage_drop"),
    )


# ─── Wire size ───────────────────────────────────────────────────────────────

NEC_WIRE_NAMES = Literal["nm-b", "uf-b", "thw-thwn", "thhn-thwn-2-xhhw-2", "ser-use-2"]


class WireSizeResult(BaseModel):
    standard: str
    wire_size: str | None = Field(description="Size to install, or null when nothing in the table fits")
    conductor: str
    breaker_amps: int = Field(description="Overcurrent device: NEC 240.6(A) or IEC standard rating")
    load_amps: float
    ampacity_derated_amps: float | None
    derating_factor: float
    size_by_ampacity: str | None
    size_by_voltage_drop: str | None
    governed_by: Literal["ampacity", "voltage_drop", "both"] | None
    basis: list[str] = Field(description="Which check decided the size, with the code rule")
    ampacity_rule: str | None
    voltage_drop_percent: float | None
    voltage_drop_volts: float | None
    voltage_at_load_volts: float | None
    grounding_conductor: str | None = Field(
        description="NEC Table 250.122 (and 250.122(B) when upsized for drop) or IEC 60364-5-54 Table 54.2")
    size_if_not_continuous: str | None = None
    ambient_used: str
    steps: list[str]
    warnings: list[str]
    method: str
    safety: str
    more: AppLinks


@server.tool(title="Size wire and breaker for a load (NEC 310.16 / IEC 60364)", annotations=_ro("Size wire and breaker for a load (NEC 310.16 / IEC 60364)"))
def size_wire_for_load(
    length: float = Field(gt=0, le=MAX_LENGTH, allow_inf_nan=False, description="One-way length of the run"),
    amps: float | None = Field(None, gt=0, le=MAX_AMPS, allow_inf_nan=False, description="Load current, A"),
    kw: float | None = Field(None, gt=0, le=100_000, allow_inf_nan=False,
                             description="Load power in kW, instead of amps (uses voltage and power factor)"),
    volts: float | None = Field(None, gt=0, le=MAX_VOLTS, allow_inf_nan=False,
                                description="Supply voltage, line-to-line for three phase. Default: NEC 120 V / 208 "
                                            "V, IEC 230 V / 400 V"),
    standard: Literal["nec", "iec"] = "nec",
    supply: Literal["single", "three"] = "single",
    length_unit: Literal["ft", "m"] | None = Field(None, description="Default: ft for NEC, m for IEC"),
    power_factor: float = Field(1, gt=0, le=1, allow_inf_nan=False),
    max_drop_percent: float = Field(3, gt=0, le=20, allow_inf_nan=False, description="Voltage drop limit, %"),
    continuous: bool = Field(False, description="NEC: load runs 3 h or more, so OCPD and wire at 125 % "
                                                "(210.19(A)(1)). EV chargers, water heaters: true"),
    conductor: Literal["copper", "aluminum"] = Field("copper", description="IEC tables here are copper only"),
    nec_wire_type: NEC_WIRE_NAMES = Field("nm-b", description="NM-B (Romex) is held to the 60 °C column (334.80); "
                                                              "THHN/THWN-2 in conduit uses 90 °C for derating"),
    terminal_rating_c: Literal[60, 75] = Field(75, description="NEC equipment terminal rating, °C"),
    current_carrying_conductors: int = Field(3, ge=1, le=200,
                                             description="NEC: current-carrying conductors in the raceway or cable "
                                                         "(Table 310.15(C)(1))"),
    install_method: Literal["A1", "A2", "B1", "B2", "C", "E"] = Field(
        "C", description="IEC installation method: A1/A2 in conduit in an insulated wall, B1/B2 conduit or trunking "
                         "on a wall, C clipped direct, E on a perforated tray"),
    insulation: Literal["pvc", "xlpe"] = Field("pvc", description="IEC: PVC 70 °C or XLPE/EPR 90 °C"),
    grouped_circuits: int = Field(1, ge=1, le=20, description="IEC: circuits bunched together (Table B.52.17)"),
    ambient_temp: float = Field(30, ge=-50, le=150, allow_inf_nan=False, description="Ambient temperature"),
    temp_unit: Literal["C", "F"] = "C",
) -> WireSizeResult:
    """Wire size and breaker size for a load by amps (or kW) and distance: NEC 310.16 ampacity with 310.15(B)(1)
    ambient correction and 310.15(C)(1) bundling adjustment, 240.4(D) small-conductor limits, 125 % for continuous
    loads (210.19(A)(1)), 75 °C / 60 °C terminations, NM-B at 60 °C; or IEC 60364-5-52 current-carrying capacity
    (Ib ≤ In ≤ Iz) for installation methods A1–E, PVC or XLPE, with temperature (B.52.14) and grouping (B.52.17)
    factors. Then the wire is upsized until the voltage drop is within the limit, and the result says whether
    ampacity or voltage drop decided it. Also gives the equipment grounding conductor (NEC 250.122) or protective
    conductor (IEC 60364-5-54)."""
    iec = standard == "iec"
    if iec and conductor != "copper":
        raise ToolError("The IEC current-carrying capacity tables here are for copper only; use conductor=copper.")
    u = volts or ((400 if iec else 208) if supply == "three" else (230 if iec else 120))
    if amps is None and kw is None:
        raise ToolError("Give the load as amps or kw.")
    load = amps if amps is not None else e.current_from_power(supply, kw * 1000, u, power_factor)
    unit = length_unit or ("m" if iec else "ft")
    m = length * (e.FEET if unit == "ft" else 1)
    c = ambient_temp if temp_unit == "C" else (ambient_temp - 32) * 5 / 9
    if c > 60:
        raise ToolError("The ambient correction tables end at 60 °C (140 °F).")
    row = next(i for i, t in enumerate(e.AMBIENT_TEMPS) if c <= t + 1e-9)
    warnings: list[str] = []
    if iec:
        ambient = e.AMBIENT_TEMPS[row]
        circuits = next(k for k in e.IEC_GROUP if grouped_circuits <= k)
        r = e.cable_size_iec(supply, load, u, m, install_method, insulation, ambient, circuits, max_drop_percent,
                             power_factor)
        ambient_used = f"{ambient} °C row of Table B.52.14 (next row up from {c:.0f} °C)"
        if circuits != grouped_circuits:
            warnings.append(f"Grouping factor read from the {circuits}-circuit row (next row up in Table B.52.17).")
        limit = e.IEC_BREAKERS[-1]
    else:
        wire = e.NEC_WIRES[nec_wire_type]
        ccc = e.nec_conductor_row(current_carrying_conductors)
        r = e.cable_size_nec(supply, load, continuous, u, m, conductor, wire, terminal_rating_c, row, ccc,
                             max_drop_percent, power_factor)
        lo = "≤ 10" if row == 0 else f"{e.AMBIENT_TEMPS[row] - 4}–{e.AMBIENT_TEMPS[row]}"
        ambient_used = f"{lo} °C row of Table 310.15(B)(1)"
        limit = e.NEC_BREAKERS[-1]
    if r is None:
        raise ToolError(f"Load current {load:.1f} A{' × 1.25' if continuous and not iec else ''} is above the largest "
                        f"breaker in the table ({limit} A). Use parallel conductors or busbar.")
    ground = None
    if r.size is not None:
        if iec:
            ground = f"{e.fmt_mm2(e.iec_pe_by_table(r.size.mm2))} mm² Cu (Table 54.2)"
        elif r.by_ampacity is not None:
            egc = e.nec_egc_upsized(r.breaker, conductor == "copper", r.by_ampacity.id, r.size.id)
            if egc:
                ground = (f"{e.nec_label(egc)} {'Cu' if conductor == 'copper' else 'Al'} "
                          f"(250.122{'(B)' if r.drop_governs else ''})")
    if not iec and r.temp_factor == 0:
        warnings.append("The 60 °C column has no correction factor above 55 °C: this wire type is not permitted "
                        "at this ambient.")
    if r.size is None:
        warnings.append("No single conductor in the table fits. Run parallel cables or shorten the run.")
    elif not iec:
        if nec_wire_type == "nm-b" and e.NEC_SIZES.index(r.size.id) > e.NEC_SIZES.index("2"):
            warnings.append("NM-B is made up to 2 AWG: use SER, or THHN in conduit, for this load.")
        if r.drop_governs and nec_wire_type not in ("thhn-thwn-2-xhhw-2", "thw-thwn") and ground:
            warnings.append(f"Upsized for drop: 250.122(B) grows the ground with the wire, to {ground.split(' (')[0]}"
                            ". The ground inside a cable assembly may be smaller (8/2 and 6/2 NM-B: 10 AWG); ask your "
                            "inspector or run THHN in conduit with that ground.")
        if nec_wire_type == "ser-use-2":
            warnings.append("SER inside thermal insulation is sized at 60 °C (NEC 338.10(B)(4)(a)): choose nm-b to "
                            "size it that way.")
    else:
        warnings.append("Ib ≤ In ≤ Iz satisfied. Check disconnection time (earth fault loop impedance) as well.")
    return WireSizeResult(
        standard=standard, wire_size=r.size.label if r.size else None, conductor=conductor, breaker_amps=r.breaker,
        load_amps=_r(load), ampacity_derated_amps=None if r.ampacity is None else _r(r.ampacity, 1),
        derating_factor=_r(r.derating, 3),
        size_by_ampacity=r.by_ampacity.label if r.by_ampacity else None,
        size_by_voltage_drop=r.by_drop.label if r.by_drop else None,
        governed_by=r.basis, basis=e.size_basis_lines(r, iec, max_drop_percent), ampacity_rule=r.ampacity_rule,
        voltage_drop_percent=None if r.drop is None else _r(r.drop.percent),
        voltage_drop_volts=None if r.drop is None else _r(r.drop.volts),
        voltage_at_load_volts=None if r.drop is None else _r(r.drop.end_voltage, 1),
        grounding_conductor=ground,
        size_if_not_continuous=r.size_if_not_continuous.label if r.size_if_not_continuous else None,
        ambient_used=ambient_used, steps=r.steps, warnings=warnings,
        method=("IEC 60364-5-52 Tables B.52.2–B.52.5 (method E: B.52.10–B.52.13), B.52.14, B.52.17; In from the "
                "standard MCB ratings; drop by Annex G." if iec else
                "NEC 2023: 210.19(A)(1), 240.4(B) and (D), 240.6(A), Table 310.16, 310.15(B)(1) and (C)(1); final "
                "ampacity limited to the wire's and the terminals' column; drop with ρ = 1.25 × ρ20."),
        safety=SAFETY,
        more=app_links("wire_size"),
    )


# ─── Conduit fill ────────────────────────────────────────────────────────────

class ConductorsIn(BaseModel):
    size: str = Field(max_length=20, description="THHN/THWN-2 size: '14', '12 AWG', '1/0', '250 kcmil'")
    count: int = Field(ge=1, le=1000)


class RoomLine(BaseModel):
    size: str
    more_that_fit: int


class ConduitFillResult(BaseModel):
    method: str
    fill_percent: float
    limit_percent: float = Field(description="Chapter 9 Table 1: 53 % one wire, 31 % two, 40 % three or more")
    passes: bool
    permitted_by_note_7: bool = False
    conductors: int
    max_conductors_of_this_size: int | None = Field(
        None, description="When all conductors are one size: the most that fit (Annex C count)")
    room_for_more: list[RoomLine] = []
    smallest_trade_size: str | None = Field(None, description="Smallest conduit of this type that fits them all")
    wire_area: float
    conduit_area: float
    area_unit: str
    steps: list[str]
    warnings: list[str]
    more: AppLinks


@server.tool(title="Calculate conduit fill (NEC Chapter 9)", annotations=_ro("Calculate conduit fill (NEC Chapter 9)"))
def calculate_conduit_fill(
    conductors: list[ConductorsIn] | None = Field(
        None, max_length=6, description="NEC mode: THHN/THWN-2 conductors by size and count, grounds included"),
    conduit_type: Literal["emt", "pvc-40"] = Field("emt", description="EMT or PVC Schedule 40"),
    trade_size: Literal["1/2", "3/4", "1", "1-1/4", "1-1/2", "2", "2-1/2", "3", "3-1/2", "4"] = "3/4",
    cable_diameter_mm: float | None = Field(None, gt=0, le=500, allow_inf_nan=False,
                                            description="Any-cable mode (IEC, multi-core cables): outer Ø, mm"),
    cable_count: int | None = Field(None, ge=1, le=1000, description="Any-cable mode: number of cables"),
    conduit_inner_diameter_mm: float | None = Field(None, gt=0, le=2000, allow_inf_nan=False,
                                                    description="Any-cable mode: conduit inner Ø, mm"),
) -> ConduitFillResult:
    """Conduit fill percent and how many wires fit: THHN/THWN-2 in EMT or PVC Schedule 40 from NEC Chapter 9 Table 1
    (53 % for one wire, 31 % for two, 40 % for three or more), Table 4 (conduit area) and Table 5 (wire area), with
    Note 7 rounding for wires of one size, so the counts equal Annex C Table C.1 (e.g. 16 × 12 AWG or 22 × 14 AWG in
    3/4" EMT). Mixes sizes (circuit wires plus a ground), says how many more fit and the smallest conduit. Or, for
    any round cable (IEC practice), fill from the cable's outer diameter and the conduit's inner diameter in mm."""
    if cable_diameter_mm is not None or cable_count is not None or conduit_inner_diameter_mm is not None:
        if conductors:
            raise ToolError("Give either conductors (NEC THHN mode) or the three diameters (any-cable mode), not both.")
        if None in (cable_diameter_mm, cable_count, conduit_inner_diameter_mm):
            raise ToolError("Any-cable mode needs cable_diameter_mm, cable_count and conduit_inner_diameter_mm.")
        ca, ra = e.circle_area(cable_diameter_mm), e.circle_area(conduit_inner_diameter_mm)
        f = e.conduit_fill(ca, cable_count, ra)
        return ConduitFillResult(
            method="Fill limits of NEC Chapter 9 Table 1, commonly used with IEC installations",
            fill_percent=_r(f.fill_percent, 1), limit_percent=f.limit_percent, passes=f.passes,
            conductors=cable_count, max_conductors_of_this_size=f.max_conductors,
            wire_area=_r(ca * cable_count, 1), conduit_area=_r(ra, 1), area_unit="mm²",
            steps=[f"Fill = n × (π/4)·d² / (π/4)·D² = {cable_count} × {cable_diameter_mm:g}² / "
                   f"{conduit_inner_diameter_mm:g}²", "Limit: 53 % for 1 cable, 31 % for 2, 40 % for 3 or more"],
            warnings=["Long runs and bends need more space: keep below the limit and add draw boxes."],
            more=app_links("conduit_fill"),
        )
    if not conductors:
        raise ToolError("Give conductors (size and count of THHN/THWN-2), or cable_diameter_mm, cable_count and "
                        "conduit_inner_diameter_mm for any cable.")
    lines: dict[str, int] = {}
    for c in conductors:
        nid = _nec_id(c.size)
        if nid not in e.THHN_AREA:
            raise ToolError(f"Unknown THHN size: {c.size}. Use 14 AWG to 4/0 AWG or 250–500 kcmil.")
        lines[nid] = lines.get(nid, 0) + c.count
    n = sum(lines.values())
    total = sum(e.THHN_AREA[s] * k for s, k in lines.items())
    areas = e.RACEWAY_AREA[conduit_type]
    ra = areas[e.TRADE_SIZES.index(trade_size)]
    one_size = len(lines) == 1
    f = e.conduit_fill(total / n, n, ra, note7=one_size)
    smallest = e.smallest_raceway(total / n, n, areas, note7=one_size)
    room = []
    if f.passes:
        for s in lines:
            more = max(0, min(999, f.max_conductors - n)) if one_size else \
                e.room_for_more(total, n, e.THHN_AREA[s], ra)
            room.append(RoomLine(size=e.nec_label(s), more_that_fit=more))
    note7 = one_size and f.calculated_max - int(f.calculated_max) >= 0.8 - 1e-9
    name = e.RACEWAYS[conduit_type]
    parts = " + ".join(f"{k} × {e.THHN_AREA[s]:.4f}" for s, k in lines.items())
    steps = [f"Fill = ({parts}) in² / {ra:.3f} in² = {f.fill_percent:.1f} %",
             "Limit: 53 % for 1 wire, 31 % for 2, 40 % for 3 or more (Chapter 9 Table 1)"]
    if note7:
        steps.append(f"Chapter 9 Note 7: with wires of one size, a count ending in .8 or more rounds up "
                     f"({f.calculated_max:.2f} → {f.max_conductors})")
    if f.passes and not one_size:
        steps.append("Room for more = (limit × raceway area − wire area) / area of one wire, rounded down")
    warnings = []
    if not f.passes:
        warnings.append(f"Over the {f.limit_percent:g} % limit for {n} conductors in {trade_size}\" {name}.")
    if n >= 5:
        warnings.append("If more than 3 of these carry current, each wire carries less (310.15(C)(1)): check the "
                        "ampacity before you add a circuit.")
    return ConduitFillResult(
        method=f"NEC Chapter 9 Tables 1, 4 and 5, Note 7; THHN/THWN-2 in {trade_size}\" {name}",
        fill_percent=_r(f.fill_percent, 1), limit_percent=f.limit_percent, passes=f.passes,
        permitted_by_note_7=f.rounded_up, conductors=n,
        max_conductors_of_this_size=f.max_conductors if one_size else None, room_for_more=room,
        smallest_trade_size=None if smallest is None else f"{e.TRADE_SIZES[smallest]}\" {name}",
        wire_area=round(total, 4), conduit_area=ra, area_unit="in²", steps=steps, warnings=warnings,
        more=app_links("conduit_fill"),
    )


# ─── Box fill ────────────────────────────────────────────────────────────────

class BoxFillResult(BaseModel):
    required_volume_in3: float
    box_volume_in3: float
    fill_percent: float
    passes: bool
    volume_allowances: float
    volume_per_conductor_in3: float
    room_for_more_conductors: int | None
    smallest_metal_box: str | None = Field(description="Smallest Table 314.16(A) metal box that holds it")
    steps: list[str]
    warnings: list[str]
    more: AppLinks


@server.tool(title="Calculate electrical box fill (NEC 314.16)", annotations=_ro("Calculate electrical box fill (NEC 314.16)"))
def calculate_box_fill(
    box_volume_in3: float = Field(gt=0, le=10_000, allow_inf_nan=False,
                                  description="Box volume in cubic inches: stamped inside plastic boxes; metal 4 in "
                                              "square × 1½ in = 21, × 2⅛ in = 30.3. Add a ring's marked volume"),
    largest_wire: str = Field("12", max_length=20, description="Largest conductor in the box, 18 to 6 AWG"),
    insulated_conductors: int = Field(ge=0, le=500,
                                      description="Hots and neutrals entering the box (a wire passing through once "
                                                  "counts 1, pigtails 0)"),
    devices: int = Field(0, ge=0, le=100, description="Switches and receptacles on a yoke: 2 each"),
    ground_wires: int = Field(0, ge=0, le=500, description="Equipment grounding conductors: 1 for up to four, "
                                                           "¼ each beyond"),
    fixture_studs_hickeys: int = Field(0, ge=0, le=100),
    internal_clamps: bool = Field(False, description="Internal cable clamps: one allowance for all"),
) -> BoxFillResult:
    """NEC 314.16 box fill: volume allowances (each insulated conductor 1, all internal clamps 1, each fixture stud
    or hickey 1, each device yoke 2, equipment grounds 1 for up to four plus ¼ for each additional, NEC 2023) times
    the Table 314.16(B)(1) volume per conductor of the largest wire (14 AWG 2.00 in³, 12 AWG 2.25 in³, 10 AWG 2.50
    in³), against the box volume. Says whether it fits, how many more wires fit and the smallest metal box of Table
    314.16(A) that holds it."""
    nid = _nec_id(largest_wire)
    if nid not in e.BOX_VOLUME_PER_CONDUCTOR:
        raise ToolError("largest_wire must be 18, 16, 14, 12, 10, 8 or 6 AWG (Table 314.16(B)(1)).")
    if insulated_conductors + devices + ground_wires + fixture_studs_hickeys == 0 and not internal_clamps:
        raise ToolError("Nothing in the box: give insulated_conductors and the rest.")
    per = e.BOX_VOLUME_PER_CONDUCTOR[nid]
    f = e.box_fill(insulated_conductors, internal_clamps, fixture_studs_hickeys, devices, ground_wires, per,
                   box_volume_in3)
    smallest = next((b for b in e.METAL_BOXES if b[1] >= f.required - 1e-9), None)
    g = ground_wires
    steps = [f"Conductors: {insulated_conductors} × 1"]
    if internal_clamps:
        steps.append("Internal cable clamps: 1")
    if fixture_studs_hickeys:
        steps.append(f"Fixture studs and hickeys: {fixture_studs_hickeys} × 1")
    if devices:
        steps.append(f"Devices: {devices} × 2")
    if g:
        steps.append(f"Equipment grounds: {'1 + ' + str(g - 4) + ' × ¼' if g > 4 else '1'}")
    steps.append(f"Volume = {f.allowances:g} × {per:.2f} = {f.required:.2f} in³ (Table 314.16(B))")
    warnings = []
    if not f.passes:
        warnings.append(f"Too full for the {box_volume_in3:g} in³ box. " + (
            "Split the splices between two boxes." if smallest is None else
            f"Use a {smallest[0]} box, or add an extension ring and count its volume."))
    return BoxFillResult(
        required_volume_in3=_r(f.required), box_volume_in3=box_volume_in3, fill_percent=_r(f.fill_percent, 1),
        passes=f.passes, volume_allowances=f.allowances, volume_per_conductor_in3=per,
        room_for_more_conductors=f.spare if f.passes else None,
        smallest_metal_box=None if smallest is None else f"{smallest[0]} ({smallest[1]:g} in³)",
        steps=steps, warnings=warnings, more=app_links("box_fill"),
    )


# ─── AWG ↔ mm² ───────────────────────────────────────────────────────────────

class ConversionResult(BaseModel):
    conversion: str
    input: str
    result: str
    area_mm2: float | None = None
    diameter_mm: float | None = Field(None, description="Solid conductor diameter")
    circular_mils: float | None = None
    next_metric_size_mm2: float | None = Field(None, description="Next standard metric size up (IEC)")
    next_awg_size: str | None = Field(None, description="Next AWG / kcmil size at least as large")
    steps: list[str]
    note: str | None = None
    more: AppLinks


@server.tool(title="Convert wire gauge: AWG, kcmil and mm²; aluminum ↔ copper", annotations=_ro("Convert wire gauge: AWG, kcmil and mm²; aluminum ↔ copper"))
def convert_wire_size(
    conversion: Literal["awg_to_mm2", "mm2_to_awg", "kcmil_to_mm2", "aluminum_to_copper", "copper_to_aluminum"],
    size: str = Field(max_length=20, description="awg_to_mm2: '12', '4/0' or '0000'; mm2_to_awg and the aluminum ↔ "
                                                 "copper swaps: mm², e.g. '2.5'; kcmil_to_mm2: e.g. '250'"),
) -> ConversionResult:
    """AWG to mm² and mm² to AWG (d = 0.127 mm × 92^((36 − n) / 39), A = π/4 · d²), kcmil (MCM) to mm² (1 kcmil =
    0.5067 mm²), with the next standard size in the other system (IEC metric sizes 0.5–300 mm², AWG 24 to 4/0 and
    NEC kcmil). Also the aluminum size equal in resistance to a copper one and back (ρ20 0.028264 vs 0.017241
    Ω·mm²/m), rounded up to the next standard size, for the same voltage drop and losses."""
    if conversion == "awg_to_mm2":
        g = _gauge(size)
        if g is None:
            raise ToolError("size must be an AWG gauge from 0000 (4/0) to 40, e.g. '12' or '2/0'.")
        a = e.awg_to_mm2(g)
        nxt = e.metric_at_least(a)
        return ConversionResult(
            conversion=conversion, input=e.awg_label(g), result=f"{a:.3f} mm²", area_mm2=_r(a, 3),
            diameter_mm=_r(e.awg_diameter_mm(g), 3), circular_mils=round(a / e.MM2_PER_CMIL),
            next_metric_size_mm2=nxt,
            steps=["d = 0.127 mm × 92^((36 − n) / 39)", "A = π/4 × d²"],
            note=None if nxt else "Over 300 mm², the largest standard metric size here.",
            more=app_links("awg_convert"),
        )
    if conversion == "kcmil_to_mm2":
        try:
            k = float(size.lower().replace("kcmil", "").replace("mcm", "").strip())
        except ValueError:
            raise ToolError("size must be a number of kcmil, e.g. '250'.")
        if not 1 <= k <= 5000:
            raise ToolError("kcmil must be between 1 and 5000.")
        a = k * 1000 * e.MM2_PER_CMIL
        return ConversionResult(
            conversion=conversion, input=f"{k:g} kcmil", result=f"{a:.1f} mm²", area_mm2=_r(a, 2),
            circular_mils=k * 1000, next_metric_size_mm2=e.metric_at_least(a),
            steps=["1 kcmil = 1000 circular mils = 0.5067 mm²"], more=app_links("awg_convert"),
        )
    area = _mm2(size)
    if area is None or area > 5000:
        raise ToolError("size must be a cross-section in mm² up to 5000, e.g. '2.5'.")
    if conversion == "mm2_to_awg":
        g = e.awg_at_least(area)
        kc = None if g is not None else next((s for s in e.NEC_SIZES if e.nec_mm2(s) >= area - 1e-6), None)
        nxt = e.awg_label(g) if g is not None else (e.nec_label(kc) if kc else None)
        return ConversionResult(
            conversion=conversion, input=f"{area:g} mm²", result=nxt or "over 500 kcmil",
            area_mm2=_r(e.awg_to_mm2(g), 3) if g is not None else (_r(e.nec_mm2(kc), 2) if kc else None),
            circular_mils=round(area / e.MM2_PER_CMIL), next_awg_size=nxt,
            steps=["Next common gauge whose area is at least the given mm² (AWG 24 to 4/0, then NEC kcmil)"],
            note="Ampacity differs between standards: size the wire with size_wire_for_load.",
            more=app_links("awg_convert"),
        )
    to_cu = conversion == "aluminum_to_copper"
    frm, to = ("aluminum", "copper") if to_cu else ("copper", "aluminum")
    exact = area * e.RHO20[to] / e.RHO20[frm]
    nxt = e.metric_at_least(exact)
    return ConversionResult(
        conversion=conversion, input=f"{area:g} mm² {frm}",
        result=f"{nxt:g} mm² {to}" if nxt else "over 300 mm²", area_mm2=_r(exact, 2), next_metric_size_mm2=nxt,
        steps=[f"S_{to} = S_{frm} × ρ_{to} / ρ_{frm} = {area:g} × {e.RHO20[to]} / {e.RHO20[frm]} = {exact:.2f} mm²",
               "Rounded up to the next standard size"],
        note="Equal resistance keeps voltage drop and losses. Aluminum carries about 78 % of the current of copper "
             "of the same size; join Al and Cu only with rated bimetal connectors.",
        more=app_links("awg_convert"),
    )


# Plain-text routes next to /mcp: the OpenAI domain check and a health check for the proxy and uptime monitors.
from starlette.requests import Request
from starlette.responses import PlainTextResponse


@server.custom_route("/.well-known/openai-apps-challenge", methods=["GET"])
async def openai_apps_challenge(request: Request) -> PlainTextResponse:
    token = os.environ.get("OPENAI_APPS_CHALLENGE", "").strip()
    return PlainTextResponse(token, status_code=200 if token else 404)


@server.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def build_app():
    """PUBLIC_HOST (e.g. mcp.zhukovskyi.space) is the Host the proxy passes; other hosts are refused (DNS rebinding
    protection). Without it only localhost works."""
    from mcp.server.transport_security import TransportSecuritySettings

    port = os.environ.get("PORT", "8000")
    hosts = ["127.0.0.1", f"127.0.0.1:{port}", "localhost", f"localhost:{port}"]
    origins = ["https://chatgpt.com", "https://chat.openai.com", "https://platform.openai.com", "https://claude.ai"]
    origins += [o.strip() for o in os.environ.get("EXTRA_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    public = os.environ.get("PUBLIC_HOST", "").strip()
    if public:
        hosts.append(public)
        origins.append(f"https://{public}")
    security = TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)
    app = server.streamable_http_app(stateless_http=True, json_response=True, transport_security=security,
                                     host=os.environ.get("HOST", "127.0.0.1"),
                                     streamable_http_path=os.environ.get("MCP_PATH", "/mcp"))
    return NoStreamOnGet(app)  # .app is the inner Starlette app; the multi-server host starts its lifespan


class NoStreamOnGet:
    """Stateless JSON server: GET on the MCP path answers 405 at once instead of holding an event stream open."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"].rstrip("/").endswith("/mcp"):
            await PlainTextResponse("MCP endpoint: send JSON-RPC with POST.", status_code=405,
                                    headers={"Allow": "POST"})(scope, receive, send)
            return
        await self.app(scope, receive, send)


def main():
    if "--stdio" in sys.argv:
        server.run("stdio")
    else:
        import uvicorn

        uvicorn.run(build_app(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                    proxy_headers=True, forwarded_allow_ips="127.0.0.1", access_log=True)
