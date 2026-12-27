# Roadmap

What is worth doing next, most useful first.

**Cap a supplier's share of spend.** Caps are on units. Buyers usually mean money. Spend depends on price breaks and
rebates, so the cap is no longer a plain total and needs its own treatment in the engine.

**The full rule set over several periods.** `plan` applies prices, price breaks, capacity, minimum orders, supplier
capacity, qualification and holding cost. It lists the rules it leaves out: shares, supplier counts, one-off costs,
rebates, portfolio caps and routes.

**Prove the hardest events faster.** Of 1,000 random events with a hostile mix of rules, two were not proven within 10
seconds. Events with hundreds of parts, a cap that binds and a charge per award stop at a gap well under 0.01%. Stronger
bounds for one-off costs would help both.

**Suppliers in columns.** Many quote sheets have a column per supplier. Today they have to be turned into rows first.

## Rules for working on the engine

- `python -m unittest discover -s tests -t .` includes a comparison with brute force. A new rule belongs in that
  generator, or it is not tested. A rounding bug in minimum shares survived a comparison with HiGHS over 1,000 events
  because the generator never produced a minimum share.
- Write no lambdas (`>>`) and rely on no autoloading in `p2clpfd/pl`. SWI-Prolog 10 compiles both on first use, and a
  first use inside `snapshot/1` is undone when it ends.
- `//` rounds toward zero. Use `div` when a negative number may be involved.
