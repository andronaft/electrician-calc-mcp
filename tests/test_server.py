"""Control values from the Electrician Calc app's own tests (test/electrical_test.dart, nec_test.dart,
governing_factor_test.dart, wire_size_test.dart, conduit_fill_test.dart, conduit_tables_test.dart, box_fill_test.dart)
and the site's worked example, through the MCP client the way ChatGPT or Claude would call the tools.
Run: python -m unittest discover tests"""
import asyncio
import unittest

from electrician_calc_mcp import core as e


def call(tool, args):
    from mcp import Client

    from electrician_calc_mcp import server

    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(tool, args)

    r = asyncio.run(run())
    return (not r.is_error, r.structured_content if not r.is_error else r.content[0].text)


# Annex C Table C.1, THHN / THWN-2 in EMT, 1/2" to 4" (conduit_tables_test.dart).
ANNEX_C1 = {
    "14": [12, 22, 35, 61, 84, 138, 241, 364, 476, 608],
    "12": [9, 16, 26, 45, 61, 101, 176, 266, 347, 443],
    "10": [5, 10, 16, 28, 38, 63, 111, 167, 219, 279],
    "8": [3, 6, 9, 16, 22, 36, 64, 96, 126, 161],
    "6": [2, 4, 7, 12, 16, 26, 46, 69, 91, 116],
    "4": [1, 2, 4, 7, 10, 16, 28, 43, 56, 71],
    "3": [1, 1, 3, 6, 8, 13, 24, 36, 47, 60],
    "2": [1, 1, 3, 5, 7, 11, 20, 30, 40, 51],
    "1": [1, 1, 1, 4, 5, 8, 15, 22, 29, 37],
    "1/0": [1, 1, 1, 3, 4, 7, 12, 19, 25, 32],
    "2/0": [0, 1, 1, 2, 3, 6, 10, 16, 20, 26],
    "3/0": [0, 1, 1, 1, 3, 5, 8, 13, 17, 22],
    "4/0": [0, 1, 1, 1, 2, 4, 7, 11, 14, 18],
}


def nec(amps, feet, continuous=False, wire="thhn-thwn-2-xhhw-2", ambient_index=4, ccc=3):
    return e.cable_size_nec("single", amps, continuous, 240, feet * 0.3048, "copper", e.NEC_WIRES[wire], 75,
                            ambient_index, ccc, 3)


class Core(unittest.TestCase):
    def test_nec_k_factor(self):
        # electrical_test.dart: VD = 2·K·I·L / cmil, K = 12.9 Cu / 21.2 Al, 12 AWG, 16 A, 100 ft, within 0.5 %.
        for c, k in (("copper", 12.9), ("aluminum", 21.2)):
            d = e.voltage_drop("single", c, 6530 * e.MM2_PER_CMIL, 30.48, 16, 120, iec=False)
            self.assertAlmostEqual(d.volts / (2 * k * 16 * 100 / 6530), 1, delta=0.005)

    def test_governing_factor(self):
        # governing_factor_test.dart and nec_test.dart.
        self.assertEqual(nec(40, 20).size.label, "8 AWG")
        self.assertTrue(e.size_basis_lines(nec(24, 10, ambient_index=6, ccc=6), False, 3)[0].startswith(
            "Ampacity governs (NEC 310.16, 90 °C column after derating)."))
        self.assertIn("240.4(D)", nec(20, 10).ampacity_rule)
        r = nec(50, 130)
        self.assertEqual((r.by_ampacity.label, r.size.label, r.basis), ("8 AWG", "6 AWG", "voltage_drop"))
        self.assertEqual(nec(50, 130, wire="nm-b").basis, "both")
        raised = nec(48, 30, continuous=True)
        self.assertEqual((raised.size.label, raised.breaker, raised.size_if_not_continuous.label),
                         ("6 AWG", 60, "8 AWG"))

    def test_annex_c_130_cells(self):
        emt = e.RACEWAY_AREA["emt"]
        for size, row in ANNEX_C1.items():
            for i, book in enumerate(row):
                got = e.conduit_fill(e.THHN_AREA[size], 3, emt[i], note7=True).max_conductors
                self.assertEqual(got, book, f"{size} in {e.TRADE_SIZES[i]}")

    def test_egc_250_122_b(self):
        self.assertEqual(e.nec_egc_upsized(20, True, "12", "8"), "8")
        self.assertEqual(e.nec_egc_upsized(60, True, "6", "3"), "6")
        self.assertEqual(e.nec_egc_upsized(60, True, "6", "6"), "10")


