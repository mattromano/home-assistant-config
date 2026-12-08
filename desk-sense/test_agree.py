"""Tests for agree.py. Synthetic cases always run; real-data replays run when the data files are given:
  python3 test_agree.py [pi_seis.json phone.jsonl]   (pi_seis.json: Influx query result for seis peak)"""
import json, sys
import agree

PI, PH = 3.0, 5.0        # thresholds (mg)


def quiet(t0, n, lvl): return [(t0 + i, lvl) for i in range(n)]


def burst(t0, n, peak, base=1.4):
    return [(t0 + i, peak if 10 <= i < 10 + n else base) for i in range(n + 20)]


ok = True
def expect(name, got, want):
    global ok
    res = "PASS" if (got is not None) == want else "FAIL"
    ok &= res == "PASS"; print(f"{res}  {name}: {got}")


assert agree.threshold(2.00, 2.24) == 3.0 and agree.threshold(3.08, 3.97) == 5.0
expect("quake felt by both, similar size", agree.check(burst(100, 6, 12), burst(100, 6, 15), PI, PH), True)
expect("phone 1 s behind (skew)", agree.check(burst(100, 6, 12), burst(101, 6, 15), PI, PH), True)
expect("Sense HAT only (bump)", agree.check(burst(100, 6, 12), quiet(100, 26, 1.8), PI, PH), False)
expect("phone only (handled)", agree.check(quiet(100, 26, 1.3), burst(100, 6, 900), PI, PH), False)
expect("both, 40 s apart", agree.check(burst(100, 6, 12), burst(140, 6, 15), PI, PH), False)
expect("both, 2 s each (too short)", agree.check(burst(100, 2, 12), burst(100, 2, 15), PI, PH), False)
expect("both, 10 vs 400 mg (not similar)", agree.check(burst(100, 6, 10), burst(100, 6, 400), PI, PH), False)
expect("phone between 3 and 5 mg only", agree.check(burst(100, 6, 4), burst(100, 6, 4.5), PI, PH), False)
dup = burst(100, 6, 15); dup = dup + dup[8:14]                      # a re-sent batch
expect("station 2 s with b_secs=2", agree.check(burst(100, 6, 12), burst(100, 2, 15), PI, PH, b_secs=2), True)
expect("station 1 s with b_secs=2", agree.check(burst(100, 6, 12), burst(100, 1, 15), PI, PH, b_secs=2), False)
expect("re-sent phone rows", agree.check(burst(100, 6, 12), dup, PI, PH), True)

if len(sys.argv) == 3:
    v = json.load(open(sys.argv[1]))["results"][0]["series"][0]["values"]
    pi = [(int(x[0] / 1000), x[1] * 1000) for x in v]
    ph = []
    for l in open(sys.argv[2]):
        try: r = json.loads(l); ph.append((int(r[0]), float(r[1])))
        except Exception: pass
    for name, s, e in [("replay: both moved 12:00-12:07:30", 1796414400, 1796414850),
                       ("replay: 10-min baseline 12:07-12:17", 1796414851, 1796415451),
                       ("replay: all of today since 08:00", 1796400000, 1796420000)]:
        expect(name, agree.check([r for r in pi if s <= r[0] <= e], [r for r in ph if s <= r[0] <= e], PI, PH), False)
print("ALL PASS" if ok else "FAILURES"); sys.exit(0 if ok else 1)
