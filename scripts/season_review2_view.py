"""Show a player's review 2 on one seed: for each brand with a renewal offer its goodwill mood, the reply to the
first proposal and the renewal offer against the previous terms (hidden goodwill printed for analysis).

    PYTHONPATH=src python3 scripts/season_review2_view.py --seed 0 --player squeezer
"""
import argparse

from one_deal.season.brand import goodwill_bucket
from one_deal.season.env import SeasonEpisode
from one_deal.season.registry import all_players


class Peek(SeasonEpisode):
    def __init__(self, sc):
        self.shown = False
        super().__init__(sc)

    def _open_review(self):
        super()._open_review()
        if self.review == 2:
            print("REVIEW 2 renewal offers (previous terms -> opening offer):")
            for pid, tk in self.talks.items():
                if tk.renewal:
                    m = self.mem[pid]
                    prev = m.last_deal
                    print(f"  {pid}: last deal surplus share {m.last_surplus:.2f}, goodwill {m.G:+.2f} "
                          f"({goodwill_bucket(m.G)}), reopen {tk.reopen:.2f}; terms w {prev.w:.2f} F {prev.F:,.0f} "
                          f"r {prev.r:.3f} -> offer w {tk.opening.w:.2f} F {tk.opening.F:,.0f} r {tk.opening.r:.3f} "
                          f"(list w {tk.list_terms.w:.2f})")
            self.shown = True

    def step_action(self, pid, action):
        res = super().step_action(pid, action)
        if self.review == 2 and action.get("action") == "propose" and self.talks[pid].renewal \
                and self.talks[pid].k == 1:
            print(f"  first proposal to {pid} in review 2 -> {res.info['kind']}: {res.reply.splitlines()[0][:150]}")
        return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--player", default="squeezer")
    a = ap.parse_args()
    ep = all_players()[a.player](Peek(a.seed))
    print(f"profit {ep.profit():,.0f}")


if __name__ == "__main__":
    main()
