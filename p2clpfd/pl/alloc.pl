:- module(alloc, [optimize/5, entry/6, entry_cost/3, block_min/4]).

/** <module> Exact allocation optimizer

The numeric core. It knows nothing about parts, suppliers or CSV files: it
sees *blocks* of integer quantities that must each add up to a demand, and
*rows* that cap (or floor) totals across blocks.

    block(Id, Demand, NMin, NMax, Entries, Nested)
        Quantities, one per entry, summing to Demand. Between NMin and NMax
        of them are non-zero. Nested = [T-Max, ...]: entries whose period is
        later than T may total at most Max (used by the multi-period model).

    e(Class, Period, Zero, Modes, Lo, Hi, Rate, Base)
        One quantity. Zero is `z` if it may be 0, `nz` if it must be active.
        Modes = [m(Lo,Hi,Price,Fixed), ...] in increasing order: an active
        quantity X lies in one mode and costs Price*X + Fixed. The last four
        fields are the linear relaxation Base + Rate*X over Lo..Hi, always
        at or below the true cost. Built by entry/6.

    row(Sense, Bound, Classes)
        The total over every entry in Classes is =< Bound (le) or >= (ge).

Everything is integer arithmetic, so "optimal" means optimal.

How it works, in three layers:

  1. *One block* (block_min/4). Relax each entry to its line, fill demand
     cheapest-first, and branch only where the relaxed answer breaks a rule
     (below a minimum order, wrong price break, too few suppliers).
     The work does not depend on how many units are bought.

  2. *Rows that do not bind* cost nothing: solve every block alone; if the
     rows happen to hold, that is the optimum.

  3. *Rows that bind* get a price. Charging Lambda per unit on a full row
     separates the blocks again, and for any Lambda the separated optimum is
     a proven lower bound. A small linear program over the answers seen so
     far (column generation) finds the best Lambda; repair/6 turns the
     answers into a legal award; and branching closes whatever gap is left.
     Rows here are always nested or disjoint, which makes the problem with
     modes fixed a network flow, so whole-unit answers come for free.
*/

:- set_prolog_flag(optimise, true).
:- use_module(library(lists)).
:- use_module(library(apply)).
:- use_module(library(pairs)).

%% ------------------------------------------------------------------ %%
%%  Entries                                                            %%
%% ------------------------------------------------------------------ %%

%! entry(+Class, +Period, +Zero, +Modes, -Entry, -Ok) is det.
%  Ok is false when the entry can take no value at all.
entry(J, T, Zero, Modes, e(J,T,Zero,Modes,Lo,Hi,Rate,Base), Ok) :-
    (   Modes == []
    ->  Lo = 0, Hi = 0, Rate = 0, Base = 0,
        ( Zero == z -> Ok = true ; Ok = false )
    ;   Ok = true,
        Modes = [m(L0,_,_,_)|_],
        last(Modes, m(_,Hi,_,_)),
        (   Zero == nz, Modes = [m(_,_,P,F)]
        ->  Lo = L0, Rate = P, Base = F
        ;   ( Zero == z -> Lo = 0 ; Lo = L0 ),
            relax_modes(Modes, inf, Rate, 0, Base)
        )
    ).

relax_modes([], R, R, B, B).
relax_modes([m(_,Hi,P,F)|Ms], R0, R, B0, B) :-
    (   F >= 0
    ->  R1 is P + F // Hi, B1 = B0
    ;   R1 = P, B1 is min(B0, F)
    ),
    ( R0 == inf -> R2 = R1 ; R2 is min(R0, R1) ),
    relax_modes(Ms, R2, R, B1, B).

%! entry_cost(+Entry, +X, -Cost) is semidet.
%  True cost of quantity X; fails when X is not allowed.
entry_cost(e(_,_,z,_,_,_,_,_), 0, C) :- !, C = 0.
entry_cost(e(_,_,_,Modes,_,_,_,_), X, C) :-
    X > 0,
    mode_costs(Modes, X, inf, C),
    C \== inf.

mode_costs([], _, C, C).
mode_costs([m(L,H,P,F)|Ms], X, C0, C) :-
    (   X < L
    ->  C = C0
    ;   X =< H
    ->  C1 is P*X + F,
        ( C0 == inf -> C2 = C1 ; C2 is min(C0, C1) ),
        mode_costs(Ms, X, C2, C)
    ;   mode_costs(Ms, X, C0, C)
    ).

%% ------------------------------------------------------------------ %%
%%  One block                                                          %%
%% ------------------------------------------------------------------ %%

%! block_min(+Block, +Prices, -Cost, -Xs) is semidet.
%  Cheapest quantities for one block when every unit of class J also pays
%  arg(J, Prices). Cost includes that charge. Fails if none is legal.
block_min(block(_,D,NMin,NMax,Es,Nested), Pi, Cost, Xs) :-
    node(Es, D, NMin, NMax, Nested, Pi, Node),
    search(Node, D, NMin, NMax, Nested, Pi, none, best(Cost, Xs)).

%  node(LB, Es, Xs, Branch): Branch is `exact` when the relaxed answer is
%  legal at its relaxed cost, else where to split.
node(Es0, D, NMin, NMax, Nested, Pi, node(LB, Es, Xs, Branch)) :-
    count_rules(Es0, NMin, NMax, Es),
    fill(Es, D, Nested, Pi, Xs, Marg, LB0),
    assess(Es, Xs, Pi, 0, Active, 0, Gap, 1, none, Where),
    (   Active < NMin
    ->  Short is NMin - Active,
        activation(Es, Xs, 1, Pi, Marg, Incs0),
        keysort(Incs0, Incs),
        take_sum(Short, Incs, 0, Extra),
        LB is LB0 + max(0, Extra),
        Incs = [_-I|_],
        Branch = on(I, count)
    ;   Active > NMax
    ->  LB = LB0,
        smallest_optional(Es, Xs, 1, none, I),
        Branch = on(I, count)
    ;   Where == none
    ->  LB = LB0, Branch = exact
    ;   LB = LB0, Branch = on(Where, Gap)
    ).

%  Supplier-count propagation: with exactly NMin candidates left, all of
%  them are in; with NMax already in, everyone else is out.
count_rules(Es, 0, NMax, Es) :- NMax >= 1000, !.
count_rules(Es0, NMin, NMax, Es) :-
    tally(Es0, 0, In, 0, May),
    In =< NMax,
    Can is In + May,
    Can >= NMin,
    (   May =:= 0 -> Es = Es0
    ;   In =:= NMax -> maplist(close_entry, Es0, Es)
    ;   Can =:= NMin -> maplist(force_entry, Es0, Es)
    ;   Es = Es0
    ).

tally([], I, I, M, M).
tally([e(_,_,Z,Ms,_,_,_,_)|Es], I0, I, M0, M) :-
    (   Z == nz -> I1 is I0+1, M1 = M0
    ;   Ms == [] -> I1 = I0, M1 = M0
    ;   I1 = I0, M1 is M0+1
    ),
    tally(Es, I1, I, M1, M).

close_entry(E, E1) :-
    E = e(J,T,Z,_,_,_,_,_),
    ( Z == nz -> E1 = E ; entry(J, T, z, [], E1, _) ).
force_entry(E, E1) :-
    E = e(J,T,Z,Ms,_,_,_,_),
    ( Z == z, Ms \== [] -> entry(J, T, nz, Ms, E1, _) ; E1 = E ).

%! fill(+Entries, +Demand, +Nested, +Prices, -Xs, -Marginal, -LB) is semidet.
%  Minimum of the relaxation: everyone at Lo, then cheapest rate first.
fill(Es, D, Nested, Pi, Xs, Marg, LB) :-
    rates(Es, Pi, D, Rem, 0, LB0, Keys0),
    Rem >= 0,
    keysort(Keys0, Keys),
    (   Nested == []
    ->  pour(Keys, Rem, LB0, LB, Marg)
    ;   nested_room(Nested, Es, Room),
        pour_nested(Keys, Rem, Room, LB0, LB, Marg)
    ),
    xs(Keys0, Xs).

rates([], _, Rem, Rem, LB, LB, []).
rates([e(J,T,_,_,Lo,Hi,R0,B)|Es], Pi, D0, D, LB0, LB, [R-x(Lo,Hi,T,_)|Ks]) :-
    arg(J, Pi, P),
    R is R0 + P,
    D1 is D0 - Lo,
    LB1 is LB0 + B + R*Lo,
    rates(Es, Pi, D1, D, LB1, LB, Ks).

pour([], 0, LB, LB, 0).
pour([R-x(Lo,Hi,_,X)|Ks], Rem, LB0, LB, Marg) :-
    Room is Hi - Lo,
    (   Rem =< Room
    ->  X is Lo + Rem,
        LB is LB0 + R*Rem,
        Marg = R,
        at_lo(Ks)
    ;   X = Hi,
        Rem1 is Rem - Room,
        LB1 is LB0 + R*Room,
        pour(Ks, Rem1, LB1, LB, Marg)
    ).

at_lo([]).
at_lo([_-x(Lo,_,_,Lo)|Ks]) :- at_lo(Ks).

xs([], []).
xs([_-x(_,_,_,X)|Ks], [X|Xs]) :- xs(Ks, Xs).

