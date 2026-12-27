:- module(terms, [terms_bound/6, level_bound/4, chosen_levels/2]).

/** <module> A bound that sees what each supplier's terms ask for

alloc.pl prices every block at the best terms still open, as if each rebate
were already earned and any number of suppliers could be used. That is always
too cheap, and with many suppliers it stays too cheap until most of them have
been settled one by one.

This module closes most of that gap at once. Every entry is counted twice:
once in its block, which has to be filled, and once in its supplier's whole
award, which has to earn its terms. A charge Mu per unit moves cost from one
to the other:

    blocks      every block at its cheapest, at (price - Mu) per unit
    suppliers   each supplier at the level that costs least, where a level
                costs what its worse factor adds, plus Mu per unit, and must
                reach the units or spend it asks for

For any Mu the two parts add up to a proven lower bound. A subgradient method
looks for the Mu where the two agree on who supplies what. It runs in floats;
each bound comes from whole charges and integer arithmetic.
*/

:- set_prolog_flag(optimise, true).
:- use_module(library(lists)).
:- use_module(library(apply)).
:- use_module(library(pairs)).
:- use_module(block).

:- meta_predicate terms_bound(+, +, 2, +, -, -).

%! terms_bound(+Node, +Mu0, :Fill, +Limits, -Mu, -Bound) is det.
%
%  Node   = t(Blocks, Charged, Switches, Factors, NClasses, Grain, MaxOn)
%           with Blocks at spend and Charged at the node's charges.
%  Mu0    = the charges to start from: one per entry in order, or `none`.
%  Fill   called as call(Fill, Blocks, Cost-Solution): every block at its
%           cheapest.
%  Limits = lim(Rounds, Target, Deadline): stop at a bound of Target.
%  Bound  = b(Total, Slots, Levels) in 1/Grain; see level_bound/4.
terms_bound(t(Bs, CBs, Sws, Fs, NC, Grain, MaxOn), Mu0, Fill, lim(Rounds, Target, DL), Mu, Bound) :-
    entries(Bs, 1, M, Items0),
    M1 is M - 1,
    ( Mu0 == none -> length(L0, M1), maplist(=(0), L0), MuA =.. [mu|L0] ; MuA = Mu0 ),
    keysort(Items0, Items1), group_pairs_by_key(Items1, ByClass),
    members(Sws, NC, Fs, Grain, ByClass, Mine),
    weights(Bs, Sws, Ws),
    B = best(none, MuA, none),
    ascend(Rounds, 1.0, 0, w(CBs, Mine, MaxOn, Ws, M1, Target, DL), Fill, MuA, B),
    B = best(_, Mu, Bound).

%  Items = Class-it(Entry number, [pt(Units, Spend), ...]). Between two points
%  cost is a straight line, so the cheapest quantity is always at one of them.
%  The common case of one price from nothing up is all(Entry, Units, Spend):
%  the line starts at zero, so it is nothing or everything.
entries([], N, N, []).
entries([block(_,_,_,_,Es,_,_)|Bs], N0, N, Items) :-
    block_entries(Es, N0, N1, Items, Rest), entries(Bs, N1, N, Rest).
block_entries([], N, N, Is, Is).
block_entries([e(J,_,Z,Ms,_,_,_,_)|Es], N0, N, Items, Rest) :-
    N1 is N0 + 1,
    (   Ms == [] -> Items = Is
    ;   Z == z, Ms = [m(_,H,P,0)] -> S is P*H, Items = [J-all(N0,H,S)|Is]
    ;   points(Ms, Ps), ( Z == z -> Pts = [pt(0,0)|Ps] ; Pts = Ps ),
        Items = [J-it(N0,Pts)|Is] ),
    block_entries(Es, N1, N, Is, Rest).
points([], []).
points([m(L,H,P,F)|Ms], [pt(L,A),pt(H,B)|Ps]) :- A is P*L + F, B is P*H + F, points(Ms, Ps).