class Tools(unittest.TestCase):
    def test_voltage_drop_nec_site_example(self):
        # Site worked example: 20 A on 12 AWG copper, 120 V, 100 ft → 7.94 V, 6.6 %; 8 AWG is the first under 3 %.
        ok, r = call("calculate_voltage_drop", {"wire_size": "12 AWG", "amps": 20, "length": 100, "volts": 120})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["drop_volts"], 7.94, delta=0.01)
        self.assertAlmostEqual(r["drop_percent"], 6.6, delta=0.05)
        self.assertFalse(r["within_limit"])
        self.assertEqual(r["smallest_size_within_limit"], "8 AWG")
        self.assertIn("utm_source=mcp", r["more"]["google_play"])

    def test_voltage_drop_iec(self):
        # electrical_test.dart: 2 × 16 A × 25 m × 0.0225 / 2.5 mm² = 7.2 V = 3.13 %; max length at that % is 25 m.
        ok, r = call("calculate_voltage_drop", {"standard": "iec", "wire_size": "2.5 mm²", "amps": 16, "length": 25,
                                                "volts": 230, "max_drop_percent": 3.1304347826})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["drop_volts"], 7.2, places=6)
        self.assertAlmostEqual(r["drop_percent"], 3.13, places=2)
        self.assertAlmostEqual(r["max_length_within_limit"], 25, delta=0.05)
        self.assertAlmostEqual(r["power_loss_watts"], 115.2, places=1)

    def test_voltage_drop_iec_says_capacity_is_not_checked(self):
        # 1.5 mm² on 60 A over 2 m drops 1.6 %: within the limit, and a fire. Method C, PVC carries 19.5 A.
        ok, r = call("calculate_voltage_drop", {"standard": "iec", "wire_size": "1.5", "amps": 60, "length": 2})
        self.assertTrue(ok, r)
        self.assertTrue(any("can carry 60 A" in w and "size_wire_for_load" in w for w in r["warnings"]), r["warnings"])

    def test_voltage_drop_unlisted_aluminum(self):
        # Table 310.16 has no 14 AWG aluminum: never within the limit, whatever the drop.
        ok, r = call("calculate_voltage_drop", {"wire_size": "14", "amps": 60, "length": 5, "conductor": "aluminum"})
        self.assertTrue(ok, r)
        self.assertFalse(r["within_limit"])
        self.assertIn("310.16", r["warnings"][0])
        self.assertEqual(r["smallest_size_within_limit"], "4 AWG")

    def test_voltage_drop_overloaded_wire(self):
        # 14 AWG on 20 A: NEC 240.4(D) allows 15 A, whatever the drop.
        ok, r = call("calculate_voltage_drop", {"wire_size": "14", "amps": 20, "length": 10})
        self.assertTrue(ok, r)
        self.assertFalse(r["within_limit"])
        self.assertEqual(r["wire_max_current_amps"], 15)
        self.assertEqual(r["smallest_size_within_limit"], "12 AWG")

    def test_wire_size_range_on_nm_b(self):
        # wire_size_test.dart: 40 A range, 240 V, 60 ft, NM-B → 8 AWG on 40 A, 10 AWG ground; continuous → 50 A.
        ok, r = call("size_wire_for_load", {"amps": 40, "volts": 240, "length": 60})
        self.assertTrue(ok, r)
        self.assertEqual((r["wire_size"], r["breaker_amps"]), ("8 AWG", 40))
        self.assertTrue(r["grounding_conductor"].startswith("10 AWG Cu"))
        ok, r = call("size_wire_for_load", {"amps": 40, "volts": 240, "length": 60, "continuous": True})
        self.assertEqual(r["breaker_amps"], 50)
        ok, r = call("size_wire_for_load", {"amps": 150, "volts": 240, "length": 30})
        self.assertIn("NM-B is made up to 2 AWG: use SER, or THHN in conduit, for this load.", r["warnings"])

    def test_wire_size_iec(self):
        # electrical_test.dart: 30 A, 400 V three phase, B1, PVC, 40 °C, 3 circuits → In 32 A, 16 mm², Iz 41.4 A.
        ok, r = call("size_wire_for_load", {"standard": "iec", "supply": "three", "amps": 30, "volts": 400,
                                            "length": 5, "install_method": "B1", "ambient_temp": 40,
                                            "grouped_circuits": 3, "max_drop_percent": 5})
        self.assertTrue(ok, r)
        self.assertEqual((r["wire_size"], r["breaker_amps"]), ("16 mm²", 32))
        self.assertAlmostEqual(r["ampacity_derated_amps"], 68 * 0.87 * 0.70, delta=0.05)
        # 25 A, 30 m, method C, 5 %: drop governs, 4 mm², 3.67 %.
        ok, r = call("size_wire_for_load", {"standard": "iec", "amps": 25, "length": 30, "max_drop_percent": 5})
        self.assertEqual((r["size_by_ampacity"], r["wire_size"], r["governed_by"]), ("2.5 mm²", "4 mm²",
                                                                                    "voltage_drop"))
        self.assertAlmostEqual(r["voltage_drop_percent"], 3.67, delta=0.01)

    def test_conduit_fill_mixed_sizes(self):
        # conduit_fill_test.dart: three 10 AWG and a 12 AWG ground in 1/2" EMT → 25.2 %, 2 more 10 or 3 more 12.
        ok, r = call("calculate_conduit_fill", {"trade_size": "1/2", "conductors": [
            {"size": "10", "count": 3}, {"size": "12 AWG", "count": 1}]})
        self.assertTrue(ok, r)
        self.assertEqual(r["fill_percent"], 25.2)
        self.assertEqual(r["wire_area"], 0.0766)
        self.assertEqual({x["size"]: x["more_that_fit"] for x in r["room_for_more"]}, {"10 AWG": 2, "12 AWG": 3})

    def test_conduit_fill_note_7(self):
        # 22 × 14 AWG THHN in 3/4" EMT: 40.04 %, permitted by Note 7; smallest EMT 3/4".
        ok, r = call("calculate_conduit_fill", {"conductors": [{"size": "14", "count": 22}]})
        self.assertTrue(ok, r)
        self.assertTrue(r["passes"] and r["permitted_by_note_7"])
        self.assertEqual(r["max_conductors_of_this_size"], 22)
        self.assertEqual(r["smallest_trade_size"], '3/4" EMT')
        # Any-cable mode: two 10.5 mm cables in a 27.8 mm tube, 28.5 %, under 31 %.
        ok, r = call("calculate_conduit_fill", {"cable_diameter_mm": 10.5, "cable_count": 2,
                                                "conduit_inner_diameter_mm": 27.8})
        self.assertTrue(ok and r["passes"], r)
        self.assertEqual(r["limit_percent"], 31)

    def test_box_fill(self):
        # box_fill_test.dart: 4 wires + 2 for a receptacle + 1 for the grounds = 7 × 2.25 = 15.75 in³ in 18 in³.
        ok, r = call("calculate_box_fill", {"box_volume_in3": 18, "largest_wire": "12", "insulated_conductors": 4,
                                            "devices": 1, "ground_wires": 2})
        self.assertTrue(ok, r)
        self.assertEqual(r["required_volume_in3"], 15.75)
        self.assertTrue(r["passes"])
        self.assertEqual(r["room_for_more_conductors"], 1)

    def test_convert(self):
        # electrical_test.dart: 12 AWG = 3.309 mm² → next metric 4 mm²; 2.5 mm² → 12 AWG; 4 mm² Al ≈ 2.44 → 2.5 Cu.
        ok, r = call("convert_wire_size", {"conversion": "awg_to_mm2", "size": "12"})
        self.assertTrue(ok, r)
        self.assertEqual((r["area_mm2"], r["next_metric_size_mm2"]), (3.309, 4))
        ok, r = call("convert_wire_size", {"conversion": "awg_to_mm2", "size": "4/0"})
        self.assertAlmostEqual(r["area_mm2"], 107.2, delta=0.1)
        ok, r = call("convert_wire_size", {"conversion": "mm2_to_awg", "size": "2.5"})
        self.assertEqual(r["next_awg_size"], "12 AWG")
        ok, r = call("convert_wire_size", {"conversion": "aluminum_to_copper", "size": "4"})
        self.assertEqual((r["area_mm2"], r["next_metric_size_mm2"]), (2.44, 2.5))

    def test_limits(self):
        for args in ({"wire_size": "12", "amps": float("inf"), "length": 10},
                     {"wire_size": "12", "amps": float("nan"), "length": 10},
                     {"wire_size": "12", "amps": 20, "length": 1e12},
                     {"wire_size": "x" * 500, "amps": 20, "length": 10},
                     {"wire_size": "12", "amps": 20, "length": 10, "power_factor": 1.5}):
            ok, _ = call("calculate_voltage_drop", args)
            self.assertFalse(ok, args)
        ok, msg = call("calculate_voltage_drop", {"wire_size": "13 AWG", "amps": 20, "length": 10})
        self.assertFalse(ok)
        self.assertIn("NEC wire_size", msg)  # the reason reaches the model, not just "Error executing tool"
        ok, msg = call("size_wire_for_load", {"length": 10})
        self.assertFalse(ok)
        self.assertIn("amps or kw", msg)
        ok, msg = call("size_wire_for_load", {"amps": 5000, "length": 10})
        self.assertFalse(ok)
        self.assertIn("largest breaker", msg)
        ok, _ = call("calculate_conduit_fill", {"conductors": [{"size": "12", "count": 1}] * 7})
        self.assertFalse(ok)
        ok, msg = call("calculate_conduit_fill", {})
        self.assertFalse(ok)
        self.assertIn("conductors", msg)
        ok, _ = call("calculate_box_fill", {"box_volume_in3": float("inf"), "insulated_conductors": 2})
        self.assertFalse(ok)
        ok, msg = call("calculate_box_fill", {"box_volume_in3": 18, "insulated_conductors": 0})
        self.assertFalse(ok)
        ok, _ = call("convert_wire_size", {"conversion": "mm2_to_awg", "size": "nan"})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