%  Nested caps: greedy stays optimal because the caps form a chain.
nested_room([], _, []).
nested_room([T-Max|Ns], Es, [T-Left|Rs]) :-
    later_lo(Es, T, 0, Used),
    Left is Max - Used,
    Left >= 0,
    nested_room(Ns, Es, Rs).

later_lo([], _, U, U).
later_lo([e(_,T1,_,_,Lo,_,_,_)|Es], T, U0, U) :-
    ( T1 > T -> U1 is U0 + Lo ; U1 = U0 ),
    later_lo(Es, T, U1, U).

pour_nested([], 0, _, LB, LB, 0).
pour_nested([R-x(Lo,Hi,T,X)|Ks], Rem, Room, LB0, LB, Marg) :-
    chain_room(Room, T, Rem, Most),
    Take is min(Most, Hi - Lo),
    X is Lo + Take,
    LB1 is LB0 + R*Take,
    Rem1 is Rem - Take,
    chain_take(Room, T, Take, Room1),
    (   Rem1 =:= 0
    ->  at_lo(Ks), LB = LB1, Marg = R
    ;   pour_nested(Ks, Rem1, Room1, LB1, LB, Marg)
    ).

chain_room([], _, M, M).
chain_room([T-L|Rs], T1, M0, M) :-
    ( T1 > T -> M1 is min(M0, L) ; M1 = M0 ),
    chain_room(Rs, T1, M1, M).
chain_take([], _, _, []).
chain_take([T-L|Rs], T1, N, [T-L1|Out]) :-
    ( T1 > T -> L1 is L - N ; L1 = L ),
    chain_take(Rs, T1, N, Out).

%  Compare the relaxed answer with the real rules; remember the worst
%  offender. Gap `illegal` (not in any mode) outranks any cost gap.
assess([], [], _, A, A, G, G, _, W, W).
assess([E|Es], [X|Xs], Pi, A0, A, G0, G, I, W0, W) :-
    E = e(_,_,Z,Ms,_,_,R,B),
    (   X =:= 0, Z == z
    ->  A1 = A0, G1 = G0, W1 = W0
    ;   A1 is A0 + 1,
        (   Z == nz, Ms = [_]
        ->  G1 = G0, W1 = W0
        ;   mode_costs(Ms, X, inf, C),
            (   C == inf
            ->  ( G0 == illegal -> G1 = G0, W1 = W0 ; G1 = illegal, W1 = I )
            ;   ( Z == z -> D is C - R*X ; D is C - R*X - B ),
                (   G0 \== illegal, D > G0
                ->  G1 = D, W1 = I
                ;   G1 = G0, W1 = W0
                )
            )
        )
    ),
    I1 is I + 1,
    assess(Es, Xs, Pi, A1, A, G1, G, I1, W1, W).

%  Least extra cost of switching on each idle entry, given the marginal
%  price of a unit. By duality the sum of the cheapest few is a valid
%  addition to the bound.
activation([], [], _, _, _, []).
activation([e(J,_,Z,Ms,_,_,_,_)|Es], [X|Xs], I, Pi, Marg, Out) :-
    (   X =:= 0, Z == z, Ms \== []
    ->  arg(J, Pi, P),
        Shift is P - Marg,
        cheapest_start(Ms, Shift, inf, Inc),
        Out = [Inc-I|Out1]
    ;   Out = Out1
    ),
    I1 is I + 1,
    activation(Es, Xs, I1, Pi, Marg, Out1).

cheapest_start([], _, C, C).
cheapest_start([m(L,H,P,F)|Ms], Shift, C0, C) :-
    R is P + Shift,
    ( R >= 0 -> C1 is F + R*L ; C1 is F + R*H ),
    ( C0 == inf -> C2 = C1 ; C2 is min(C0, C1) ),
    cheapest_start(Ms, Shift, C2, C).

take_sum(0, _, S, S) :- !.
take_sum(N, [I-_|Is], S0, S) :-
    S1 is S0 + I, N1 is N - 1,
    take_sum(N1, Is, S1, S).

smallest_optional([], [], _, B, I) :- B = _-I.
smallest_optional([e(_,_,Z,_,_,_,_,_)|Es], [X|Xs], N, B0, I) :-
    (   Z == z, X > 0, ( B0 == none -> true ; B0 = Y-_, X < Y )
    ->  B1 = X-N
    ;   B1 = B0
    ),
    N1 is N + 1,
    smallest_optional(Es, Xs, N1, B1, I).

%  Depth-first, better bound first.
search(node(LB, Es, Xs, Branch), D, NMin, NMax, Ne, Pi, B0, B) :-
    (   B0 = best(U,_), LB >= U
    ->  B = B0
    ;   Branch == exact
    ->  B = best(LB, Xs)
    ;   try_as_is(Es, Xs, NMin, NMax, Pi, B0, B1),
        Branch = on(I, _),
        nth1(I, Xs, X),
        split_at(I, Es, X, EsA, EsB),
        ( EsA \== none, node(EsA, D, NMin, NMax, Ne, Pi, NA) -> true ; NA = none ),
        ( EsB \== none, node(EsB, D, NMin, NMax, Ne, Pi, NB) -> true ; NB = none ),
        ordered(NA, NB, N1, N2),
        search_opt(N1, D, NMin, NMax, Ne, Pi, B1, B2),
        search_opt(N2, D, NMin, NMax, Ne, Pi, B2, B)
    ),
    B \== none.

search_opt(none, _, _, _, _, _, B, B) :- !.
search_opt(N, D, NMin, NMax, Ne, Pi, B0, B) :-
    ( search(N, D, NMin, NMax, Ne, Pi, B0, B1) -> B = B1 ; B = B0 ).

ordered(none, B, B, none) :- !.
ordered(A, none, A, none) :- !.
ordered(A, B, N1, N2) :-
    A = node(LA,_,_,_), B = node(LB,_,_,_),
    ( LB < LA -> N1 = B, N2 = A ; N1 = A, N2 = B ).

%  The relaxed quantities may be legal at a higher true cost: that is an
%  incumbent for free.
try_as_is(Es, Xs, NMin, NMax, Pi, B0, B) :-
    (   true_cost(Es, Xs, Pi, 0, C, 0, A),
        A >= NMin, A =< NMax,
        ( B0 = best(U,_) -> C < U ; true )
    ->  B = best(C, Xs)
    ;   B = B0
    ).

true_cost([], [], _, C, C, A, A).
true_cost([E|Es], [X|Xs], Pi, C0, C, A0, A) :-
    entry_cost(E, X, CX),
    arg(1, E, J), arg(J, Pi, P),
    C1 is C0 + CX + P*X,
    ( X > 0 -> A1 is A0 + 1 ; A1 = A0 ),
    true_cost(Es, Xs, Pi, C1, C, A1, A).

%! split_at(+I, +Entries, +X, -Low, -High) is det.
%  Partition entry I's options around X. Every legal value is in exactly
%  one side, and each side is strictly smaller.
split_at(I, Es, X, EsA, EsB) :-
    I0 is I - 1,
    length(Pre, I0),
    append(Pre, [E|Post], Es),
    split_entry(E, X, A, B),
    ( A == none -> EsA = none ; append(Pre, [A|Post], EsA) ),
    ( B == none -> EsB = none ; append(Pre, [B|Post], EsB) ).

split_entry(e(J,T,Z,Ms,_,_,_,_), X, A, B) :-
    (   ( Z == z, Ms = [_] ; Z == z, X =:= 0 )
    ->  LowMs = [], HighMs = Ms
    ;   split_modes(Ms, X, Low0, High0),
        (   High0 == []
        ->  append(LowMs, [M], Low0), HighMs = [M]
        ;   LowMs = Low0, HighMs = High0
        )
    ),
    entry(J, T, Z, LowMs, A0, OkA),
    ( OkA == true -> A = A0 ; A = none ),
    entry(J, T, nz, HighMs, B0, OkB),
    ( OkB == true -> B = B0 ; B = none ).

split_modes([], _, [], []).
split_modes([M|Ms], X, Low, High) :-
    M = m(L,_,_,_),
    (   L =< X
    ->  Low = [M|Low1], split_modes(Ms, X, Low1, High)
    ;   Low = [], High = [M|Ms]
    ).

%% ------------------------------------------------------------------ %%
%%  Many blocks                                                        %%
%% ------------------------------------------------------------------ %%

%! optimize(+Blocks, +Rows, +NClasses, +Options, -Result) is det.
%
%  Result = optimal(Cost, Solution)
%         | feasible(Cost, LowerBound, Solution)   time ran out
%         | infeasible                             proven
%         | unknown(LowerBound)                    time ran out, none found
%  Solution = [Id-Xs, ...] in block order.
%  Options: gap(G) after 100 nodes, stop once within G (0.000001 = a
%  millionth) of the bound; deadline(T) absolute time; cutoff(U) ignore costs >= U (then
%  `infeasible` means "nothing cheaper than U").
optimize(Blocks, Rows0, NC, Options, Result) :-
    ( memberchk(deadline(DL), Options) -> true ; DL = inf ),
    ( memberchk(cutoff(Cut), Options) -> true ; Cut = inf ),
    ( memberchk(gap(Gap), Options) -> true ; Gap = 0 ),
    class_limits(Blocks, NC, Maxes),
    exclude(slack_row(Maxes), Rows0, Rows),
    zeros(NC, Pi0),
    (   evaluate(Blocks, Pi0, Cost0, Sol0)
    ->  totals(Blocks, Sol0, NC, Tot0),
        (   geq(Cost0, Cut)
        ->  Result = infeasible
        ;   forall_row_ok(Rows, Tot0)
        ->  Result = optimal(Cost0, Sol0)
        ;   coupled(Blocks, Rows, NC, DL, Cut, Gap, Cost0, Sol0, Result)
        )
    ;   Result = infeasible
    ).