%  A step in Mu is worth more on a dear part than on a cheap one. An entry
%  whose supplier has no switch has no second side: its Mu must stay 0.
weights(Bs, Sws, Ws) :-
    findall(J, ( member(sw(Js,_,_,_), Sws), member(J, Js) ), Switched),
    findall(W, ( member(block(_,_,_,_,Es,_,_), Bs), member(e(J,_,_,Ms,_,_,_,_), Es),
                 ( Ms = [m(_,_,P,_)|_], memberchk(J, Switched) -> W is float(max(1, abs(P)))**2 ; W = 0.0 ) ), L),
    Ws =.. [w|L].

%  Mine = [s(Lo, Hi, FirstIsOff, Levels, Items), ...], one per switch. Levels =
%  [l(Number, Kind, Units, Spend, Extra), ...] that are still open.
members([], _, _, _, _, []).
members([sw(Js,Lo,Hi,Lv)|Ss], NC, Fs, Grain, ByClass, [s(Lo,Hi,Off,Ls,Items)|Out]) :-
    Lv = [lv(K,_,_,_)|_],
    ( K == off -> Off = true ; Off = false ),
    nth0(Hi, Lv, lv(_,_,_,Best)),
    findall(l(I,Kd,U,Sp,X),
            ( between(Lo, Hi, I), nth0(I, Lv, lv(Kd,U,Sp,F)), X is (F - Best)*Grain ), Ls),
    findall(Its, ( member(J, Js), memberchk(J-Its, ByClass) ), Lists),
    append(Lists, Items),
    members(Ss, NC, Fs, Grain, ByClass, Out).

%% ------------------------------------------------------------------ %%
%%  The search for Mu                                                  %%
%% ------------------------------------------------------------------ %%

ascend(0, _, _, _, _, _, _) :- !.
ascend(N, Step, Stall, W, Fill, Mu, B) :-
    W = w(CBs, Mine, MaxOn, Ws, M, Target, DL),
    shift_blocks(CBs, 1, Mu, Bs),
    (   call(Fill, Bs, Fine-Sol)
    ->  true
    ;   Fine = inf ),
    Fine \== inf, !,
    maplist(supplier_levels(Mu), Mine, Levels),
    slots(MaxOn, Mine, Slots),
    choose(Slots, Mine, Levels, Total0, Taken),
    Total is Fine + Total0,
    arg(1, B, Old),
    (   ( Old == none ; Total > Old )
    ->  nb_setarg(1, B, Total), nb_setarg(2, B, Mu), nb_setarg(3, B, b(Total, Slots, Mine-Levels)),
        Stall1 = 0, Step1 = Step
    ;   Stall1 is (Stall + 1) mod 6,
        ( Stall1 =:= 0 -> Step1 is Step / 1.6 ; Step1 = Step ) ),
    (   ( Total >= Target ; Step1 < 0.01 ; past(DL) )
    ->  true
    ;   length(Gs, M), maplist(=(0), Gs), G =.. [g|Gs],
        take(Taken, G),
        less_blocks(Sol, 1, G),
        norm(1, M, G, Ws, 0.0, Norm),
        (   Norm =:= 0.0
        ->  true
        ;   Rate is Step1 * (Target - Total) / Norm,
            Mu =.. [_|Mus0], G =.. [_|Gl], Ws =.. [_|Wl],
            maplist(moved(Rate), Mus0, Gl, Wl, Mus1),
            Mu1 =.. [mu|Mus1],
            N1 is N - 1,
            ascend(N1, Step1, Stall1, W, Fill, Mu1, B)
        )
    ).
ascend(_, _, _, _, _, _, _).

past(inf) :- !, fail.
past(DL) :- get_time(T), T >= DL.

