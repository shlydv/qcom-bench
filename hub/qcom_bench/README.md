# qcom-bench (v2) — Verifiers v1 Environment Suite

Unified `verifiers` v1 package covering all **6 QCom-Bench v2 variants** across **4 operational pillars**:

1. `one-deal` — single-product supplier negotiation
2. `styles` — supplier negotiation with 5 hidden brand styles
3. `shelf` — single-cycle multi-brand shelf assortment
4. `season` — 6-period assortment, renewals, goodwill, and ordering
5. `demand` — 6-period user demand, 4-way telemetry, promo fatigue, gap onboarding, dynamic pricing
6. `warehouse` — 8-cycle dark-store dual-zone capacity, FEFO aging, lateral transfers, markdowns

`hub/supplier_negotiation/` remains untouched for backwards compatibility.

## Validate
```bash
uv pip install -e hub/qcom_bench
vf-validate qcom_bench --taskset.variant demand -n 5 --runtime.type subprocess -c 2
```