geq(_, inf) :- !, fail.
geq(A, B) :- A >= B.

zeros(N, T) :- length(L, N), maplist(=(0), L), T =.. [pi|L].

evaluate([], _, 0, []).
evaluate(Bs, Pi, Cost, Sol) :- evaluate(Bs, Pi, 0, Cost, Sol).
evaluate([], _, C, C, []).
evaluate([B|Bs], Pi, C0, C, [Id-Xs|Sol]) :-
    arg(1, B, Id),
    block_min(B, Pi, CB, Xs), !,
    C1 is C0 + CB,
    evaluate(Bs, Pi, C1, C, Sol).

class_limits(Blocks, NC, Maxes) :-
    zeros(NC, Maxes),
    ( member(block(_,D,_,_,Es,_), Blocks),
      add_limits(Es, D, Maxes), fail ; true ).
add_limits([], _, _).
add_limits([e(J,_,_,_,_,Hi,_,_)|Es], D, M) :-
    arg(J, M, V), V1 is V + min(Hi, D), nb_setarg(J, M, V1),
    add_limits(Es, D, M).

slack_row(Maxes, row(le, B, Cs)) :- sum_args(Cs, Maxes, 0, S), S =< B.
slack_row(_, row(ge, B, _)) :- B =< 0.

sum_args([], _, S, S).
sum_args([C|Cs], T, S0, S) :- arg(C, T, V), S1 is S0 + V, sum_args(Cs, T, S1, S).

%! totals(+Blocks, +Solution, +NC, -Totals): units per class.
totals(Blocks, Sol, NC, Tot) :-
    zeros(NC, Tot),
    add_totals(Blocks, Sol, Tot).
add_totals([], [], _).
add_totals([block(_,_,_,_,Es,_)|Bs], [_-Xs|Ss], Tot) :-
    add_block(Es, Xs, Tot),
    add_totals(Bs, Ss, Tot).
add_block([], [], _).
add_block([E|Es], [X|Xs], Tot) :-
    ( X =:= 0 -> true ; arg(1, E, J), arg(J, Tot, V), V1 is V + X, setarg(J, Tot, V1) ),
    add_block(Es, Xs, Tot).

forall_row_ok([], _).
forall_row_ok([R|Rs], Tot) :- row_ok(R, Tot), forall_row_ok(Rs, Tot).
row_ok(row(S,B,Cs), Tot) :-
    sum_args(Cs, Tot, 0, V), ( S == le -> V =< B ; V >= B ).

solution_cost(Blocks, Sol, Cost) :- solution_cost(Blocks, Sol, 0, Cost).
solution_cost([], [], C, C).
solution_cost([block(_,_,_,_,Es,_)|Bs], [_-Xs|Ss], C0, C) :-
    plain_cost(Es, Xs, C0, C1),
    solution_cost(Bs, Ss, C1, C).
plain_cost([], [], C, C).
plain_cost([E|Es], [X|Xs], C0, C) :-
    entry_cost(E, X, CX), C1 is C0 + CX, plain_cost(Es, Xs, C1, C).

%% ------------------------------------------------------------------ %%
%%  Rows that bind                                                     %%
%% ------------------------------------------------------------------ %%

%  Costs are multiplied by this inside the coupled search so that a row
%  price can be a fraction of a cost unit while staying an integer.
price_grain(1024).

coupled(Blocks, Rows, NC, DL, Cut, Gap, Cost0, Sol0, Result) :-
    ceiling_cost(Blocks, 0, Ceil),
    S = st(none, none, Cut, 0),              % best cost, solution, cutoff, nodes
    G = ctx(Rows, NC, lim(DL, Gap), Ceil),
    totals(Blocks, Sol0, NC, Tot0),
    row_activity(Rows, Tot0, Act0),
    First = col(Cost0, Act0, Sol0),
    branch([bb(Cost0, Blocks, [First], [])], G, S, LBEnd),
    S = st(U, Best, _, _),
    (   LBEnd == done
    ->  ( U == none -> Result = infeasible ; Result = optimal(U, Best) )
    ;   U == none
    ->  Result = unknown(LBEnd)
    ;   LBEnd >= U
    ->  Result = optimal(U, Best)
    ;   Result = feasible(U, LBEnd, Best)
    ).

%  No legal award can cost more than this.
ceiling_cost([], C, C).
ceiling_cost([block(_,D,_,_,Es,_)|Bs], C0, C) :-
    worst(Es, D, 0, W), C1 is C0 + W, ceiling_cost(Bs, C1, C).
worst([], _, W, W).
worst([e(_,_,_,Ms,_,_,_,_)|Es], D, W0, W) :-
    findall(V, ( member(m(_,H,P,F), Ms), V is max(0, P*min(H,D)) + max(0, F) ), Vs),
    ( Vs == [] -> W1 = W0 ; max_list(Vs, V), W1 is W0 + V ),
    worst(Es, D, W1, W).

row_activity([], _, []).
row_activity([row(S,_,Cs)|Rs], Tot, [A|As]) :-
    sum_args(Cs, Tot, 0, V),
    ( S == le -> A = V ; A is -V ),
    row_activity(Rs, Tot, As).
row_bound(row(le,B,_), B).
row_bound(row(ge,B,_), B1) :- B1 is -B.

upper(S, U) :-
    arg(1, S, U0), arg(3, S, Cut),
    ( U0 == none -> U = Cut ; Cut == inf -> U = U0 ; U is min(U0, Cut) ).

offer(S, Cost, Sol) :-
    upper(S, U),
    (   geq(Cost, U) -> true
    ;   nb_setarg(1, S, Cost), nb_setarg(2, S, Sol)
    ).

%! branch(+Queue, +Ctx, +State, -LB)
%  Best-bound search with plunges. Queue is ordered by lower bound; the
%  best node is expanded, and every few nodes the search follows one line of
%  children to the bottom, which is where good awards turn up early. LB is
%  `done` when the tree is exhausted, else the bound proven at the stop.
branch(Queue, G, S, End) :- branch(Queue, none, 0, G, S, End).

branch([], none, _, _, _, done) :- !.
branch(Queue, Dive, Depth, G, S, End) :-
    (   Dive == none -> Queue = [Node|Rest] ; Node = Dive, Rest = Queue ),
    Node = bb(LB, Blocks, Cols, Pi),
    upper(S, U),
    (   geq(LB, U)
    ->  ( Dive == none -> End = done ; branch(Rest, none, 0, G, S, End) )
    ;   G = ctx(_,_,Lim,_),
        least_bound(Rest, LB, Least),
        ( late(Lim) ; close_enough(Lim, S, Least) )
    ->  End = Least
    ;   arg(4, S, N0), N1 is N0 + 1, nb_setarg(4, S, N1),
        bound(Blocks, Cols, Pi, G, S, Out),
        (   Out = open(LB1, Blocks1, Mix, Pi1, Timed)
        ->  upper(S, U1),
            (   geq(LB1, U1)
            ->  branch(Rest, none, 0, G, S, End)
            ;   Timed == true
            ->  End0 is max(LB, LB1),
                least_bound(Rest, End0, End)
            ;   children(Blocks1, Mix, LB1, Pi1, Kids)
            ->  (   Depth < 60,
                    ( Depth > 0 ; arg(1, S, none) ; N1 mod 10 =:= 0 ),
                    Kids = [Kid|Others]
                ->  enqueue(Others, Rest, Queue1),
                    Depth1 is Depth + 1,
                    branch(Queue1, Kid, Depth1, G, S, End)
                ;   enqueue(Kids, Rest, Queue1),
                    branch(Queue1, none, 0, G, S, End)
                )
            ;   % Modes agree everywhere yet repair missed the bound: keep the
                % honest bound rather than claim a proof.
                branch(Rest, none, 0, G, S, End0),
                ( End0 == done -> End = LB1 ; End is min(End0, LB1) )
            )
        ;   branch(Rest, none, 0, G, S, End)
        )
    ).

least_bound([bb(Q,_,_,_)|_], LB, Least) :- !, Least is min(Q, LB).
least_bound([], LB, LB).

%  Proving the last few millionths can take longer than everything before
%  it. After a fair try, stop at a gap nobody would act on, and say so.
close_enough(lim(_, Gap), st(U, _, _, N), LB) :-
    Gap > 0, N > 100, U \== none, U - LB =< Gap*U.

late(lim(DL, _)) :- !, late(DL).
late(inf) :- !, fail.
late(DL) :- get_time(T), T >= DL.

enqueue([], Q, Q).
enqueue([K|Ks], Q0, Q) :- insert_bb(Q0, K, Q1), enqueue(Ks, Q1, Q).
insert_bb([], K, [K]).
insert_bb([H|T], K, Out) :-
    arg(1, H, A), arg(1, K, B),
    ( B =< A -> Out = [K,H|T] ; Out = [H|T1], insert_bb(T, K, T1) ).

