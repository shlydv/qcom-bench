"""sha256 over a canonical dump of generate(seed).public() (minus the history key) and .hidden(),
plus the search series and demand noise, for seeds 0..199. Used to pin that existing numbers never move."""
import hashlib, json
from one_deal.season.scenario import generate

def season_hash(n=200):
    h = hashlib.sha256()
    for s in range(n):
        sc = generate(s)
        pub = {k: v for k, v in sc.public().items() if k != "history"}
        d = {"public": pub, "hidden": sc.hidden(), "search_product": sc.search_product,
             "search_segment": sc.search_segment, "demand_noise": sc.demand_noise}
        h.update(json.dumps(d, sort_keys=True, default=repr).encode())
    return h.hexdigest()

if __name__ == "__main__":
    print(season_hash())
