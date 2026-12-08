import random, unittest
from quakecheck import window_score, verdict, station_gate, classify


def noise(t0, t1, base, seed=1):
    r = random.Random(seed); return {t: base * (0.8 + 0.6 * r.random()) for t in range(t0, t1)}


class T(unittest.TestCase):
    def test_noise_scores_about_one(self):
        d = noise(0, 1000, 1.3); s = window_score(d, 900, 940)
        self.assertLess(s["snr"], 1.5); self.assertEqual(verdict(s["snr"]), "not felt")

    def test_quake_stands_out(self):
        d = noise(0, 1000, 1.3)
        for t in range(905, 915): d[t] = 6.0
        s = window_score(d, 900, 940); self.assertGreaterEqual(s["snr"], 3); self.assertEqual(verdict(s["snr"]), "felt")

    def test_gaps(self):
        d = {t: 1.0 for t in range(0, 1000) if not 900 <= t < 930}
        self.assertIsNone(window_score(d, 900, 940))
        self.assertIsNone(window_score({t: 1.0 for t in range(890, 1000)}, 900, 940))   # no noise history

    def test_gate(self):
        quiet = {"lax": {"peak_mg": 0.17, "noise_mg": 0.07, "snr": 2.4, "noise_p95": 2.0}}
        self.assertIsNotNone(station_gate(2.0, quiet))                    # M1.3 at 110 km: stations far below our noise
        loud = {"lax": {"peak_mg": 3.0, "noise_mg": 0.07, "snr": 40, "noise_p95": 2.0}}
        self.assertIsNone(station_gate(2.0, loud))
        self.assertIsNone(station_gate(2.0, {"lax": None}))               # no station data: our verdict stands


    def test_classify(self):
        own_felt = {"peak_mg": 38.5, "noise_mg": 1.5, "snr": 26.1}
        own_weak = {"peak_mg": 3.0, "noise_mg": 1.5, "snr": 2.0}          # used to be "faint": mostly background
        loud = {"lax": {"peak_mg": 17.7, "noise_mg": 0.04, "snr": 400}, "pdr": None}
        quiet = {"lax": {"peak_mg": 0.05, "noise_mg": 0.04, "snr": 1.2}}
        self.assertEqual(classify(own_felt, loud), ("felt", None))
        v, why = classify(own_weak, loud); self.assertEqual(v, "faint"); self.assertIn("lax", why)
        self.assertEqual(classify(own_weak, quiet), ("not felt", None))
        self.assertEqual(classify(own_weak, {"lax": None}), ("not felt", None))   # no station data: not felt
        v, why = classify({"peak_mg": 5, "noise_mg": 1.5, "snr": 3.3}, {"lax": {"peak_mg": 0.1, "noise_mg": 0.04, "snr": 2.5}})
        self.assertEqual(v, "not felt"); self.assertIn("under", why)              # gate: stations far below our noise


if __name__ == "__main__": unittest.main()