%! bound(+Blocks, +Cols, +Pi, +Ctx, +State, -Out)
%  Column generation on one node.
%    pruned | open(LB, Blocks, Mix, RowPrices, TimedOut)
%  Mix = [W-Solution, ...]: the convex combination that attains the bound.
bound(Blocks0, Cols0, Lam0, G, S, Out) :-
    G = ctx(Rows, NC, _, _),
    (   propagate(4, Blocks0, Rows, NC, Blocks)
    ->  bound_(Blocks, Cols0, Lam0, G, S, Out)
    ;   Out = pruned
    ).
bound_(Blocks, Cols0, Lam0, G, S, Out) :-
    G = ctx(Rows, NC, _, _),
    maplist(row_bound, Rows, Bs),
    (   usable_columns(Cols0, Blocks, Cols1), Cols1 = [_|_]
    ->  true
    ;   zeros(NC, Pi0),
        ( evaluate(Blocks, Pi0, C0, Sol0)
        ->  totals(Blocks, Sol0, NC, T0), row_activity(Rows, T0, A0),
            Cols1 = [col(C0, A0, Sol0)]
        ;   Cols1 = [] )
    ),
    (   Cols1 == []
    ->  Out = pruned
    ;   Cols1 = [First|More],
        unit_scale(Blocks, Big),
        price_grain(K),
        maplist(scaled(K), Blocks, KBlocks),
        lp_start(First, Bs, Big, LP0),
        foldl(lp_add, More, LP0, LP1),
        lp_solve(LP1, LP2),
        (   Lam0 = [_|_]
        ->  price_step(Lam0, Blocks, KBlocks, G, S, Bs, LP2, LP3, none, LBa)
        ;   LP3 = LP2, LBa = none
        ),
        cg(200, Blocks, KBlocks, G, S, Bs, LP3, LBa, [], Out)
    ).

%! propagate(+Rounds, +Blocks, +Rows, +NC, -Blocks1) is semidet.
%  Interval reasoning across the two families of constraints. A row leaves
%  an entry at most what the other entries' minimums do not already use; a
%  block needs from an entry at least what its best rivals cannot supply.
%  Fails when the node has no solution.
propagate(0, Bs, _, _, Bs) :- !.
propagate(N, Bs0, Rows, NC, Bs) :-
    zeros(NC, Los),
    ( member(block(_,_,_,_,Es,_), Bs0), member(e(J,_,_,_,Lo,_,_,_), Es), Lo > 0,
      arg(J, Los, V), V1 is V + Lo, nb_setarg(J, Los, V1), fail ; true ),
    length(Rm, NC), maplist(=(inf), Rm), Room =.. [room|Rm],
    row_rooms(Rows, Los, Room),
    narrow_blocks(Bs0, Room, Bs1, same, Changed),
    (   Changed == same -> Bs = Bs1
    ;   N1 is N - 1, propagate(N1, Bs1, Rows, NC, Bs)
    ).

row_rooms([], _, _).
row_rooms([row(le,B,Cs)|Rs], Los, Room) :- !,
    sum_args(Cs, Los, 0, Used),
    Left is B - Used,
    Left >= 0,
    ( member(C, Cs), arg(C, Room, R0), ( R0 == inf -> true ; Left < R0 ),
      nb_setarg(C, Room, Left), fail ; true ),
    row_rooms(Rs, Los, Room).
row_rooms([_|Rs], Los, Room) :- row_rooms(Rs, Los, Room).

narrow_blocks([], _, [], C, C).
narrow_blocks([B0|Bs0], Room, [B|Bs], C0, C) :-
    B0 = block(I,D,A,Z,Es0,Ne),
    roof(Es0, Room, D, Z, Need),
    narrow_entries(Es0, Room, Need, Es, same, C1),
    (   C1 == same -> B = B0, C2 = C0
    ;   B = block(I,D,A,Z,Es,Ne), C2 = changed ),
    narrow_blocks(Bs0, Room, Bs, C2, C).

most(e(J,_,_,_,Lo,Hi,_,_), Room, M) :-
    arg(J, Room, R), ( R == inf -> M = Hi ; M is min(Hi, Lo + R) ).

%  With at most Z suppliers, the most a block can take is its top Z
%  entries. need(Cut, In, Out, Idle) says what an entry must supply when it
%  is active: Out for one outside the top, In + its own size for one inside.
%  Idle + its own size > 0 means the block cannot do without it.
roof(Es, Room, D, Z, need(Cut, In, Out, Idle)) :-
    findall(M, ( member(E, Es), most(E, Room, M) ), Ms0),
    msort(Ms0, Up), reverse(Up, Ms),
    length(Ms, N),
    K is min(Z, N),
    length(Top, K), append(Top, Rest, Ms),
    sum_list(Top, S),
    S >= D,
    ( K =:= 0 -> Cut = 0 ; last(Top, Cut) ),
    ( Rest = [Next|_] -> true ; Next = 0 ),
    In is D - S,
    Out is D - S + Cut,
    Idle is D - S - Next.

narrow_entries([], _, _, [], C, C).
narrow_entries([E|Es], Room, Need, [E1|Out], C0, C) :-
    E = e(J,T,Z,Ms,_,Hi,_,_),
    Need = need(Cut, In, OutTop, Idle),
    most(E, Room, M),
    (   M >= Cut
    ->  Least is max(1, In + M),
        ( Z == z, Idle + M > 0 -> Zero = nz ; Zero = Z )
    ;   Least is max(1, OutTop), Zero = Z
    ),
    (   Ms == []
    ->  Zero == Z, E1 = E, C1 = C0
    ;   Zero == Z, M >= Hi, Ms = [m(L,_,_,_)|_], Least =< L
    ->  E1 = E, C1 = C0
    ;   findall(m(L1,H1,P,F),
                ( member(m(L,H,P,F), Ms),
                  L1 is max(L, Least), H1 is min(H, M), L1 =< H1 ), Ms1),
        (   Ms1 == Ms, Zero == Z -> E1 = E, C1 = C0
        ;   entry(J, T, Zero, Ms1, E1, true), C1 = changed )
    ),
    narrow_entries(Es, Room, Need, Out, C1, C).

%  Parent columns survive in a child only if still legal there.
usable_columns([], _, []).
usable_columns([C|Cs], Blocks, Out) :-
    C = col(_,_,Sol),
    (   legal_in(Blocks, Sol) -> Out = [C|Out1] ; Out = Out1 ),
    usable_columns(Cs, Blocks, Out1).
legal_in([], []).
legal_in([block(_,_,_,_,Es,_)|Bs], [_-Xs|Ss]) :-
    legal_block(Es, Xs), legal_in(Bs, Ss).
legal_block([], []).
legal_block([E|Es], [X|Xs]) :- entry_cost(E, X, _), legal_block(Es, Xs).

unit_scale(Blocks, Big) :-
    findall(V, ( member(block(_,D,_,_,Es,_), Blocks),
                 member(e(_,_,_,Ms,_,_,_,_), Es),
                 member(m(_,_,P,F), Ms), V is abs(P) + abs(F) / max(1, D) ), Vs),
    ( Vs == [] -> Big = 1.0 ; max_list(Vs, M), Big is 4.0 * M + 1.0 ).

%  One pricing round at row prices Lam (floats): evaluate every block,
%  record the proven bound, add the answer as a column.
price_step(Lam, Blocks, KBlocks, G, S, Bs, LP0, LP, LB0, LB) :-
    G = ctx(Rows, NC, _, _),
    price_grain(K),
    maplist(whole_price(K), Lam, ILam),
    class_prices(Rows, ILam, NC, Pi),
    evaluate(KBlocks, Pi, CostK, Sol),
    dot(ILam, Bs, 0, LB_),
    BoundK is CostK - LB_,
    B is -((-BoundK) div K),                      % ceiling
    ( LB0 == none -> LB = B ; LB is max(LB0, B) ),
    totals(Blocks, Sol, NC, Tot),
    row_activity(Rows, Tot, Act),
    solution_cost(Blocks, Sol, C),
    ( forall_row_ok(Rows, Tot) -> offer(S, C, Sol) ; true ),
    lp_add(col(C, Act, Sol), LP0, LP1),
    lp_solve(LP1, LP).

scaled(K, block(I,D,A,Z,Es,N), block(I,D,A,Z,Es1,N)) :- scale_entries(Es, K, Es1).
scale_entries([], _, []).
scale_entries([e(J,T,Z,Ms,Lo,Hi,_,_)|Es], K, [E|Es1]) :-
    (   Ms = [m(L,H,P,F)]
    ->  P1 is P*K, F1 is F*K,
        (   F =:= 0 -> E = e(J,T,Z,[m(L,H,P1,0)],Lo,Hi,P1,0)
        ;   entry(J, T, Z, [m(L,H,P1,F1)], E, _)
        )
    ;   scale_modes(Ms, K, Ms1), entry(J, T, Z, Ms1, E, _)
    ),
    scale_entries(Es, K, Es1).
scale_modes([], _, []).
scale_modes([m(L,H,P,F)|Ms], K, [m(L,H,P1,F1)|Out]) :-
    P1 is P*K, F1 is F*K, scale_modes(Ms, K, Out).

class_prices(Rows, Lam, NC, Pi) :-
    zeros(NC, Pi), class_prices_(Rows, Lam, Pi).
