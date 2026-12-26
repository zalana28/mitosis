"""EVOLVE — a genetic search whose individuals are live machines (v21).

  genome      GENES genes. A gene moves `amount` from `src` to `dst` and pays a `fee`
              to the house (account 0). The same statements run as SQL inside a VM.
  fitness     fees in the house — but only if the organism is viable
  lethal      an account would be overdrawn (SQLite's own CHECK constraint refuses the
              write) or ends below the solvency floor (a business rule)

Operators:
  crossover   each locus is inherited from parent A or parent B. The controller builds
              each parent's gamete from its *live* image minus the genes not inherited,
              and the zygote is born from `mitosis.meiosis.merge3` + a compare-and-swap
              patch on a fork of the ancestor.
  mutation    one locus changes; the change is expressed as real inverse + forward
              transfers, so the database can veto it.

`Search` owns the only RNG and draws in a fixed order that depends on nothing but the
seed and the viability verdicts, so the offline verifier can replay the whole experiment.
"""
from __future__ import annotations

import random
import statistics
from typing import Any, Callable

GENES = 8
ACCOUNTS = 1024
GENE_ACCOUNTS = 128          # genes only move money between the first accounts: collisions are what kill
FLOOR = 30_000
HOUSE = 0
AMOUNT_MIN, AMOUNT_MAX = 10_000, 60_000
RATE_MIN, RATE_MAX = 0.01, 0.20
MUTATIONS = ("amount", "amount", "fee", "replace")
LIVE_SEED = "MITOSIS/EVOLVE/v1/2026-12-26"
SWEEP_SEEDS = 400


def initial_balance(account: int) -> int:
    return 0 if account == 0 else 100_000 + (account * 37) % 1000     # account 0 is the house: it starts empty


def initial_balances() -> dict[int, int]:
    return {i: initial_balance(i) for i in range(ACCOUNTS)}


def random_gene(rng: random.Random) -> dict[str, int]:
    src = rng.randrange(1, GENE_ACCOUNTS)
    dst = rng.randrange(1, GENE_ACCOUNTS)
    if dst == src:
        dst = (dst % (GENE_ACCOUNTS - 1)) + 1
    amount = rng.randrange(AMOUNT_MIN, AMOUNT_MAX + 1)
    return {"src": src, "dst": dst, "amount": amount, "fee": round(amount * rng.uniform(RATE_MIN, RATE_MAX))}


def random_genome(rng: random.Random) -> list[dict[str, int]]:
    return [random_gene(rng) for _ in range(GENES)]


def transfers(gene: dict[str, int]) -> list[list[int]]:
    return [[gene["src"], gene["dst"], gene["amount"]], [gene["src"], HOUSE, gene["fee"]]]


def image(balances0: dict[int, int], genome: list[dict[str, int]]) -> dict[int, int]:
    """The ledger a genome adds up to, with no checks — what a compare-and-swap patch writes."""
    out = dict(balances0)
    for gene in genome:
        out[gene["src"]] -= gene["amount"] + gene["fee"]
        out[gene["dst"]] += gene["amount"]
        out[HOUSE] += gene["fee"]
    return out


def express(balances0: dict[int, int], genome: list[dict[str, int]]) -> tuple[dict[int, int] | None, str | None]:
    """Genes expressed in order as guarded SQL statements — how a founder is born in a VM."""
    out = dict(balances0)
    for locus, gene in enumerate(genome):
        for src, dst, amount in transfers(gene):
            if out[src] - amount < 0:
                return None, f"CHECK constraint failed: account {src} would be overdrawn (gene {locus})"
            out[src] -= amount
            out[dst] += amount
    return out, None


def develop(balances0: dict[int, int], zygote: list[dict[str, int]], mutation: dict[str, Any]) -> tuple[dict[int, int] | None, str | None]:
    """How a child is born in a VM: a patch writes the merged image (the database judges the
    whole image at once), then the mutation runs as guarded inverse + forward statements."""
    out = image(balances0, zygote)
    if any(v < 0 for v in out.values()):
        return None, "CHECK constraint failed: the merged image is impossible (an account below zero)"
    for src, dst, amount in mutation_transfers(mutation["before"], mutation["after"]):
        if out[src] - amount < 0:
            return None, f"CHECK constraint failed: account {src} would be overdrawn by the mutation"
        out[src] -= amount
        out[dst] += amount
    return out, None