moved(Rate, M0, G, W, M) :- ( G =:= 0 -> M = M0 ; M is M0 + round(Rate*G*W) ).
norm(I, M, _, _, S, S) :- I > M, !.
norm(I, M, G, Ws, S0, S) :-
    arg(I, G, X), ( X =:= 0 -> S1 = S0 ; arg(I, Ws, W), S1 is S0 + X*X*W ), I1 is I + 1, norm(I1, M, G, Ws, S1, S).

shift_blocks([], _, _, []).
shift_blocks([block(Id,D,A,Z,Es0,Ne,H)|Bs0], K0, Mu, [block(Id,D,A,Z,Es,Ne,H)|Bs]) :-
    shift_entries(Es0, K0, K, Mu, Es), shift_blocks(Bs0, K, Mu, Bs).
shift_entries([], K, K, _, []).
shift_entries([E0|Es0], K0, K, Mu, [E|Es]) :-
    arg(K0, Mu, M),
    (   M =:= 0 -> E = E0
    ;   E0 = e(J,T,Z,Ms,Lo,Hi,_,_),
        (   Ms = [m(L,H,P,0)]
        ->  Q is P - M, E = e(J,T,Z,[m(L,H,Q,0)],Lo,Hi,Q,0)
        ;   shift_modes(Ms, M, Ms1), entry(J, T, Z, Ms1, E, _) )
    ),
    K1 is K0 + 1, shift_entries(Es0, K1, K, Mu, Es).
shift_modes([], _, []).
shift_modes([m(L,H,P,F)|Ms], M, [m(L,H,Q,F)|Out]) :- Q is P - M, shift_modes(Ms, M, Out).

take([], _).
take([Xs|Ts], G) :- take_xs(Xs, G), take(Ts, G).
take_xs([], _).
take_xs([K-X|Xs], G) :- setarg(K, G, X), take_xs(Xs, G).
less_blocks([], _, _).
less_blocks([_-Xs|Ss], K0, G) :- less_xs(Xs, K0, K, G), less_blocks(Ss, K, G).
less_xs([], K, K, _).
less_xs([X|Xs], K0, K, G) :-
    ( X =:= 0 -> true ; arg(K0, G, V), V1 is V - X, setarg(K0, G, V1) ),
    K1 is K0 + 1, less_xs(Xs, K1, K, G).

%% ------------------------------------------------------------------ %%
%%  One supplier                                                       %%
%% ------------------------------------------------------------------ %%

%  Levels = [v(Number, Kind, Value, Quantities), ...]; Value is inf when
%  winning everything they can still win does not reach the level.
supplier_levels(Mu, s(_,_,_,Ls,Items), Vs) :- maplist(level_value(Items, Mu), Ls, Vs).

level_value(_, _, l(I,off,_,_,_), v(I,off,0,[])) :- !.
level_value(Items, Mu, l(I,on,U,Sp,X), v(I,on,V,Xs)) :-
    (   Sp > 0 -> Need = spend, T = Sp ; Need = units, T = U ),
    pick(Items, Mu, X, 0, Need, 0, V0, 0, Got, Xs0, []),
    (   Got >= T
    ->  V = V0, Xs = Xs0
    ;   short(Items, Mu, X, Need, Rs, 0, Extra),
        (   Got + Extra < T
        ->  V = inf, Xs = []
        ;   msort(Rs, Sorted),
            Gap is T - Got,
            fill_up(Sorted, Gap, R, More),
            Th is max(0, floor(R)),
            pick(Items, Mu, X, Th, Need, 0, V1, 0, _, _, []),
            V is V1 + Th*T,
            merge_more(More, Xs0, Xs)
        )
    ).

%  Each entry at its cheapest point when a coin of spend costs X more and
%  what the level needs is rewarded with Th.
pick([], _, _, _, _, V, V, G, G, Xs, Xs).
pick([all(K,Q,S)|Is], Mu, X, Th, Need, V0, V, G0, G, Out, End) :- !,
    arg(K, Mu, M),
    (   Need == spend
    ->  C is (X - Th)*S + M*Q,
        ( C < 0 -> V1 is V0 + C, G1 is G0 + S, Out = [K-Q|Rest] ; V1 = V0, G1 = G0, Out = Rest )
    ;   C is X*S + (M - Th)*Q,
        ( C < 0 -> V1 is V0 + C, G1 is G0 + Q, Out = [K-Q|Rest] ; V1 = V0, G1 = G0, Out = Rest )
    ),
    pick(Is, Mu, X, Th, Need, V1, V, G1, G, Rest, End).