class_prices_([], [], _).
class_prices_([row(S,_,Cs)|Rs], [L|Ls], Pi) :-
    ( S == le -> D = L ; D is -L ),
    ( D =:= 0 -> true ; add_price(Cs, D, Pi) ),
    class_prices_(Rs, Ls, Pi).
add_price([], _, _).
add_price([C|Cs], D, Pi) :-
    arg(C, Pi, V), V1 is V + D, setarg(C, Pi, V1), add_price(Cs, D, Pi).

dot([], [], S, S).
dot([A|As], [B|Bs], S0, S) :- S1 is S0 + A*B, dot(As, Bs, S1, S).

cg(N, Blocks, KBlocks, G, S, Bs, LP0, LB0, Seen, Out) :-
    G = ctx(_, _, DL, Ceil),
    upper(S, U),
    lp_prices(LP0, Lam),
    price_grain(K),
    maplist(whole_price(K), Lam, Key),
    (   LB0 \== none, geq(LB0, U) -> Out = pruned
    ;   LB0 \== none, LB0 > Ceil -> Out = pruned          % proven infeasible
    ;   ( late(DL), LB0 \== none ; N =:= 0 )
    ->  finish(Blocks, KBlocks, G, S, LP0, LB0, Lam, true, Out)
    ;   memberchk(Key, Seen)
    ->  (   lp_short(LP0), LB0 =< Ceil, lp_dearer(LP0, LP1)
        ->  cg(N, Blocks, KBlocks, G, S, Bs, LP1, LB0, [], Out)
        ;   finish(Blocks, KBlocks, G, S, LP0, LB0, Lam, false, Out)
        )
    ;   price_step(Lam, Blocks, KBlocks, G, S, Bs, LP0, LP1, LB0, LB1),
        N1 is N - 1,
        lp_value(LP1, V),
        (   LB1 >= V - 0.5e-9*abs(V) - 0.999, \+ lp_short(LP1)
        ->  lp_prices(LP1, Lam1),
            finish(Blocks, KBlocks, G, S, LP1, LB1, Lam1, false, Out)
        ;   cg(N1, Blocks, KBlocks, G, S, Bs, LP1, LB1, [Key|Seen], Out)
        )
    ).

%  Node converged: build awards from the mix, then shrink the node.
finish(Blocks, KBlocks, G, S, LP, LB, Lam, Timed0, Out) :-
    lp_mix(LP, Mix),
    round_mix(Blocks, Mix, G, S),
    upper(S, U),
    (   geq(LB, U) -> Out = pruned
    ;   ( U == inf -> Blocks1 = Blocks
        ; tighten(Blocks, KBlocks, Lam, U, G, Blocks1) )
    ->  Out = open(LB, Blocks1, Mix, Lam, Timed0)
    ;   Out = pruned
    ).

%% ------------------------------------------------------------------ %%
%%  Restricted master LP (floats; it only proposes prices)             %%
%% ------------------------------------------------------------------ %%
%
%  min sum(W*Cost)  st  sum(W) = 1,  sum(W*Act) + slack - short = Bound.
%  `short` costs Big per unit, so prices are capped at Big until proven
%  too small. Revised simplex with an explicit inverse; the basis is one
%  larger than the number of rows, which is small.
%
%  lp(Big, Bounds, Columns, Basis)
%  Basis = [b(Var, CostB, Value, InverseRow), ...]

lp_start(col(C,A,Sol), Bs, Big, lp(Big, Bs, [v(1,C1,[1.0|AF],Sol)], [b(1,C1,1.0,[1.0|Zs])|Rest])) :-
    C1 is float(C),
    maplist(to_float, A, AF),
    maplist(zero, Bs, Zs),
    start_rows(AF, Bs, 1, Zs, Big, Rest).

start_rows([], [], _, _, _, []).
start_rows([A|As], [B|Bs], K, Zs, Big, [Row|Rows]) :-
    V is B - A,
    (   V >= 0
    ->  MA is -A, unit(Zs, K, 1.0, U), Row = b(slack(K), 0.0, V, [MA|U])
    ;   V1 is -V, unit(Zs, K, -1.0, U), Row = b(short(K), Big, V1, [A|U])
    ),
    K1 is K + 1,
    start_rows(As, Bs, K1, Zs, Big, Rows).

unit([], _, _, []).
unit([_|Zs], K, V, [X|Xs]) :-
    ( K =:= 1 -> X = V ; X = 0.0 ), K1 is K - 1, unit(Zs, K1, V, Xs).

lp_add(col(C,A,Sol), lp(Big,Bs,Vs,Ba), lp(Big,Bs,[v(N,C1,[1.0|AF],Sol)|Vs],Ba)) :-
    Vs = [v(N0,_,_,_)|_], N is N0 + 1,
    C1 is float(C),
    maplist(to_float, A, AF).

lp_solve(LP0, LP) :- lp_solve(400, LP0, LP).
lp_solve(0, LP, LP) :- !.
lp_solve(N, LP0, LP) :-
    LP0 = lp(Big, Bs, Vs, Ba),
    duals(Ba, Y),
    (   entering(LP0, Y, Var, CostV, ColV),
        maplist(b_times(ColV), Ba, Dir),
        ratio(Ba, Dir, 1, inf, none, R), R \== none
    ->  pivot(Ba, Dir, R, Var, CostV, Ba1),
        N1 is N - 1,
        lp_solve(N1, lp(Big,Bs,Vs,Ba1), LP)
    ;   LP = LP0
    ).

duals([b(_,C,_,R)|Bs], Y) :- scale_row(R, C, Y0), duals(Bs, Y0, Y).
duals([], Y, Y).
duals([b(_,C,_,R)|Bs], Y0, Y) :-
    ( C =:= 0.0 -> Y1 = Y0 ; axpy(R, C, Y0, Y1) ), duals(Bs, Y1, Y).

scale_row([], _, []).
scale_row([A|As], C, [B|Bs]) :- B is A*C, scale_row(As, C, Bs).
axpy([], _, [], []).
axpy([A|As], C, [B|Bs], [D|Ds]) :- D is A*C + B, axpy(As, C, Bs, Ds).

entering(lp(Big,_,Vs,_), [Y0|Ys], Var, Cost, Col) :-
    length(Ys, K),
    dearest(Vs, [Y0|Ys], 0.0, none, D1, V1),
    unit_entering(Ys, 1, Big, D1, V1, _, V),
    (   V = v(N,Cost,Col,_) -> Var = N
    ;   V = slack(I) -> Var = V, Cost = 0.0, length(Z, K), maplist(=(0.0), Z),
        unit(Z, I, 1.0, U), Col = [0.0|U]
    ;   V = short(I) -> Var = V, Cost = Big, length(Z, K), maplist(=(0.0), Z),
        unit(Z, I, -1.0, U), Col = [0.0|U]
    ).

dearest([], _, D, V, D, V).
dearest([V|Vs], Y, D0, B0, D, B) :-
    V = v(_,C,Col,_),
    dot(Col, Y, 0.0, Z),
    R is C - Z,
    (   R < D0, R < -1.0e-9*(abs(C) + 1.0)
    ->  dearest(Vs, Y, R, V, D, B)
    ;   dearest(Vs, Y, D0, B0, D, B)
    ).

unit_entering([], _, _, D, V, D, V).
unit_entering([Y|Ys], I, Big, D0, V0, D, V) :-
    Rs is -Y, Rt is Big + Y,
    Tol is -1.0e-9*Big,
    (   Rs < D0, Rs < Tol, V0 \= v(_,_,_,_) -> D1 = Rs, V1 = slack(I)
    ;   Rt < D0, Rt < Tol, V0 \= v(_,_,_,_) -> D1 = Rt, V1 = short(I)
    ;   D1 = D0, V1 = V0
    ),
    I1 is I + 1,
    unit_entering(Ys, I1, Big, D1, V1, D, V).

b_times(Col, b(_,_,_,Row), V) :- dot(Row, Col, 0.0, V).

ratio([], [], _, _, R, R).
ratio([b(_,_,X,_)|Bs], [D|Ds], I, T0, R0, R) :-
    I1 is I + 1,
    (   D > 1.0e-9, T is max(0.0, X) / D, ( T0 == inf -> true ; T < T0 )
    ->  ratio(Bs, Ds, I1, T, I, R)
    ;   ratio(Bs, Ds, I1, T0, R0, R)
    ).

pivot(Ba, Dir, R, Var, Cost, Ba1) :-
    nth1(R, Ba, b(_,_,XR,RowR)), nth1(R, Dir, DR),
    Inv is 1.0/DR,
    scale_row(RowR, Inv, New), XN is XR*Inv,
    pivot_rows(Ba, Dir, 1, R, New, XN, b(Var,Cost,XN,New), Ba1).
pivot_rows([], [], _, _, _, _, _, []).
pivot_rows([b(V,C,X,Row)|Bs], [D|Ds], I, R, New, XN, BN, [B|Out]) :-
    (   I =:= R -> B = BN
    ;   D =:= 0.0 -> B = b(V,C,X,Row)
    ;   M is -D, axpy(New, M, Row, Row1), X1 is X - D*XN, B = b(V,C,X1,Row1)
    ),
    I1 is I + 1,
    pivot_rows(Bs, Ds, I1, R, New, XN, BN, Out).

