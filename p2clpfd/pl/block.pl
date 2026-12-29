:- module(block, [
       entry/6, entry_cost/3, entry_mode/3, block_min/3,
       relaxed_min/2, close_entry/2, force_entry/2, split_at/5, exceptional/2
   ]).

/** <module> One block: a quantity to buy, split across entries

    block(Id, Demand, NMin, NMax, Entries, Nested, Carry)
        Quantities, one per entry, summing to Demand. Between NMin and NMax
        of them are non-zero. Nested = [T-Max, ...]: entries whose period is
        later than T may total at most Max (used by the multi-period model).
        Carry is what waiting one period saves on a unit; alloc.pl applies it.
        In a block with charges in its prices, it is what the block pays once
        if any of its quantities is an exception.

    e(Class, Period, Zero, Modes, Lo, Hi, Rate, Base)
        One quantity. In a one-period model Period can be x(From, To): any
        quantity outside that range is an exception, and alloc.pl counts them.
        No mode then has quantities on both sides of From or of To.
        Zero is `z` if it may be 0, `nz` if it must be active.
        Modes = [m(Lo,Hi,Price,Fixed), ...] in increasing order: an active
        quantity X lies in one mode and costs Price*X + Fixed. The last four
        fields are the linear relaxation Base + Rate*X over Lo..Hi, always
        at or below the true cost. Built by entry/6.

block_min/3 relaxes each entry to its line, fills demand cheapest-first, and
branches only where the relaxed answer breaks a rule (below a minimum order,
wrong price break, too few suppliers). The work does not depend on how many
units are bought. Everything is integer arithmetic.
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
            relax_modes(Modes, Zero, inf, Rate, 0, Base)
        )
    ).

%  An entry that may be 0 costs nothing at 0, so its line starts there and
%  Base stays 0. A charge can be negative once a rule has put a price on it.
relax_modes([], _, R, R, B, B).
relax_modes([m(Lo,Hi,P,F)|Ms], Z, R0, R, B0, B) :-
    (   F >= 0
    ->  R1 is P + F // Hi, B1 = B0
    ;   Z == z
    ->  R1 is P + F div Lo, B1 = B0
    ;   R1 = P, B1 is min(B0, F)
    ),
    ( R0 == inf -> R2 = R1 ; R2 is min(R0, R1) ),
    relax_modes(Ms, Z, R2, R, B1, B).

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

%! exceptional(+Period, +X) is semidet.
exceptional(x(From,To), X) :- ( X < From -> true ; X > To ).

%! entry_mode(+Modes, +X, -Mode) is semidet.
%  The cheapest mode that holds X.
entry_mode([M|Ms], X, Mode) :-
    M = m(L,H,P,F),
    (   X >= L, X =< H
    ->  C is P*X + F, better_mode(Ms, X, C, M, Mode)
    ;   entry_mode(Ms, X, Mode)
    ).
better_mode([], _, _, M, M).
better_mode([M1|Ms], X, C0, M0, M) :-
    M1 = m(L,H,P,F),
    (   X >= L, X =< H, C is P*X + F, C < C0
    ->  better_mode(Ms, X, C, M1, M)
    ;   better_mode(Ms, X, C0, M0, M)
    ).

%% ------------------------------------------------------------------ %%
%%  One block                                                          %%
%% ------------------------------------------------------------------ %%

%! block_min(+Block, -Cost, -Xs) is semidet.
%  Cheapest quantities for one block. Fails if none is legal.
block_min(block(I,D,NMin,NMax,Es,Nested,Once), Cost, Xs) :-
    Once > 0, !,
    block_min(block(I,D,NMin,NMax,Es,Nested,0), C0, Xs0),
    (   any_exceptional(Es, Xs0)
    ->  C1 is C0 + Once,
        (   keep_rules(Es, Es1), block_min(block(I,D,NMin,NMax,Es1,Nested,0), C2, Xs2), C2 =< C1
        ->  Cost = C2, Xs = Xs2
        ;   Cost = C1, Xs = Xs0 )
    ;   Cost = C0, Xs = Xs0 ).
block_min(block(_,D,NMin,NMax,Es,Nested,_), Cost, Xs) :-
    node(Es, D, NMin, NMax, Nested, Node),
    search(Node, D, NMin, NMax, Nested, none, best(Cost, Xs)).

%! relaxed_min(+Block, -LB) is semidet.
%  A quick lower bound on block_min/3. Fails if it can see none is legal.
relaxed_min(block(I,D,NMin,NMax,Es,Nested,Once), LB) :-
    Once > 0, !,
    relaxed_min(block(I,D,NMin,NMax,Es,Nested,0), LB0),
    LB1 is LB0 + Once,
    (   keep_rules(Es, Es1), relaxed_min(block(I,D,NMin,NMax,Es1,Nested,0), LB2)
    ->  LB is min(LB1, LB2)
    ;   LB = LB1 ).
relaxed_min(block(_,D,NMin,NMax,Es,Nested,_), LB) :-
    node(Es, D, NMin, NMax, Nested, node(LB,_,_,_)).

any_exceptional([e(_,T,_,_,_,_,_,_)|Es], [X|Xs]) :-
    ( X > 0, exceptional(T, X) -> true ; any_exceptional(Es, Xs) ).

%! keep_rules(+Entries, -Entries1) is semidet.
%  Without the modes that are exceptions. The order stays, so answers do too.
keep_rules([], []).
keep_rules([E|Es], [E1|Out]) :-
    E = e(J,T,Z,Ms,_,_,_,_),
    (   compound(T), exclude(exceptional_mode(T), Ms, Ms1), Ms1 \== Ms
    ->  entry(J, T, Z, Ms1, E1, true)
    ;   E1 = E ),
    keep_rules(Es, Out).
exceptional_mode(T, m(L,_,_,_)) :- exceptional(T, L).

%  node(LB, Es, Xs, Branch): Branch is `exact` when the relaxed answer is
%  legal at its relaxed cost, else where to split.
node(Es0, D, NMin, NMax, Nested, node(LB, Es, Xs, Branch)) :-
    count_rules(Es0, NMin, NMax, Es),
    fill(Es, D, Nested, Xs, Marg, LB0),
    assess(Es, Xs, 0, Active, 0, Gap, 1, none, Where),
    (   Active < NMin
    ->  Short is NMin - Active,
        activation(Es, Xs, 1, Marg, Incs0),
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

%! fill(+Entries, +Demand, +Nested, -Xs, -Marginal, -LB) is semidet.
%  Minimum of the relaxation: everyone at Lo, then cheapest rate first.
fill(Es, D, Nested, Xs, Marg, LB) :-
    rates(Es, D, Rem, 0, LB0, Keys0),
    Rem >= 0,
    keysort(Keys0, Keys),
    (   Nested == []
    ->  pour(Keys, Rem, LB0, LB, Marg)
    ;   nested_room(Nested, Es, Room),
        pour_nested(Keys, Rem, Room, LB0, LB, Marg)
    ),
    xs(Keys0, Xs).

rates([], Rem, Rem, LB, LB, []).
rates([e(_,T,_,_,Lo,Hi,R,B)|Es], D0, D, LB0, LB, [R-x(Lo,Hi,T,_)|Ks]) :-
    D1 is D0 - Lo,
    LB1 is LB0 + B + R*Lo,
    rates(Es, D1, D, LB1, LB, Ks).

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
assess([], [], A, A, G, G, _, W, W).
assess([E|Es], [X|Xs], A0, A, G0, G, I, W0, W) :-
    E = e(_,_,Z,Ms,_,_,R,B),
    (   X =:= 0, Z == z
    ->  A1 = A0, G1 = G0, W1 = W0
    ;   A1 is A0 + 1,
        (   Z == nz, Ms = [_]
        ->  G1 = G0, W1 = W0
        ;   mode_costs(Ms, X, inf, C),
            (   C == inf
            ->  ( G0 == illegal -> G1 = G0, W1 = W0 ; G1 = illegal, W1 = I )
            ;   D is C - R*X - B,
                (   G0 \== illegal, D > G0
                ->  G1 = D, W1 = I
                ;   G1 = G0, W1 = W0
                )
            )
        )
    ),
    I1 is I + 1,
    assess(Es, Xs, A1, A, G1, G, I1, W1, W).

%  Least extra cost of switching on each idle entry, given the marginal
%  price of a unit. By duality the sum of the cheapest few is a valid
%  addition to the bound.
activation([], [], _, _, []).
activation([e(_,_,Z,Ms,_,_,_,_)|Es], [X|Xs], I, Marg, Out) :-
    (   X =:= 0, Z == z, Ms \== []
    ->  Shift is -Marg,
        cheapest_start(Ms, Shift, inf, Inc),
        Out = [Inc-I|Out1]
    ;   Out = Out1
    ),
    I1 is I + 1,
    activation(Es, Xs, I1, Marg, Out1).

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
search(node(LB, Es, Xs, Branch), D, NMin, NMax, Ne, B0, B) :-
    (   B0 = best(U,_), LB >= U
    ->  B = B0
    ;   Branch == exact
    ->  B = best(LB, Xs)
    ;   try_as_is(Es, Xs, NMin, NMax, B0, B1),
        Branch = on(I, _),
        nth1(I, Xs, X),
        split_at(I, Es, X, EsA, EsB),
        ( EsA \== none, node(EsA, D, NMin, NMax, Ne, NA) -> true ; NA = none ),
        ( EsB \== none, node(EsB, D, NMin, NMax, Ne, NB) -> true ; NB = none ),
        ordered(NA, NB, N1, N2),
        search_opt(N1, D, NMin, NMax, Ne, B1, B2),
        search_opt(N2, D, NMin, NMax, Ne, B2, B)
    ),
    B \== none.

search_opt(none, _, _, _, _, B, B) :- !.
search_opt(N, D, NMin, NMax, Ne, B0, B) :-
    ( search(N, D, NMin, NMax, Ne, B0, B1) -> B = B1 ; B = B0 ).

ordered(none, B, B, none) :- !.
ordered(A, none, A, none) :- !.
ordered(A, B, N1, N2) :-
    A = node(LA,_,_,_), B = node(LB,_,_,_),
    ( LB < LA -> N1 = B, N2 = A ; N1 = A, N2 = B ).

%  The relaxed quantities may be legal at a higher true cost: that is an
%  incumbent for free.
try_as_is(Es, Xs, NMin, NMax, B0, B) :-
    (   true_cost(Es, Xs, 0, C, 0, A),
        A >= NMin, A =< NMax,
        ( B0 = best(U,_) -> C < U ; true )
    ->  B = best(C, Xs)
    ;   B = B0
    ).

true_cost([], [], C, C, A, A).
true_cost([E|Es], [X|Xs], C0, C, A0, A) :-
    entry_cost(E, X, CX),
    C1 is C0 + CX,
    ( X > 0 -> A1 is A0 + 1 ; A1 = A0 ),
    true_cost(Es, Xs, C1, C, A1, A).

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