pick([it(K,Pts)|Is], Mu, X, Th, Need, V0, V, G0, G, Out, End) :-
    arg(K, Mu, M),
    ( Need == spend -> A is X - Th, B = M ; A = X, B is M - Th ),
    Pts = [pt(Q0,S0)|Ps], C0 is A*S0 + B*Q0,
    cheapest(Ps, A, B, C0, Q0, S0, C, Q, S),
    V1 is V0 + C,
    ( Need == spend -> G1 is G0 + S ; G1 is G0 + Q ),
    ( Q =:= 0 -> Out = Rest ; Out = [K-Q|Rest] ),
    pick(Is, Mu, X, Th, Need, V1, V, G1, G, Rest, End).
cheapest([], _, _, C, Q, S, C, Q, S).
cheapest([pt(Q1,S1)|Ps], A, B, C0, Q0, S0, C, Q, S) :-
    C1 is A*S1 + B*Q1,
    ( C1 < C0 -> cheapest(Ps, A, B, C1, Q1, S1, C, Q, S) ; cheapest(Ps, A, B, C0, Q0, S0, C, Q, S) ).

%  What more each entry could add towards the level, and at what rate.
short([], _, _, _, [], E, E).
short([all(K,Q,S)|Is], Mu, X, Need, Rs, E0, E) :- !,
    arg(K, Mu, M),
    C is X*S + M*Q,
    ( Need == spend -> D = S ; D = Q ),
    (   C >= 0, D > 0
    ->  R is float(C) / D, E1 is E0 + D, Rs = [r(R,D,K,0,Q)|Rs1]
    ;   E1 = E0, Rs = Rs1 ),
    short(Is, Mu, X, Need, Rs1, E1, E).
short([it(K,Pts)|Is], Mu, X, Need, Rs, E0, E) :-
    arg(K, Mu, M),
    Pts = [pt(Q0,S0)|Ps], C0 is X*S0 + M*Q0,
    cheapest(Ps, X, M, C0, Q0, S0, C, Q, S),
    last(Pts, pt(Q1,S1)),
    ( Need == spend -> D is S1 - S ; D is Q1 - Q ),
    (   D > 0
    ->  R is float(X*S1 + M*Q1 - C) / D, E1 is E0 + D, Rs = [r(R,D,K,Q,Q1)|Rs1]
    ;   E1 = E0, Rs = Rs1 ),
    short(Is, Mu, X, Need, Rs1, E1, E).

fill_up([r(R0,D,K,Q,Q1)|Rs], Gap, R, More) :-
    (   ( D >= Gap ; Rs == [] )
    ->  R = R0, Part is Q + (Q1 - Q)*min(1.0, float(Gap)/D), More = [K-Part]
    ;   Gap1 is Gap - D, More = [K-Q1|More1], fill_up(Rs, Gap1, R, More1)
    ).

%  Later entries win in take_xs/2, so what was added goes last.
merge_more(More, Xs0, Xs) :- append(Xs0, More, Xs).

%% ------------------------------------------------------------------ %%
%%  All suppliers                                                      %%
%% ------------------------------------------------------------------ %%

%  How many of the suppliers who may still be off can be on.
slots(inf, _, inf) :- !.
slots(Max, Mine, Slots) :-
    aggregate_on(Mine, 0, On), Slots is Max - On.
aggregate_on([], N, N).
aggregate_on([S|Ss], N0, N) :- ( may_be_off(S) -> N1 = N0 ; N1 is N0 + 1 ), aggregate_on(Ss, N1, N).
may_be_off(s(0,_,true,_,_)).