lp_prices(lp(_,_,_,Ba), Lam) :-
    duals(Ba, [_|Ys]), maplist(dual_price, Ys, Lam).
lp_value(lp(_,_,_,Ba), V) :- lp_value(Ba, 0.0, V).
lp_value([], V, V).
lp_value([b(_,C,X,_)|Bs], V0, V) :- V1 is V0 + C*X, lp_value(Bs, V1, V).
lp_short(lp(_,_,_,Ba)) :- member(b(short(_),_,X,_), Ba), X > 1.0e-6, !.
lp_dearer(lp(Big,Bs,Vs,Ba), LP) :-
    Big1 is Big*32.0, Big1 < 1.0e60,
    maplist(raise_short(Big1), Ba, Ba1),
    lp_solve(lp(Big1,Bs,Vs,Ba1), LP).
lp_mix(lp(_,_,Vs,Ba), Mix) :-
    findall(W-Sol, ( member(b(N,_,W,_), Ba), integer(N), W > 1.0e-9,
                     memberchk(v(N,_,_,Sol), Vs) ), Mix0),
    keysort(Mix0, Mix1), reverse(Mix1, Mix).

%% ------------------------------------------------------------------ %%
%%  From a mix to an award                                             %%
%% ------------------------------------------------------------------ %%

round_mix(Blocks, Mix, G, S) :-
    G = ctx(Rows, NC, DL, _),
    pairs_values(Mix, Sols0),
    ( length(Sols0, NS), NS > 4 -> length(Sols, 4), append(Sols, _, Sols0) ; Sols = Sols0 ),
    forall(( nth1(I, Sols, Start), \+ ( I > 1, late(DL) ) ),
           ( select(Start, Sols, Others) ->
             blend(Blocks, Start, Others, Rows, NC, Sol1),
             ( repair(Blocks, Sol1, Rows, NC, DL, Sol2)
             ->  solution_cost(Blocks, Sol2, C), offer(S, C, Sol2)
             ;   true ) )).

%  Walk the blocks; where another solution in the mix would bring violated
%  rows closer to their limit without breaking others, take it.
blend(Blocks, Start, Others, Rows, NC, Sol) :-
    totals(Blocks, Start, NC, Tot),
    row_excess(Rows, Tot, 0, V0),
    transpose_sols(Start, Others, Alts),
    blend_(Blocks, Alts, Rows, Tot, V0, Sol).

transpose_sols([], _, []).
transpose_sols([S|Ss], Os, [S-Hs|Out]) :-
    heads(Os, Hs, Ts), transpose_sols(Ss, Ts, Out).
heads([], [], []).
heads([[H|T]|Os], [H|Hs], [T|Ts]) :- heads(Os, Hs, Ts).

blend_([], [], _, _, _, []).
blend_([B|Bs], [(Id-Xs)-Alts|As], Rows, Tot, V0, [Id-Ys|Sol]) :-
    (   V0 > 0, B = block(_,_,_,_,Es,_),
        member(_-Zs, Alts), Zs \== Xs,
        swap_totals(Es, Xs, Zs, Tot, Tot1),
        row_excess(Rows, Tot1, 0, V1), V1 < V0
    ->  Ys = Zs, Tot2 = Tot1, V2 = V1
    ;   Ys = Xs, Tot2 = Tot, V2 = V0
    ),
    blend_(Bs, As, Rows, Tot2, V2, Sol).

swap_totals(Es, Xs, Zs, Tot, Tot1) :- duplicate_term(Tot, Tot1), swap_(Es, Xs, Zs, Tot1).
swap_([], [], [], _).
swap_([E|Es], [X|Xs], [Z|Zs], T) :-
    ( X =:= Z -> true ; arg(1,E,J), arg(J,T,V), V1 is V+Z-X, setarg(J,T,V1) ),
    swap_(Es, Xs, Zs, T).

row_excess([], _, V, V).
row_excess([row(S,B,Cs)|Rs], Tot, V0, V) :-
    sum_args(Cs, Tot, 0, A),
    ( S == le -> E is max(0, A-B) ; E is max(0, B-A) ),
    V1 is V0 + E, row_excess(Rs, Tot, V1, V).

%! repair(+Blocks, +Sol0, +Rows, +NC, +DL, -Sol) is semidet.
%
%  Keep every entry in the mode it is in and move units between entries of
%  the same block: first until no row is violated, then while it saves
%  money. Each move is a shortest path, so with modes fixed the result is
%  the network-flow optimum.
%
%  flex(Block, [f(Class,Period,X,Lo,Hi,Price), ...]) lives in a mutable
%  compound so that moves are cheap; everything is undone on backtracking.
repair(Blocks, Sol0, Rows, NC, DL, Sol) :-
    totals(Blocks, Sol0, NC, Tot),
    flex_blocks(Blocks, Sol0, Flex0),
    Arr =.. [fx|Flex0],
    repair_loop(4000, Arr, Rows, NC, DL, Tot),
    Arr =.. [_|Flex1],
    rebuild(Blocks, Sol0, Flex1, Sol).

flex_blocks([], [], []).
flex_blocks([block(_,D,_,NMax,Es,Ne)|Bs], [_-Xs|Ss], [flex(Fs,Ne,D)|Out]) :-
    ( NMax >= 1000 -> May = true ; May = false ),
    flex_entries(Es, Xs, May, Fs),
    flex_blocks(Bs, Ss, Out).
flex_entries([], [], _, []).
flex_entries([E|Es], [X|Xs], May, [f(J,T,X,Lo,Hi,P)|Fs]) :-
    E = e(J,T,_,Ms,_,_,_,_),
    ( X =:= 0
    -> Lo = 0, ( May == true, Ms = [m(1,Hi,P,0)|_] -> true ; Hi = 0, P = 0 )
    ; mode_of(Ms, X, inf, _, Lo, Hi, P) ),
    flex_entries(Es, Xs, May, Fs).

mode_of(Ms, X, _, _, Lo, Hi, P) :-
    findall(C-m(L,H,P1), ( member(m(L,H,P1,F), Ms), X >= L, X =< H, C is P1*X+F ), Cs),
    keysort(Cs, [_-m(Lo,Hi,P)|_]).

rebuild([], [], [], []).
rebuild([_|Bs], [Id-_|Ss], [flex(Fs,_,_)|Fl], [Id-Ys|Out]) :-
    maplist(arg(3), Fs, Ys), rebuild(Bs, Ss, Fl, Out).

repair_loop(0, _, _, _, _, _) :- !, fail.
repair_loop(N, Arr, Rows, NC, DL, Tot) :-
    rows_room(Rows, Tot, Room),
    (   violated(Room, V)
    ->  Goal = fix(V)
    ;   Goal = save
    ),
    (   Goal == save, late(DL) -> true
    ;   exchange_costs(Arr, NC, Ex),
        path(Goal, Rows, Room, NC, Ex, Path, Amount0)
    ->  path_amount(Path, Ex, Amount0, Amount),
        Amount > 0,
        apply_path(Path, Ex, Amount, Arr, Tot),
        N1 is N - 1,
        repair_loop(N1, Arr, Rows, NC, DL, Tot)
    ;   Goal == save
    ).

rows_room([], _, []).
rows_room([row(S,B,Cs)|Rs], Tot, [R|Out]) :-
    sum_args(Cs, Tot, 0, A),
    ( S == le -> R is B - A ; R is A - B ),
    rows_room(Rs, Tot, Out).
violated(Room, V) :- nth1(V, Room, R), R < 0, !.

%  Ex: NC x NC table; cell (A,B) = c(Cost, Room, Block, IA, IB), the
%  cheapest single-block move of a unit out of class A into class B.
exchange_costs(Arr, NC, Ex) :-
    Size is NC*NC,
    length(L, Size), maplist(=(none), L), Ex =.. [ex|L],
    functor(Arr, _, NB),
    exchange_blocks(1, NB, Arr, NC, Ex).
exchange_blocks(I, NB, _, _, _) :- I > NB, !.
exchange_blocks(I, NB, Arr, NC, Ex) :-
    arg(I, Arr, flex(Fs,Ne,_)),
    givers(Fs, 1, Gs),
    ( Gs == [] -> true
    ; takers(Fs, 1, Ts), pair_up(Gs, Ts, Ne, Fs, I, NC, Ex) ),
    I1 is I + 1,
    exchange_blocks(I1, NB, Arr, NC, Ex).
givers([], _, []).
givers([f(J,T,X,Lo,_,P)|Fs], I, Out) :-
    ( X > Lo -> R is X-Lo, Out = [g(J,T,R,P,I)|O1] ; Out = O1 ),
    I1 is I+1, givers(Fs, I1, O1).
takers([], _, []).
takers([f(J,T,X,_,Hi,P)|Fs], I, Out) :-
    ( X < Hi -> R is Hi-X, Out = [g(J,T,R,P,I)|O1] ; Out = O1 ),
    I1 is I+1, takers(Fs, I1, O1).
pair_up([], _, _, _, _, _, _).
pair_up([G|Gs], Ts, Ne, Fs, I, NC, Ex) :-
    pair_one(Ts, G, Ne, Fs, I, NC, Ex), pair_up(Gs, Ts, Ne, Fs, I, NC, Ex).
