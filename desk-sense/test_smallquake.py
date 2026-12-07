import random, unittest
import smallquake as sq


def noise(t0, t1, level, seed):
    rnd = random.Random(seed)
    return [(t, level * (0.8 + 0.4 * rnd.random())) for t in range(t0, t1)]


def bump(rows, t, x, w=0):
    return [(s, p * x if abs(s - t) <= w else p) for s, p in rows]


class T(unittest.TestCase):
    T0, Q = 1000, 1400

    def base(self):
        return noise(self.T0, 1450, 0.035, 1), noise(self.T0, 1450, 0.02, 2), noise(self.T0, 1460, 1.3, 3)

    def test_quiet(self):
        self.assertIsNone(sq.check(*self.base(), now=1450))

    def test_lax_alone_is_not_enough(self):
        lf, pdr, hat = self.base()
        self.assertIsNone(sq.check(bump(lf, self.Q, 30), pdr, hat, now=1450))

    def test_magnitude(self):
        lf, pdr, hat = self.base()
        lf = bump(lf, self.Q, 6)                       # first wave at Q, then the main jolt 3 s later
        lf = [(s, 1.5 if s == self.Q + 3 else p) for s, p in lf]
        r = sq.check(lf, bump(pdr, self.Q + 2, 3), hat, now=1450)
        self.assertEqual((r["dist_from"], r["sp_s"], r["lf_peak_mg"]), ("s-p", 3, 1.5))
        self.assertAlmostEqual(r["mag"], 0.68 + 0.176 + 1.11 * 1.217, places=1)   # log10(1.5), log10(16.5 km)

    def test_waits_for_the_main_jolt(self):
        lf, pdr, hat = self.base()
        lf = [x for x in bump(lf, self.Q, 20) if x[0] < self.Q + 5]    # LAX fire rows stop 5 s after the spike
        self.assertIsNone(sq.check(lf, bump(pdr, self.Q + 2, 3), hat, now=1450))

    def test_big_lax_and_pdr(self):
        lf, pdr, hat = self.base()
        r = sq.check(bump(lf, self.Q, 20), bump(pdr, self.Q + 2, 3), hat, now=1450)
        self.assertEqual((r["t"], r["why"]), (self.Q, "lax-fire big"))

    def test_small_lax_needs_office_pi(self):
        lf, pdr, hat = self.base()
        lf, pdr = bump(lf, self.Q, 6), bump(pdr, self.Q, 2.5)
        self.assertIsNone(sq.check(lf, pdr, hat, now=1450))
        r = sq.check(lf, pdr, bump(hat, self.Q + 1, 2.2), now=1450)
        self.assertEqual(r["why"], "office pi")

    def test_waits_for_pdr_rows(self):
        lf, pdr, hat = self.base()
        lf, pdr = bump(lf, self.Q, 20), bump(pdr, self.Q, 3)
        self.assertIsNone(sq.check(lf, [r for r in pdr if r[0] < self.Q + 3], hat, now=1450))

    def test_cooldown(self):
        lf, pdr, hat = self.base()
        lf, pdr = bump(lf, self.Q, 20), bump(pdr, self.Q, 3)
        self.assertIsNone(sq.check(lf, pdr, hat, now=1450, last_t=self.Q - 30))


if __name__ == "__main__":
    unittest.main()