choose(Slots, Mine, Levels, Total, Taken) :-
    margins(Mine, Levels, Fixed, Free),
    sum_values(Fixed, 0, T0),
    keysort(Free, Sorted),
    first_slots(Slots, Sorted, Used),
    sum_values(Used, T0, Total),
    findall(Xs, ( ( member(_-Xs, Fixed) ; member(_-Xs, Used) ), Xs \== [] ), Taken).

margins([], [], [], []).
margins([S|Ss], [Vs|Vss], Fixed, Free) :-
    cheapest_on(Vs, V-Xs),
    (   \+ may_be_off(S) -> Fixed = [V-Xs|F1], Free = R1
    ;   V \== inf, V < 0 -> Fixed = F1, Free = [V-Xs|R1]
    ;   Fixed = F1, Free = R1 ),
    margins(Ss, Vss, F1, R1).
cheapest_on(Vs, Best) :-
    findall(V-Xs, ( member(v(_,on,V,Xs), Vs), V \== inf ), L),
    ( L == [] -> Best = inf-[] ; keysort(L, [Best|_]) ).

first_slots(inf, L, L) :- !.
first_slots(N, L, Used) :- ( N > 0, L = [X|Xs] -> N1 is N - 1, Used = [X|U1], first_slots(N1, Xs, U1) ; Used = [] ).

%  A supplier who cannot reach any level left to them makes the node
%  impossible; a very large cost says so.
sum_values([], S, S).
sum_values([V-_|Vs], S0, S) :- ( V == inf -> S1 is S0 + (1 << 200) ; S1 is S0 + V ), sum_values(Vs, S1, S).

%! level_bound(+Bound, ?Switch, ?Level, -LB) is nondet.
%  The bound when this switch (counted from 1) ends at this level.
level_bound(b(Total, Slots, Mine-Levels), I, L, LB) :-
    margins(Mine, Levels, Fixed, Free),
    sum_values(Fixed, 0, T0),
    keysort(Free, Sorted), first_slots(Slots, Sorted, Used), sum_values(Used, T0, All),
    nth1(I, Mine, S), nth1(I, Levels, Vs),
    cheapest_on(Vs, Own-_),
    (   may_be_off(S)
    ->  ( Own \== inf, Own < 0, select(Own-_, Sorted, Others) -> true ; Others = Sorted ),
        first_slots(Slots, Others, U0), sum_values(U0, T0, Without),
        ( Slots == inf -> S1 = inf ; S1 is Slots - 1 ),
        ( S1 == inf -> With = Without ; S1 < 0 -> With = none ; first_slots(S1, Others, U1), sum_values(U1, T0, With) )
    ;   ( Own == inf -> Own0 is 1 << 200 ; Own0 = Own ), With is All - Own0, Without = none
    ),
    member(v(L,Kind,V,_), Vs),
    (   Kind == off -> Part = Without
    ;   ( V == inf ; With == none ) -> Part = none
    ;   Part is With + V ),
    ( Part == none -> LB = inf ; LB is Total - All + Part ).

%! chosen_levels(+Bound, -Levels) is semidet.
%  The level the bound picked for each switch, in order.
chosen_levels(b(_, Slots, Mine-Levels), Ls) :-
    findall(V-I, ( nth1(I, Mine, S), may_be_off(S), nth1(I, Levels, Vs),
                   cheapest_on(Vs, V-_), V \== inf, V < 0 ), Free),
    keysort(Free, Sorted), first_slots(Slots, Sorted, Used),
    findall(L, ( nth1(I, Mine, S), nth1(I, Levels, Vs),
                 ( may_be_off(S), \+ memberchk(_-I, Used) -> L = 0
                 ; findall(V-L1, ( member(v(L1,on,V,_), Vs), V \== inf ), VL), keysort(VL, [_-L|_]) ) ), Ls),
    same_length(Ls, Mine).