pair_one([], _, _, _, _, _, _).
pair_one([g(J2,T2,R2,P2,I2)|Ts], G, Ne, Fs, I, NC, Ex) :-
    G = g(J1,T1,R1,P1,I1),
    (   I1 =:= I2 -> true
    ;   C is P2 - P1,
        Cell is (J1-1)*NC + J2,
        arg(Cell, Ex, Old),
        (   ( Old == none -> true ; arg(1, Old, C0), C < C0 ),
            R0 is min(R1, R2),
            ( Ne == [] -> R = R0 ; nested_move(Ne, Fs, T1, T2, R0, R), R > 0 )
        ->  setarg(Cell, Ex, c(C,R,I,I1,I2))
        ;   true
        )
    ),
    pair_one(Ts, G, Ne, Fs, I, NC, Ex).

nested_move([], _, _, _, R, R).
nested_move([T-Max|Ns], Fs, T1, T2, R0, R) :-
    (   T2 > T, T1 =< T
    ->  later_x(Fs, T, 0, U), R1 is min(R0, Max-U)
    ;   R1 = R0
    ),
    nested_move(Ns, Fs, T1, T2, R1, R).
later_x([], _, U, U).
later_x([f(_,T1,X,_,_,_)|Fs], T, U0, U) :-
    ( T1 > T -> U1 is U0+X ; U1 = U0 ), later_x(Fs, T, U1, U).

%! path(+Goal, +Rows, +Room, +NC, +Ex, -Path, -Amount) is semidet.
%
%  Bellman-Ford over classes. hold(C): a unit must leave C. got(C): a unit
%  has arrived in C. Exchanges go hold->got; a connector got(B)->hold(B2)
%  passes the unit on inside rows that contain both.
%  Path = [A-B, ...] exchanges in order.
path(Goal, Rows, Room, NC, Ex, Path, Amount) :-
    numlist(1, NC, Cs),
    row_table(Rows, Room, RT),
    findall(C, ( member(C, Cs), source(Goal, C, RT) ), Srcs),
    Srcs \== [],
    findall(C, ( member(C, Cs), sink(Goal, C, RT) ), Snks),
    Snks \== [],
    findall(B-B2, ( member(B, Cs), member(B2, Cs), B \== B2, connects(B, B2, RT) ), Conns),
    findall(A-B-Cost, ( member(A, Cs), member(B, Cs), A \== B,
                        Cell is (A-1)*NC+B, arg(Cell, Ex, X), X \== none,
                        arg(1, X, Cost) ), Arcs),
    length(DH, NC), maplist(=(none), DH), Hold =.. [h|DH],
    length(DG, NC), maplist(=(none), DG), Got =.. [g|DG],
    forall_set(Srcs, Hold),
    Rounds is NC + 1,
    relax_rounds(Rounds, Arcs, Conns, Hold, Got),
    findall(D-C, ( member(C, Snks), arg(C, Got, d(D,_)) ), Ds0),
    keysort(Ds0, [Best-End|_]),
    ( Goal == save -> Best < 0 ; true ),
    walk_back(End, Hold, Got, [], [], Start, Path),
    goal_amount(Goal, Start, End, Path, RT, Amount).

forall_set([], _).
forall_set([C|Cs], H) :- setarg(C, H, d(0, start)), forall_set(Cs, H).

row_table([], [], []).
row_table([row(S,_,Cs)|Rs], [R|Rm], [rt(S,R,Cs)|Out]) :- row_table(Rs, Rm, Out).

may_gain(C, RT) :- \+ ( member(rt(le,R,Cs), RT), R =< 0, memberchk(C, Cs) ).
may_lose(C, RT) :- \+ ( member(rt(ge,R,Cs), RT), R =< 0, memberchk(C, Cs) ).

source(save, C, RT) :- may_lose(C, RT).
source(fix(V), C, RT) :-
    nth1(V, RT, rt(S,_,Cs)),
    ( S == le -> memberchk(C, Cs) ; \+ memberchk(C, Cs) ),
    may_lose(C, RT).
sink(save, C, RT) :- may_gain(C, RT).
sink(fix(V), C, RT) :-
    nth1(V, RT, rt(S,_,Cs)),
    ( S == le -> \+ memberchk(C, Cs) ; memberchk(C, Cs) ),
    may_gain(C, RT).
connects(B, B2, RT) :-
    \+ ( member(rt(le,R,Cs), RT), R =< 0, memberchk(B, Cs), \+ memberchk(B2, Cs) ),
    \+ ( member(rt(ge,R,Cs), RT), R =< 0, memberchk(B2, Cs), \+ memberchk(B, Cs) ),
    member(rt(_,R0,Cs0), RT), R0 =< 0, memberchk(B, Cs0), memberchk(B2, Cs0), !.

relax_rounds(0, _, _, _, _) :- !.
relax_rounds(N, Arcs, Conns, Hold, Got) :-
    F = changed(false),
    ( member(A-B-C, Arcs), arg(A, Hold, d(D,_)), D1 is D+C,
      arg(B, Got, O), ( O == none -> true ; O = d(D0,_), D1 < D0 ),
      nb_setarg(B, Got, d(D1,A)), nb_setarg(1, F, true), fail ; true ),
    ( arg(B, Got, d(D,_)), arg(B, Hold, O), ( O == none -> true ; O = d(D0,_), D < D0 ),
      nb_setarg(B, Hold, d(D,B)), nb_setarg(1, F, true), fail ; true ),
    ( member(B-B2, Conns), arg(B, Got, d(D,_)),
      arg(B2, Hold, O), ( O == none -> true ; O = d(D0,_), D < D0 ),
      nb_setarg(B2, Hold, d(D,B)), nb_setarg(1, F, true), fail ; true ),
    ( F = changed(true) -> N1 is N-1, relax_rounds(N1, Arcs, Conns, Hold, Got) ; true ).

walk_back(B, Hold, Got, Seen, P0, Start, Path) :-
    \+ memberchk(B, Seen),
    arg(B, Got, d(_,A)),
    P1 = [A-B|P0],
    arg(A, Hold, d(_,From)),
    ( From == start -> Start = A, Path = P1
    ; walk_back(From, Hold, Got, [B|Seen], P1, Start, Path) ).

%  How far the rows let this path go. Each exchange can also touch rows in
%  passing, so bound by every row any step enters or leaves.
goal_amount(Goal, _, _, Path, RT, Amount) :-
    ( Goal = fix(V) -> nth1(V, RT, rt(_,R,_)), A0 is -R ; A0 = inf ),
    row_limits(RT, Path, A0, Amount).
row_limits([], _, A, A).
row_limits([rt(S,R,Cs)|RT], Path, A0, A) :-
    net(Path, Cs, 0, N),
    (   S == le, N > 0, R >= 0 -> L is R // N, A1 = L
    ;   S == ge, N < 0, R >= 0 -> L is R // (-N), A1 = L
    ;   A1 = inf
    ),
    ( A1 == inf -> A2 = A0 ; A0 == inf -> A2 = A1 ; A2 is min(A0, A1) ),
    row_limits(RT, Path, A2, A).
net([], _, N, N).
net([A-B|P], Cs, N0, N) :-
    ( memberchk(A, Cs) -> N1 is N0-1 ; N1 = N0 ),
    ( memberchk(B, Cs) -> N2 is N1+1 ; N2 = N1 ),
    net(P, Cs, N2, N).

path_amount([], _, A, A).
path_amount([A-B|P], Ex, M0, M) :-
    cell(A, B, Ex, c(_,R,_,_,_)),
    ( M0 == inf -> M1 = R ; M1 is min(M0, R) ),
    path_amount(P, Ex, M1, M).
cell(A, B, Ex, C) :-
    functor(Ex, _, S), NC is round(sqrt(S)), I is (A-1)*NC+B, arg(I, Ex, C).

%  Two steps may use the same block; apply one at a time and stop short if
%  an earlier step used up the room.
apply_path([], _, _, _, _).
apply_path(Path, Ex, Amount, Arr, Tot) :-
    path_blocks(Path, Ex, Bl), sort(Bl, Bs), length(Bl, L1), length(Bs, L2),
    ( L1 =:= L2 -> Am = Amount ; Am = 1 ),
    apply_steps(Path, Ex, Am, Arr, Tot).
path_blocks([], _, []).
path_blocks([A-B|P], Ex, [I|Is]) :- cell(A, B, Ex, c(_,_,I,_,_)), path_blocks(P, Ex, Is).
apply_steps([], _, _, _, _).
apply_steps([A-B|P], Ex, Am, Arr, Tot) :-
    cell(A, B, Ex, c(_,_,I,IA,IB)),
    arg(I, Arr, flex(Fs,Ne,D)),
    move(Fs, 1, IA, IB, Am, Fs1),
    setarg(I, Arr, flex(Fs1,Ne,D)),
    arg(A, Tot, VA), VA1 is VA-Am, setarg(A, Tot, VA1),
    arg(B, Tot, VB), VB1 is VB+Am, setarg(B, Tot, VB1),
    apply_steps(P, Ex, Am, Arr, Tot).
