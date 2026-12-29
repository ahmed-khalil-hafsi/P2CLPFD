# Roadmap

What is worth doing next, most useful first.

**The full rule set over several periods.** `plan` applies prices, price breaks, capacity, minimum orders, holding cost,
qualification, rebates and every rule across parts. It lists the rules it leaves out: shares of a part, supplier counts
on a part, one-off costs and award steps. Bundles cannot have periods.

**Prove events with many rebates faster.** With 300 parts and 12 suppliers who each offer two rebate levels, the award
is within 0.2% of the best possible after 20 seconds and 0.002% after 60, but not proven. The bound in `pl/terms.pl` has a gap of about 0.4%
before any branching, and branching closes it slowly.

**Notice limits on spend that leave no room.** At least 30% for a group whose only supplier may have at most 30% is an
equation in whole units. The engine searches for a solution until the time runs out instead of seeing that there is
none.

**Exceptions to more rules.** `exceptions` finds the cheapest places to break a rule on one supplier and one part. It
keeps rules on a supplier's whole award, and a minimum of three or more suppliers on a part.

**Discounts across parts.** "3% off the pumps if we also win the valves" can only be written as a bundle today, which
fixes the volumes on both sides.

## Rules for working on the engine

- `python -m unittest discover -s tests -t .` includes a comparison with brute force. A new rule belongs in that
  generator, or it is not tested. A rounding bug in minimum shares survived a comparison with HiGHS over 1,000 events
  because the generator never produced a minimum share.
- Write no lambdas (`>>`) and rely on no autoloading in `p2clpfd/pl`. SWI-Prolog 10 compiles both on first use, and a
  first use inside `snapshot/1` is undone when it ends.
- `//` rounds toward zero. Use `div` when a negative number may be involved.
