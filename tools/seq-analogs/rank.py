import json, math, statistics as st, sys
R = json.load(open(sys.argv[1]))
ours3 = [r for r in R if r["pool"] == "OURS"][0]; ours2 = [r for r in R if r["pool"] == "OURS2"][0]
R = [r for r in R if not r["pool"].startswith("OURS") and not r["time"].startswith("2026-11-28")]
F = [("logn", 1.0), ("f1", 1.0), ("f5", 1.0), ("bath", 1.0), ("late", 1.5), ("fore", 0.5)]
def vec(r): return dict(logn=math.log10(r["n"] + 1), f1=r["f1"], f5=r["f5"], bath=r["bath"], late=r["late"], fore=r["fore"])
print("OURS step3:", vec(ours3), "n", ours3["n"]); print("OURS step2:", vec(ours2), "n", ours2["n"])
for pool in ("US west/central", "Italy", "New Zealand", "Global M6.5+"):
    P = [r for r in R if r["pool"] == pool and r["n"] >= 3]
    me = vec(ours2 if pool.startswith("Global") else ours3)
    V = [vec(r) for r in P]
    sd = {f: (st.pstdev([v[f] for v in V]) or 1) for f, _ in F}
    for r, v in zip(P, V):
        r["dist"] = math.sqrt(sum(w * ((v[f] - me[f]) / sd[f]) ** 2 for f, w in F))
    P.sort(key=lambda r: r["dist"])
    print(f"\n== {pool}: {len(P)} sequences with 3+ aftershocks (threshold M-{P[0]['step'] if P else '?'}) ==")
    for r in P[:8]:
        print(f"  {r['dist']:.2f}  {r['time'][:10]} M{r['mag']:.1f} {r['place'][:38]:38s} n={r['n']:3d} after d1 {r['f1']:.2f} after d5 {r['f5']:.2f} "
              f"bath {r['bath']:.1f} late {r['late']:.1f} fore {r['fore']} bigger@{r['bigger_within'] if r['bigger_within'] < 99 else '-'}")
    lb = [r for r in P if r["late"] <= me["late"] + 0.05]
    print(f"  late-big as ours or bigger (late gap <= {me['late']:.1f}): {len(lb)} of {len(P)}; of those had an equal/bigger quake within {9.4} d: {sum(1 for r in lb if r['bigger_within'] < 99)}")