move([], _, _, _, _, []).
move([F|Fs], I, IA, IB, Am, [F1|Out]) :-
    F = f(J,T,X,Lo,Hi,P),
    (   I =:= IA -> X1 is X-Am, X1 >= Lo, F1 = f(J,T,X1,Lo,Hi,P)
    ;   I =:= IB -> X1 is X+Am, X1 =< Hi, F1 = f(J,T,X1,Lo,Hi,P)
    ;   F1 = F
    ),
    I1 is I+1, move(Fs, I1, IA, IB, Am, Out).

%% ------------------------------------------------------------------ %%
%%  Shrinking a node                                                   %%
%% ------------------------------------------------------------------ %%

%! tighten(+Blocks, +Scaled, +Lam, +U, +Ctx, -Blocks1) is semidet.
%  Drop every option that, at these row prices, would already cost more
%  than the best award found. Most blocks collapse to a single choice.
tighten(Blocks, KBlocks, Lam, U, G, Blocks1) :-
    G = ctx(Rows, NC, _, _),
    price_grain(K),
    maplist(whole_price(K), Lam, ILam),
    class_prices(Rows, ILam, NC, Pi),
    maplist(row_bound, Rows, Bs),
    dot(ILam, Bs, 0, Off),
    block_costs(KBlocks, Pi, 0, Tot, Costs),
    Slack is (U-1)*K - (Tot - Off),
    (   Slack < 0 -> fail
    ;   tighten_blocks(Blocks, Costs, K, Pi, Slack, Blocks1)
    ).

block_costs([], _, T, T, []).
block_costs([B|Bs], Pi, T0, T, [C|Cs]) :-
    block_min(B, Pi, C, _), !,
    T1 is T0 + C, block_costs(Bs, Pi, T1, T, Cs).

tighten_blocks([], _, _, _, _, []).
tighten_blocks([B|Bs], [C|Cs], K, Pi, Slack, [B1|Out]) :-
    B = block(I,D,A,Z,Es,Ne),
    Max is C + Slack,
    length(Es, N),
    tighten_entries(1, N, Es, D, A, Z, Ne, K, Pi, Max, Es1),
    B1 = block(I,D,A,Z,Es1,Ne),
    tighten_blocks(Bs, Cs, K, Pi, Slack, Out).

tighten_entries(I, N, Es, _, _, _, _, _, _, _, Es) :- I > N, !.
tighten_entries(I, N, Es0, D, A, Z, Ne, K, Pi, Max, Es) :-
    nth1(I, Es0, E, Rest),
    E = e(J,T,Zf,Ms,_,_,_,_),
    (   ( Ms == [] ; Zf == nz, Ms = [_] )
    ->  Es1 = Es0
    ;   findall(M, ( member(M, Ms),
                     within(J, T, nz, [M], I, Rest, D, A, Z, Ne, K, Pi, Max) ), Ms1),
        ( Zf == z, within(J, T, z, [], I, Rest, D, A, Z, Ne, K, Pi, Max) -> Zf1 = z ; Zf1 = nz ),
        ( Ms1 == Ms, Zf1 == Zf -> Es1 = Es0
        ; entry(J, T, Zf1, Ms1, E1, true), nth1(I, Es1, E1, Rest) )
    ),
    I1 is I + 1,
    tighten_entries(I1, N, Es1, D, A, Z, Ne, K, Pi, Max, Es).

within(J, T, Zf, Ms, I, Rest, D, A, Z, Ne, K, Pi, Max) :-
    entry(J, T, Zf, Ms, E, true),
    nth1(I, Es, E, Rest),
    scale_entries(Es, K, EsK),
    node(EsK, D, A, Z, Ne, Pi, node(LB,_,_,_)), !,
    LB =< Max.

%% ------------------------------------------------------------------ %%
%%  Branching                                                          %%
%% ------------------------------------------------------------------ %%

%! children(+Blocks, +Mix, +LB, +Lam, -Kids) is semidet.
%  Split where the solutions in the mix disagree most about which mode an
%  entry is in. Fails when they are the same solution.
children(Blocks, Mix, LB, Lam, Kids) :-
    pairs_keys_values(Mix, Ws, Sols),
    B0 = best(0.0, none, low),
    disagree(Blocks, Sols, Ws, 1, B0),
    nth1(BI, Blocks, block(Id,D,A,Z,Es,Ne), Others),
    (   B0 = best(_, at(BI, EI, X), _)
    ->  split_at(EI, Es, X, EsA, EsB)
    ;   % Same modes everywhere: repair normally finishes these. When it
        % does not, cut the range of a quantity the mix disagrees on.
        spread(Sols, Ws, BI, EI, X)
    ->  nth1(EI, Es, E, Rest),
        cut_entry(E, X, A1, B1),
        ( A1 == none -> EsA = none ; nth1(EI, EsA, A1, Rest) ),
        ( B1 == none -> EsB = none ; nth1(EI, EsB, B1, Rest) )
    ),
    ( arg(3, B0, high) -> Sides = [EsB, EsA] ; Sides = [EsA, EsB] ),
    findall(bb(LB, Bs, Cols, Lam),
            ( member(E1, Sides), E1 \== none,
              nth1(BI, Bs, block(Id,D,A,Z,E1,Ne), Others),
              Cols = [] ),
            Kids).

spread(Sols, Ws, BI, EI, X) :-
    Sols = [First|_],
    nth1(BI, First, _-Xs0), nth1(EI, Xs0, X0),
    findall(V, ( member(Sol, Sols), nth1(BI, Sol, _-Xs), nth1(EI, Xs, V) ), Vs),
    member(V1, Vs), V1 =\= X0, !,
    foldl(add_product, Vs, Ws, 0.0, S),
    sum_list(Ws, WT),
    min_list(Vs, Mn), max_list(Vs, Mx),
    X is max(Mn, min(Mx - 1, floor(S / WT))).

cut_entry(e(J,T,Z,Ms,_,_,_,_), X, A, B) :-
    findall(m(L,H1,P,F), ( member(m(L,H,P,F), Ms), L =< X, H1 is min(H,X) ), LowMs),
    findall(m(L1,H,P,F), ( member(m(L,H,P,F), Ms), H > X, L1 is max(L,X+1) ), HighMs),
    entry(J, T, Z, LowMs, A0, OkA),
    ( OkA == true -> A = A0 ; A = none ),
    entry(J, T, nz, HighMs, B0, OkB),
    ( OkB == true -> B = B0 ; B = none ).

disagree([], _, _, _, _).
disagree([block(_,_,_,NMax,Es,_)|Bs], Sols, Ws, I, Best) :-
    heads(Sols, Hs, Ts),
    (   Hs = [_-X0|Hr], \+ ( member(_-X1, Hr), X1 \== X0 )
    ->  true
    ;   pairs_values(Hs, Xss),
        disagree_entries(Es, Xss, Ws, NMax, I, 1, Best)
    ),
    I1 is I + 1,
    disagree(Bs, Ts, Ws, I1, Best).

disagree_entries([], _, _, _, _, _, _).
disagree_entries([E|Es], Xss, Ws, NMax, I, K, Best) :-
    heads(Xss, Xs, Ts),
    E = e(_,_,Z,Ms,_,_,_,_),
    (   ( Ms = [_], Z == nz ; Ms == []
        ; Ms = [m(1,_,_,0)], NMax >= 1000 )      % 0 or 1 upwards is no choice
    ->  true
    ;   mode_ids(Xs, Ms, Ids),
        sort(Ids, [Low,_|_])
    ->  weight_of(Ids, Low, Ws, 0.0, W0), sum_list(Ws, WT),
        Score is min(W0, WT - W0) + 1.0e-6,
        arg(1, Best, S0),
        (   Score > S0
        ->  split_point(Low, Ms, X),
            ( W0 >= WT - W0 -> Side = low ; Side = high ),
            nb_setarg(1, Best, Score), nb_setarg(2, Best, at(I,K,X)),
            nb_setarg(3, Best, Side)
        ;   true )
    ;   true
    ),
    K1 is K + 1,
    disagree_entries(Es, Ts, Ws, NMax, I, K1, Best).

mode_ids([], _, []).
mode_ids([X|Xs], Ms, [I|Is]) :-
    ( X =:= 0 -> I = 0
    ; findall(C-N, ( nth1(N, Ms, m(L,H,P,F)), X >= L, X =< H, C is P*X+F ), Cs),
      keysort(Cs, [_-I|_]) ),
    mode_ids(Xs, Ms, Is).
weight_of([], _, _, W, W).
weight_of([I|Is], L, [W|Ws], W0, W1) :-
    ( I =:= L -> W2 is W0+W ; W2 = W0 ), weight_of(Is, L, Ws, W2, W1).
split_point(0, _, 0) :- !.
split_point(I, Ms, X) :- nth1(I, Ms, m(X,_,_,_)).

%% ------------------------------------------------------------------ %%
%%  Small things for maplist and foldl                                 %%
%% ------------------------------------------------------------------ %%
%
%  Named rather than written as lambdas: SWI-Prolog 10 compiles a lambda on
%  first use, and a first use inside snapshot/1 is undone when it ends.

whole_price(K, L, I) :- I is max(0, round(L*K)).
to_float(X, Y) :- Y is float(X).
zero(_, 0.0).
dual_price(Y, L) :- L is max(0.0, -Y).
raise_short(Big, b(short(K),_,X,R), B) :- !, B = b(short(K),Big,X,R).
raise_short(_, B, B).
add_product(V, W, S0, S) :- S is S0 + V*W.
