# Lists what a kernel sees when the output of shlydv/one-deal-train-eval is attached as a data source.
import os
root = "/kaggle/input"
n = 0
for d, _, files in os.walk(root):
    for f in files:
        p = os.path.join(d, f)
        if any(k in p for k in ("adapter_config.json", "adapter_model.safetensors", "summary.json", ".zip")) or p.count("/") <= 4:
            print(f"{os.path.getsize(p):>12,}  {p}")
        n += 1
print("files under /kaggle/input:", n)
print("top level:", sorted(os.listdir(root)) if os.path.isdir(root) else "missing")
for d in sorted(os.listdir(root)) if os.path.isdir(root) else []:
    print(" ", d, "->", sorted(os.listdir(os.path.join(root, d)))[:30])
