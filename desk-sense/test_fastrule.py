import unittest
from fastrule import check


def quarters(t0, vals): return [(t0 + i * 0.25, v) for i, v in enumerate(vals)]
def phone(t0, vals, lag=0.55): return [(t0 + i * 0.25, v, t0 + i * 0.25 + lag) for i, v in enumerate(vals)]


class T(unittest.TestCase):
    # 12-06 M3.13 (raw replay): Pi quarters from 19:20:55.0, phone the same
    PI_Q = quarters(100.0, [1.7, 1.2, 4.8, 19.9, 13.2, 3.8, 1.9])
    PH_Q = phone(100.0, [1.4, 1.3, 1.3, 9.6, 16.8, 4.3, 2.6])

    def test_quake_fires(self):
        r = check(self.PI_Q, self.PH_Q, 101.4)
        self.assertIsNotNone(r); self.assertEqual(r["t"], 100.5); self.assertEqual(r["pi_peak_mg"], 19.9)

    def test_not_before_phone_arrives(self):
        self.assertIsNone(check(self.PI_Q, self.PH_Q, 101.0))       # the phone's 9.6 mg quarter lands at 101.3

    def test_pi_bump_alone(self):
        self.assertIsNone(check(quarters(100, [1, 21.1, 1.5, 1]), phone(100, [1.5, 1.4, 1.2, 1.3]), 101.0))

    def test_phone_alone(self):
        self.assertIsNone(check(quarters(100, [1.3, 1.2, 1.4, 1.1]), phone(100, [1, 30, 12, 2]), 101.0))

    def test_one_pi_quarter_is_not_enough(self):
        self.assertIsNone(check(quarters(100, [1, 8, 2, 1]), phone(100, [1, 8, 6, 1]), 101.0))

    def test_ratio(self):
        self.assertIsNone(check(quarters(100, [5, 5, 1]), phone(100, [200, 1, 1]), 100.8))

    def test_stale_phone_quarters_ignored(self):
        old = [(90.0, 9.0, 90.5)]                                    # received 10 s ago
        self.assertIsNone(check(quarters(100, [5, 6, 7]), old, 100.6))


if __name__ == "__main__": unittest.main()