def evaluate(balances0: dict[int, int], genome: list[dict[str, int]], *, zygote: list[dict[str, int]] | None = None,
             mutation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fitness and viability. Founders and the baseline are expressed gene by gene; a child
    (zygote + mutation given) develops from the merged image. Both paths are exactly what
    the live controller does inside the VM."""
    if zygote is None or mutation is None:
        balances, error = express(balances0, genome)
    else:
        balances, error = develop(balances0, zygote, mutation)
    if error:
        return {"balances": None, "fitness": None, "valid": False, "lethal": "database", "reason": error}
    below = sorted(a for a, b in balances.items() if a != HOUSE and b < FLOOR)
    if below:
        return {"balances": None, "fitness": None, "valid": False, "lethal": "floor",
                "reason": f"{len(below)} account(s) below the floor of {FLOOR}: {below[:4]}"}
    return {"balances": balances, "fitness": balances[HOUSE], "valid": True, "lethal": None, "reason": None}


def verdict_of(balances0: dict[int, int], ind: dict[str, Any]) -> dict[str, Any]:
    """The oracle for one individual of a `Search`, by its kind."""
    if ind["kind"] in ("founder", "baseline"):
        return evaluate(balances0, ind["genome"])
    return evaluate(balances0, ind["genome"], zygote=ind["zygote"], mutation=ind["mutation"])


def crossover_loci(rng: random.Random) -> list[bool]:
    return [rng.random() < 0.5 for _ in range(GENES)]     # True = inherited from parent A


def mutate(genome: list[dict[str, int]], rng: random.Random) -> tuple[list[dict[str, int]], dict[str, Any]]:
    """Change one locus. The RNG draws the same number of values whatever the genome is."""
    locus = rng.randrange(GENES)
    kind = rng.choice(MUTATIONS)
    old = genome[locus]
    new = dict(old)
    if kind == "amount":
        new["amount"] = max(1, round(old["amount"] * rng.uniform(0.7, 1.3)))
        new["fee"] = round(new["amount"] * old["fee"] / old["amount"])
    elif kind == "fee":
        new["fee"] = round(old["amount"] * rng.uniform(RATE_MIN, RATE_MAX))
    else:
        new = random_gene(rng)
    child = [dict(g) for g in genome]
    child[locus] = new
    return child, {"locus": locus, "kind": kind, "before": old, "after": new}


def mutation_transfers(old: dict[str, int], new: dict[str, int]) -> list[list[int]]:
    """Undo the old gene, then express the new one — real SQL the database may refuse."""
    return [[old["dst"], old["src"], old["amount"]], [HOUSE, old["src"], old["fee"]], *transfers(new)]


def gamete(live: dict[int, int], genome: list[dict[str, int]], inherited: list[bool]) -> dict[int, int]:
    """A parent's live image minus the genes the child does not inherit."""
    out = dict(live)
    for gene, keep in zip(genome, inherited):
        if keep:
            continue
        out[gene["src"]] += gene["amount"] + gene["fee"]
        out[gene["dst"]] -= gene["amount"]
        out[HOUSE] -= gene["fee"]
    return out


class Search:
    """The experiment as a sequence of batches to evaluate, driven by one seeded RNG.

    The caller evaluates each individual — live in a VM or with `evaluate` offline — and
    hands the verdicts back. Same seed + same verdicts = same genomes, masks and mutations.
    Batches: founders (generation 1), the random-search baseline, then one children batch
    per generation; an empty batch means the experiment is over.
    """

    def __init__(self, seed: str, *, generations: int = 8, population: int = 8) -> None:
        if generations < 2 or population < 2:
            raise ValueError("a search needs at least two generations and a population of two")
        self.seed, self.generations, self.population = seed, generations, population
        self.rng = random.Random(seed)
        self.individuals: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        self.founders: list[dict[str, Any]] = []
        self.baseline: list[dict[str, Any]] = []
        self.current: list[dict[str, Any]] = []
        self.parents: list[dict[str, Any]] = []
        self.phase = "founders"
        self.generation = 1

    def _batch(self, kind: str, genomes: list[list[dict[str, int]]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
        batch = []
        for genome, meta in zip(genomes, extra):
            ind = {"id": len(self.individuals), "generation": self.generation, "kind": kind, "genome": genome, **meta}
            self.individuals.append(ind)
            batch.append(ind)
        self.pending = batch
        return batch

    def next_batch(self, results: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Evaluate the returned batch and pass the verdicts back; an empty list means done."""
        if results is not None:
            for ind, r in zip(self.pending, results):
                ind.update(fitness=r["fitness"], valid=r["valid"], lethal=r.get("lethal"), reason=r.get("reason"))
        if self.phase == "founders":
            self.phase, self.generation = "baseline", 1
            self.founders = self._batch("founder", [random_genome(self.rng) for _ in range(self.population)], [{} for _ in range(self.population)])
            return self.pending
        if self.phase == "baseline":
            self.phase, self.generation = "children", 2
            n = self.population * self.generations
            self.baseline = self._batch("baseline", [random_genome(self.rng) for _ in range(n)], [{} for _ in range(n)])
            return self.pending
        if self.phase != "children":
            return []
        # (mu + lambda): the two parents compete with their own children for the next round
        parents = self._select(self.founders if self.generation == 2 else [*self.parents, *self.current])
        if parents is None:
            # extinct: a fresh random population, drawn exactly like any other extinction
            self.current = self._batch("founder", [random_genome(self.rng) for _ in range(self.population)], [{"extinction": True} for _ in range(self.population)])
        else:
            self.parents = parents
            a, b = parents
            genomes, extra = [], []
            for _ in range(self.population):
                mask = crossover_loci(self.rng)
                zygote = [dict(a["genome"][i] if mask[i] else b["genome"][i]) for i in range(GENES)]
                genome, mutation = mutate(zygote, self.rng)
                genomes.append(genome)
                extra.append({"parents": [a["id"], b["id"]], "inherited_from_a": mask, "zygote": zygote, "mutation": mutation})
            self.current = self._batch("child", genomes, extra)
        self.generation += 1
        if self.generation > self.generations:
            self.phase = "done"
        return self.pending

    def _select(self, population: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        viable = sorted((x for x in population if x["valid"]), key=lambda x: (-x["fitness"], x["id"]))
        return viable[:2] if len(viable) >= 2 else None

    def summary(self) -> dict[str, Any]:
        def best(pool: list[dict[str, Any]]) -> dict[str, Any] | None:
            return max((x for x in pool if x["valid"]), key=lambda x: (x["fitness"], -x["id"]), default=None)

        evolved = [x for x in self.individuals if x["kind"] in ("founder", "child")]
        baseline = [x for x in self.individuals if x["kind"] == "baseline"]
        champ, random_best = best(evolved), best(baseline)
        per_generation = []
        for g in range(1, self.generations + 1):
            pool = [x for x in evolved if x["generation"] == g]
            top = best(pool)
            per_generation.append({"generation": g, "viable": sum(1 for x in pool if x["valid"]),
                                   "best_fitness": top["fitness"] if top else None})
        return {
            "seed": self.seed, "generations": self.generations, "population": self.population, "genes": GENES,
            "evaluated": {"evolved": len(evolved), "baseline": len(baseline)},
            "champion": champ and {"id": champ["id"], "generation": champ["generation"], "fitness": champ["fitness"]},
            "random_search_best": random_best and {"id": random_best["id"], "fitness": random_best["fitness"]},
            "lethal": {k: sum(1 for x in self.individuals if x["lethal"] == k) for k in ("database", "floor")},
            "viable": sum(1 for x in self.individuals if x["valid"]), "per_generation": per_generation,
        }


def simulate(seed: str, *, generations: int = 8, population: int = 8) -> dict[str, Any]:
    """The whole experiment offline, with the oracle in place of the machines."""
    search = Search(seed, generations=generations, population=population)
    balances0 = initial_balances()
    batch = search.next_batch(None)
    while batch:
        batch = search.next_batch([verdict_of(balances0, ind) for ind in batch])
    return search.summary()


def offline_sweep(seeds: int = SWEEP_SEEDS) -> dict[str, Any]:
    """How often evolution beats random search at an equal budget, over `seeds` offline runs.

    The live run is one seed of this sweep; this is the honest version of "it works".
    """
    wins = ties = losses = 0
    margins: list[float] = []
    for k in range(seeds):
        r = simulate(f"MITOSIS/EVOLVE/v1/{k}")
        champ, best = r["champion"], r["random_search_best"]
        if champ is None and best is None:
            ties += 1
        elif best is None:
            wins += 1
        elif champ is None:
            losses += 1
        elif champ["fitness"] > best["fitness"]:
            wins += 1
            margins.append(champ["fitness"] - best["fitness"])
        elif champ["fitness"] == best["fitness"]:
            ties += 1
        else:
            losses += 1
            margins.append(champ["fitness"] - best["fitness"])
    return {"seeds": seeds, "evolved_wins": wins, "ties": ties, "random_wins": losses,
            "median_margin": statistics.median(margins) if margins else None}
