"""
P2CLPFD: the cheapest award that follows your sourcing rules, with the proof.

    from p2clpfd import Solver

    s = Solver("quotes.csv")
    s.solve()["tco"]                                  # 19534
    s.why("supplier1", "part2")["winning_quote"]      # what would win it
    s.advise()["verdict"]                             # what to do next

The engine is written in Prolog and needs SWI-Prolog 9.0 or newer.
"""

from .errors import DataError, EngineError, P2CLPFDError, SolveTimeout, SwiPrologNotFound
from .solver import Solver

__version__ = "1.0.0"
__all__ = ["DataError", "EngineError", "P2CLPFDError", "Solver", "SolveTimeout", "SwiPrologNotFound"]
