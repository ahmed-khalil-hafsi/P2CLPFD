:- module(alloc, [optimize/3]).

/** <module> Exact allocation optimizer

The numeric core. It knows nothing about parts, suppliers or CSV files. It
minimizes the cost of

    event(Blocks, Rows, Switches, Packs, NClasses, Unit, MaxOn)

    Blocks    see block.pl. Prices are spend: what is paid before rebates.

    row(Id, Sense, Bound, Weights, Plain)
        sum of Weight * Total =< Bound (le) or >= Bound (ge), over the totals
        in Weights = [Index-Weight, ...]. Total J is the units of class J and
        total NClasses+J its spend. Total 2*NClasses+2 is the number of
        exceptions, see block.pl, and the next one that of blocks with any. Plain is the list of classes when the row
        is a plain count of units, else `none`.

    sw(Classes, Lo, Hi, Levels)
        A supplier whose terms depend on how much they win in all. Levels =
        [lv(Kind, Units, Spend, Factor), ...] from least to most: at least so
        many units and so much spend, and every unit of spend then costs
        Factor. Kind is `off` for "wins nothing", else `on`. The level is
        known to lie between Lo and Hi (from 0).

    pack(BlockIndexes, [bundle([at(Block, Entry, Rivals), ...]), ...])
        Entries that are all used or all unused. Rivals are the entries of
        the same block that cannot be used next to it.

    Unit      Factor of a supplier without a switch. Costs come out in
              1/Unit of the money in the blocks.
    MaxOn     At most this many switches may be on, or inf.

How it works:

  1. *One block* is solved by block.pl.

  2. *Rows that do not bind* cost nothing: solve every block alone; if the
     rows happen to hold, that is the optimum.

  3. *Rows that bind* get a price. Charging for each unit, or each coin of
     spend, on a full row separates the blocks again, and for any charge the
     separated optimum is a proven lower bound. A small linear program over
     the answers seen so far (column generation, lp.pl) finds the best
     charges; mend.pl turns the answers into a legal award.

  4. *Switches* start with their best terms and no obligation, which can only
     be too cheap. *Packs* are solved together. Branching settles whatever
     the answers disagree on: first switches, then modes, then quantities.

Everything that decides is integer arithmetic, so "optimal" means optimal.
*/

:- set_prolog_flag(optimise, true).
:- use_module(library(lists)).
:- use_module(library(apply)).
:- use_module(library(pairs)).
:- use_module(library(record)).
:- use_module(library(assoc)).
:- use_module(block).
:- use_module(lp).
:- use_module(mend).
:- use_module(terms).

%  What stays the same through the search, what one node adds to it, and what
%  mend.pl needs of both. Each field has a reader, such as g_rows(G, Rows).
:- record g(blocks, rows, sws, packs, in_pack, nc, unit, max_on, start, deadline, gap, ceil, level, grain, size).
:- record n(blocks, rows, bounds, scales, factors).

%! optimize(+Event, +Options, -Result) is det.
%
%  Result = optimal(Cost, Solution)
%         | feasible(Cost, LowerBound, Solution)   stopped early
%         | infeasible                             proven
%         | unknown(LowerBound)                    time ran out, none found
%  Solution = [Id-Xs, ...] in block order.
%  Options: gap(inf) stop at the first award; gap(G) after 2 seconds, stop once within G (0.000001 = a
%  millionth) of the bound; gap(near(A)) stop once that is an eighth of the way
%  from the award to a cost of A, or soon after finding an award; deadline(T)
%  absolute time; cutoff(U) ignore costs >= U (then `infeasible` means
%  "nothing cheaper than U").
optimize(event(Blocks, Rows0, Sws, Packs, NC, Unit, MaxOn), Options, Result) :-
    ( memberchk(deadline(DL), Options) -> true ; DL = inf ),
    ( memberchk(cutoff(Cut), Options) -> true ; Cut = inf ),
    ( memberchk(gap(Gap), Options) -> true ; Gap = 0 ),
    class_limits(Blocks, NC, Maxes),
    exclude(slack_row(Maxes), Rows0, Rows),
    spend_level(Blocks, Level, Size),
    grain(Rows, Sws, NC, Grain),
    ceiling_cost(Blocks, Unit, 0, Ceil),
    pack_flags(Packs, Blocks, InPack),
    get_time(T0),
    G = g(Blocks, Rows, Sws, Packs, InPack, NC, Unit, MaxOn, T0, DL, Gap, Ceil, Level, Grain, Size),
    S = st(none, none, Cut, 0, none),        % best cost, solution, cutoff, nodes, last polished
    branch([bb(0, Blocks, Sws, [], none)], G, S, LBEnd),
    S = st(U, Best, _, _, _),
    (   LBEnd == done
    ->  ( U == none -> Result = infeasible ; Result = optimal(U, Best) )
    ;   U == none
    ->  Result = unknown(LBEnd)
    ;   LBEnd >= U
    ->  Result = optimal(U, Best)
    ;   Result = feasible(U, LBEnd, Best)
    ).

geq(_, inf) :- !, fail.
geq(A, B) :- A >= B.

zeros(N, T) :- length(L, N), maplist(=(0), L), T =.. [z|L].

%  Row charges are whole multiples of 1/Grain. A charge on spend is a small
%  fraction, so it needs a finer grain than a charge per unit.
grain(Rows, Sws, NC, Grain) :-
    findall(W, ( member(row(_,_,_,Ws,none), Rows), member(I-W0, Ws), I > NC, I =< 2*NC, W is abs(W0) ), L),
    (   L == [], \+ ( member(sw(_,_,_,Lv), Sws), member(lv(_,_,Sp,_), Lv), Sp > 0 )
    ->  Grain = 1024
    ;   max_list([1|L], W),
        Grain is 1048576 << max(0, msb(W) - 5)
    ).

%  Typical spend per unit and units per block, to put rows on spend, on units
%  and on exceptions on one scale.
spend_level(Blocks, Level, Size) :-
    findall(D-V, ( member(block(_,D,_,_,Es,_,_), Blocks), member(e(_,_,_,[m(_,_,P,_)|_],_,_,_,_), Es),
                   V is D*abs(P) ), DV),
    pairs_keys_values(DV, Ds, Vs), sum_list(Ds, D), sum_list(Vs, V),
    Level is max(1.0, V / max(1, D)),
    length(Ds, N), Size is max(1.0, D / max(1, N)).

class_limits(Blocks, NC, Maxes) :-
    N is 2*NC + 2, N1 is N + 1, zeros(N1, Maxes),
    ( member(block(_,_,_,_,Bes,_,_), Blocks), once(( member(e(_,Tb,_,Msb,_,_,_,_), Bes), member(m(Lb,_,_,_), Msb), exceptional(Tb, Lb) )),
      add_to(Maxes, N1, 1), fail ; true ),
    ( member(block(_,D,_,_,Es,_,_), Blocks), member(e(J,T,_,Ms,_,Hi,_,_), Es),
      add_to(Maxes, J, min(Hi, D)),
      ( member(m(L,_,_,_), Ms), exceptional(T, L) -> add_to(Maxes, N, 1) ; true ),
      findall(C, ( member(m(_,H,P,F), Ms), C is P*min(H,D) + F ), Cs), Cs \== [],
      max_list(Cs, C), add_to(Maxes, NC+J, C),
      fail ; true ).
add_to(T, I0, X) :- I is I0, arg(I, T, V), V1 is V + X, nb_setarg(I, T, V1).

slack_row(Maxes, row(_,le,B,Ws,_)) :- most_activity(Ws, Maxes, 0, S), S =< B.
slack_row(_, row(_,ge,B,Ws,_)) :- B =< 0, \+ ( member(_-W, Ws), W < 0 ).
most_activity([], _, S, S).
most_activity([I-W|Ws], T, S0, S) :-
    ( W > 0 -> arg(I, T, V), S1 is S0 + W*V ; S1 = S0 ), most_activity(Ws, T, S1, S).

%  No legal award can cost more than this.
ceiling_cost([], _, C, C).
ceiling_cost([block(_,D,_,_,Es,_,_)|Bs], Unit, C0, C) :-
    worst(Es, D, 0, W), C1 is C0 + W*Unit, ceiling_cost(Bs, Unit, C1, C).
worst([], _, W, W).
worst([e(_,_,_,Ms,_,_,_,_)|Es], D, W0, W) :-
    findall(V, ( member(m(_,H,P,F), Ms), V is max(0, P*min(H,D)) + max(0, F) ), Vs),
    ( Vs == [] -> W1 = W0 ; max_list(Vs, V), W1 is W0 + V ),
    worst(Es, D, W1, W).

pack_flags([], _, none) :- !.
pack_flags(Packs, Blocks, Flags) :-
    length(Blocks, N), zeros(N, Flags),
    ( member(pack(Is,_), Packs), member(I, Is), nb_setarg(I, Flags, 1), fail ; true ).

%% ------------------------------------------------------------------ %%
%%  Totals and what a solution really costs                            %%
%% ------------------------------------------------------------------ %%

%! totals(+Blocks, +Solution, +NC, -Totals)
%  Units per class, spend per class, what waiting saves on it all, how many
%  entries are exceptions, and how many blocks have any.
totals(Blocks, Sol, NC, Tot) :-
    N is 2*NC + 1, N2 is N + 2, zeros(N2, Tot),
    add_totals(Blocks, Sol, NC, N, Tot).
add_totals([], [], _, _, _).
add_totals([block(_,_,_,_,Es,_,H)|Bs], [_-Xs|Ss], NC, N, Tot) :-
    M is N + 1, arg(M, Tot, Y0),
    add_block(Es, Xs, NC, H, N, Tot),
    ( arg(M, Tot, Y0) -> true ; M1 is M + 1, arg(M1, Tot, B0), B1 is B0 + 1, setarg(M1, Tot, B1) ),
    add_totals(Bs, Ss, NC, N, Tot).
add_block([], [], _, _, _, _).
add_block([E|Es], [X|Xs], NC, H, N, Tot) :-
    (   X =:= 0 -> true
    ;   arg(1, E, J), arg(J, Tot, V), V1 is V + X, setarg(J, Tot, V1),
        entry_cost(E, X, C),
        K is NC + J, arg(K, Tot, W), W1 is W + C, setarg(K, Tot, W1),
        ( H =:= 0 -> true ; arg(2, E, T), arg(N, Tot, Q), Q1 is Q + H*T*X, setarg(N, Tot, Q1) ),
        ( arg(2, E, Pd), exceptional(Pd, X) -> M is N + 1, arg(M, Tot, Y), Y1 is Y + 1, setarg(M, Tot, Y1) ; true )
    ),
    add_block(Es, Xs, NC, H, N, Tot).

%  Cost of the totals at given factors, one per class.
factored_cost(Tot, Factors, NC, Unit, Cost) :-
    N is 2*NC + 1, arg(N, Tot, Q), C0 is -Q*Unit,
    factored_cost(1, NC, Tot, Factors, C0, Cost).
factored_cost(J, NC, _, _, C, C) :- J > NC, !.
factored_cost(J, NC, Tot, Fs, C0, C) :-
    K is NC + J, arg(K, Tot, S), arg(J, Fs, F), C1 is C0 + S*F, J1 is J + 1,
    factored_cost(J1, NC, Tot, Fs, C1, C).

%! factors(+Switches, +NC, +Unit, -Factors): the best terms still open.
factors(Sws, NC, Unit, Fs) :-
    length(L, NC), maplist(=(Unit), L), Fs =.. [f|L],
    set_factors(Sws, Fs).
set_factors([], _).
set_factors([sw(Js,_,Hi,Lv)|Ss], Fs) :-
    nth0(Hi, Lv, lv(_,_,_,F)), put_all(Js, F, Fs), set_factors(Ss, Fs).
put_all([], _, _).
put_all([J|Js], F, Fs) :- setarg(J, Fs, F), put_all(Js, F, Fs).

won(Js, Tot, NC, U, S) :- won(Js, Tot, NC, 0, U, 0, S).
won([], _, _, U, U, S, S).
won([J|Js], Tot, NC, U0, U, S0, S) :-
    arg(J, Tot, A), K is NC + J, arg(K, Tot, B),
    U1 is U0 + A, S1 is S0 + B, won(Js, Tot, NC, U1, U, S1, S).

%  The best level a supplier's total reaches; `none` if it reaches none.
reached(Lv, U, S, Level) :- reached(Lv, 0, U, S, none, Level).
reached([], _, _, _, L, L).
reached([lv(Kind,Um,Sm,_)|Lv], I, U, S, L0, L) :-
    (   ( Kind == off -> U =:= 0 ; U >= Um, S >= Sm ) -> L1 = I ; L1 = L0 ),
    I1 is I + 1, reached(Lv, I1, U, S, L1, L).

%  Take note of an award if it is legal by the event's own rules, at the
%  terms it really earns, whatever this node assumed about it.
offer(Blocks, Sol, Tot, G, S) :-
    g_rows(G, GRows), g_sws(G, GSws), g_nc(G, GNc), g_max_on(G, GMaxOn), g_packs(G, GPacks), g_unit(G, GUnit),
    (   rows_hold(GRows, Tot),
        earned(GSws, Tot, GNc, 0, On, Settled),
        ( GMaxOn == inf -> true ; On =< GMaxOn ),
        packs_hold(GPacks, Blocks, Sol)
    ->  factors(Settled, GNc, GUnit, Fs),
        factored_cost(Tot, Fs, GNc, GUnit, Cost),
        upper(S, U),
        (   geq(Cost, U) -> true
        ;   nb_setarg(1, S, Cost), nb_setarg(2, S, Sol)
        )
    ;   true
    ).

earned([], _, _, N, N, []).
earned([sw(Js,_,_,Lv)|Ss], Tot, NC, N0, N, [sw(Js,L,L,Lv)|Out]) :-
    won(Js, Tot, NC, U, Sp),
    reached(Lv, U, Sp, L), L \== none,
    ( U > 0 -> N1 is N0 + 1 ; N1 = N0 ),
    earned(Ss, Tot, NC, N1, N, Out).

rows_hold([], _).
rows_hold([row(_,S,B,Ws,_)|Rs], Tot) :-
    weigh(Ws, Tot, 0, V), ( S == le -> V =< B ; V >= B ), rows_hold(Rs, Tot).
weigh([], _, V, V).
weigh([I-W|Ws], Tot, V0, V) :- arg(I, Tot, X), V1 is V0 + W*X, weigh(Ws, Tot, V1, V).

packs_hold([], _, _) :- !.
packs_hold(Packs, _, Sol) :-
    SA =.. [s|Sol],
    \+ ( member(pack(_,Bns), Packs), member(bundle(Ats), Bns), \+ bundle_holds(Ats, SA) ).
bundle_holds(Ats, SA) :-
    (   \+ ( member(at(B,E,_), Ats), at_entry(SA, B, E, X), X > 0 ) -> true
    ;   \+ ( member(at(B,E,Rv), Ats),
             ( at_entry(SA, B, E, 0) ; member(R, Rv), at_entry(SA, B, R, Y), Y > 0 ) )
    ).
at_entry(SA, B, E, X) :- arg(B, SA, _-Xs), nth1(E, Xs, X).

upper(S, U) :-
    arg(1, S, U0), arg(3, S, Cut),
    ( U0 == none -> U = Cut ; Cut == inf -> U = U0 ; U is min(U0, Cut) ).

%% ------------------------------------------------------------------ %%
%%  The search                                                         %%
%% ------------------------------------------------------------------ %%

%! branch(+Queue, +Ctx, +State, -LB)
%  Best-bound search with plunges. Queue is ordered by lower bound; the
%  best node is expanded, and every few nodes the search follows one line of
%  children to the bottom, which is where good awards turn up early. LB is
%  `done` when the tree is exhausted, else the bound proven at the stop.
branch(Queue, G, S, End) :- branch(Queue, none, 0, G, S, End).

branch([], none, _, _, _, done) :- !.
branch(Queue, Dive, Depth, G, S, End) :-
    g_deadline(G, GDeadline), g_gap(G, GGap), g_start(G, GStart),
    (   Dive == none -> Queue = [Node|Rest] ; Node = Dive, Rest = Queue ),
    Node = bb(LB, _, _, _, _),
    upper(S, U), arg(4, S, N0),
    (   geq(LB, U)
    ->  ( Dive == none -> End = done ; branch(Rest, none, 0, G, S, End) )
    ;   least_bound(Rest, LB, Least),
        ( N0 > 0, late(GDeadline) ; close_enough(GGap, GStart, S, Least) )
    ->  End = Least
    ;   N1 is N0 + 1, nb_setarg(4, S, N1),
        ( Dive == none -> polish(G, S) ; true ),
        (   bound(Node, G, S, Open, Mix, Timed)
        ->  Open = bb(LB1, _, _, _, _),
            upper(S, U1),
            (   geq(LB1, U1)
            ->  branch(Rest, none, 0, G, S, End)
            ;   Timed == true
            ->  End0 is max(LB, LB1),
                least_bound(Rest, End0, End)
            ;   children(Open, Mix, G, S, Kids)
            ->  (   Depth < 60,
                    ( Depth > 0 ; arg(1, S, none) ; N1 mod 10 =:= 0 ),
                    Kids = [Kid|Others]
                ->  enqueue(Others, Rest, Queue1),
                    Depth1 is Depth + 1,
                    branch(Queue1, Kid, Depth1, G, S, End)
                ;   enqueue(Kids, Rest, Queue1),
                    branch(Queue1, none, 0, G, S, End)
                )
            ;   % Nothing left to settle yet no award at the bound: keep the
                % honest bound rather than claim a proof.
                branch(Rest, none, 0, G, S, End0),
                ( End0 == done -> End = LB1 ; End is min(End0, LB1) )
            )
        ;   branch(Rest, none, 0, G, S, End)
        )
    ).

least_bound([bb(Q,_,_,_,_)|_], LB, Least) :- !, Least is min(Q, LB).
least_bound([], LB, LB).

%  Proving the last few millionths can take longer than everything before
%  it. After a fair try, stop at a gap nobody would act on, and say so.
close_enough(inf, _, st(U, _, _, _, _), _) :- !, U \== none.
close_enough(near(A), _, st(U, _, _, N, _), LB) :- !,
    U \== none, ( N > 8 ; 8*(U - LB) =< abs(A - U) ), !.
close_enough(Gap, T0, st(U, _, _, _, _), LB) :-
    Gap > 0, U \== none, U - LB =< Gap*U,
    get_time(T), T - T0 > 2.

late(inf) :- !, fail.
late(DL) :- get_time(T), T >= DL.

enqueue([], Q, Q).
enqueue([K|Ks], Q0, Q) :- insert_bb(Q0, K, Q1), enqueue(Ks, Q1, Q).
insert_bb([], K, [K]).
insert_bb([H|T], K, Out) :-
    arg(1, H, A), arg(1, K, B),
    ( B =< A -> Out = [K,H|T] ; Out = [H|T1], insert_bb(T, K, T1) ).

%% ------------------------------------------------------------------ %%
%%  What follows from what is settled                                  %%
%% ------------------------------------------------------------------ %%

%! settle(+Blocks, +Switches, +Ctx, -Blocks1, -Switches1) is semidet.
%  A supplier who is off has no entries; one with an entry that must be used
%  is on; when as many are on as may be, the rest are off. A bundle with one
%  entry out is out, and one with an entry in is in. Fails on a conflict.
settle(Bs0, Sw0, G, Bs, Sw) :-
    g_packs(G, GPacks), g_nc(G, GNc), g_max_on(G, GMaxOn),
    bundles_agree(GPacks, Bs0, Bs1),
    (   Sw0 == [] -> Bs = Bs1, Sw = []
    ;   must_use(Bs1, GNc, Must, May),
        maplist(switch_seen(Must, May), Sw0, Sw1),
        limit_on(GMaxOn, Sw1, Sw2),
        GNc = NC,
        off_classes(Sw2, NC, Off),
        ( close_off(Bs1, Off, May) -> close_blocks(Bs1, Off, Bs2) ; Bs2 = Bs1 ),
        ( Bs2 == Bs1, Sw2 == Sw0 -> Bs = Bs2, Sw = Sw2 ; settle(Bs2, Sw2, G, Bs, Sw) )
    ).

must_use(Bs, NC, Must, May) :-
    zeros(NC, Must), zeros(NC, May),
    ( member(block(_,_,_,_,Es,_,_), Bs), member(e(J,_,Z,Ms,_,_,_,_), Es), Ms \== [],
      nb_setarg(J, May, 1), Z == nz, nb_setarg(J, Must, 1), fail ; true ).

switch_seen(Must, May, sw(Js,Lo0,Hi0,Lv), sw(Js,Lo,Hi,Lv)) :-
    Lv = [lv(K,_,_,_)|_],
    (   K == off, Lo0 =:= 0, member(J, Js), arg(J, Must, 1) -> Lo = 1 ; Lo = Lo0 ),
    (   K == off, \+ ( member(J, Js), arg(J, May, 1) ) -> Hi = 0 ; Hi = Hi0 ),
    Lo =< Hi.

limit_on(inf, Sw, Sw) :- !.
limit_on(Max, Sw0, Sw) :-
    include(is_on, Sw0, On), length(On, N),
    N =< Max,
    ( N =:= Max -> maplist(others_off, Sw0, Sw) ; Sw = Sw0 ).
is_on(sw(_,Lo,_,[lv(K,_,_,_)|_])) :- ( K == off -> Lo > 0 ; true ).
others_off(W, W1) :- ( is_on(W) -> W1 = W ; W = sw(Js,_,_,Lv), W1 = sw(Js,0,0,Lv) ).

off_classes(Sws, NC, Off) :-
    zeros(NC, Off),
    ( member(sw(Js,_,0,[lv(off,_,_,_)|_]), Sws), member(J, Js), nb_setarg(J, Off, 1), fail ; true ).
close_off(_, Off, May) :- arg(J, Off, 1), arg(J, May, 1), !.

close_blocks([], _, []).
close_blocks([block(I,D,A,Z,Es0,Ne,H)|Bs], Off, [block(I,D,A,Z,Es,Ne,H)|Out]) :-
    close_classes(Es0, Off, Es), close_blocks(Bs, Off, Out).
close_classes([], _, []).
close_classes([E|Es], Off, [E1|Out]) :-
    arg(1, E, J),
    ( arg(J, Off, 1) -> shut(E, E1) ; E1 = E ), close_classes(Es, Off, Out).
shut(E, E1) :- arg(3, E, z), close_entry(E, E1).

bundles_agree([], Bs, Bs) :- !.
bundles_agree(Packs, Bs0, Bs) :-
    A0 =.. [bs|Bs0],
    findall(Bn, ( member(pack(_,Bns), Packs), member(Bn, Bns) ), All),
    agree_rounds(All, A0, A), A =.. [_|Bs].
agree_rounds(All, A0, A) :-
    foldl(agree, All, A0, A1),
    ( A1 == A0 -> A = A1 ; agree_rounds(All, A1, A) ).

%  Works on any compound of blocks indexed by the numbers in at/3.
agree(bundle(Ats), A0, A) :-
    (   member(at(B,I,_), Ats), entry_at(A0, B, I, E), arg(4, E, [])
    ->  set_bundle(out, Ats, A0, A)
    ;   member(at(B,I,_), Ats), entry_at(A0, B, I, E), arg(3, E, nz)
    ->  set_bundle(in, Ats, A0, A)
    ;   A = A0
    ).
entry_at(A, B, I, E) :- arg(B, A, Bl), arg(5, Bl, Es), nth1(I, Es, E).

set_bundle(_, [], A, A).
set_bundle(How, [at(B,I,Rv)|Ats], A0, A) :-
    arg(B, A0, Bl0),
    Bl0 = block(Id,D,Mn,Mx,Es0,Ne,H),
    put_entries(Es0, 1, How, I, Rv, Es),
    (   Es == Es0 -> A1 = A0
    ;   A0 =.. [Nm|L0], nth1(B, L0, _, Rest), nth1(B, L1, block(Id,D,Mn,Mx,Es,Ne,H), Rest), A1 =.. [Nm|L1]
    ),
    set_bundle(How, Ats, A1, A).
put_entries([], _, _, _, _, []).
put_entries([E|Es], K, How, I, Rv, [E1|Out]) :-
    (   K =:= I -> ( How == in -> arg(4, E, [_|_]), force_entry(E, E1) ; shut(E, E1) )
    ;   How == in, memberchk(K, Rv) -> shut(E, E1)
    ;   E1 = E
    ),
    K1 is K + 1, put_entries(Es, K1, How, I, Rv, Out).

%! propagate(+Rounds, +Blocks, +Rows, +NC, -Blocks1) is semidet.
%  Interval reasoning across the two families of constraints. A row leaves
%  an entry at most what the other entries' minimums do not already use; a
%  block needs from an entry at least what its best rivals cannot supply.
%  Only rows that count units take part. Fails when there is no solution.
propagate(0, Bs, _, _, Bs) :- !.
propagate(N, Bs0, Rows, NC, Bs) :-
    zeros(NC, Los),
    ( member(block(_,_,_,_,Es,_,_), Bs0), member(e(J,_,_,_,Lo,_,_,_), Es), Lo > 0,
      arg(J, Los, V), V1 is V + Lo, nb_setarg(J, Los, V1), fail ; true ),
    length(Rm, NC), maplist(=(inf), Rm), Room =.. [room|Rm],
    row_rooms(Rows, Los, Room),
    narrow_blocks(Bs0, Room, Bs1, same, Changed),
    (   Changed == same -> Bs = Bs1
    ;   N1 is N - 1, propagate(N1, Bs1, Rows, NC, Bs)
    ).

row_rooms([], _, _).
row_rooms([row(_,le,B,_,Cs)|Rs], Los, Room) :- Cs \== none, !,
    sum_args(Cs, Los, 0, Used),
    Left is B - Used,
    Left >= 0,
    ( member(C, Cs), arg(C, Room, R0), ( R0 == inf -> true ; Left < R0 ),
      nb_setarg(C, Room, Left), fail ; true ),
    row_rooms(Rs, Los, Room).
row_rooms([_|Rs], Los, Room) :- row_rooms(Rs, Los, Room).

sum_args([], _, S, S).
sum_args([C|Cs], T, S0, S) :- arg(C, T, V), S1 is S0 + V, sum_args(Cs, T, S1, S).

narrow_blocks([], _, [], C, C).
narrow_blocks([B0|Bs0], Room, [B|Bs], C0, C) :-
    B0 = block(I,D,A,Z,Es0,Ne,H),
    roof(Es0, Room, D, Z, Need),
    narrow_entries(Es0, Room, Need, Es, same, C1),
    (   C1 == same -> B = B0, C2 = C0
    ;   B = block(I,D,A,Z,Es,Ne,H), C2 = changed ),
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

%% ------------------------------------------------------------------ %%
%%  Charges on rows                                                    %%
%% ------------------------------------------------------------------ %%

%! charged(+Rows, +Lam, +Factors, +Ctx, -Charge)
%  Charge = ch(Alpha, Pi, Wait, Each, Once): what a coin of spend and a unit of each
%  class cost once every row charges Lam, what waiting a period is worth, and
%  what an exception costs: each one, and once for a block with any.
charged(Rows, Lam, Fs, G, ch(Al, Pi, Wait, Each, Once)) :-
    g_nc(G, GNc), g_grain(G, GGrain), g_unit(G, GUnit),
    NC = GNc, Gr = GGrain,
    Fs =.. [_|F0], maplist(times(Gr), F0, F1), Al =.. [al|F1],
    zeros(NC, Pi),
    Ex = ex(0, 0),
    add_charges(Rows, Lam, NC, Al, Pi, Ex),
    Ex = ex(Each, Once),
    Wait is Gr * GUnit.
times(G, F, V) :- V is F*G.

add_charges([], [], _, _, _, _).
add_charges([row(_,S,_,Ws,_)|Rs], [L|Ls], NC, Al, Pi, Ex) :-
    ( S == le -> D = L ; D is -L ),
    ( D =:= 0 -> true ; add_charge(Ws, D, NC, Al, Pi, Ex) ),
    add_charges(Rs, Ls, NC, Al, Pi, Ex).
add_charge([], _, _, _, _, _).
add_charge([I-W|Ws], D, NC, Al, Pi, Ex) :-
    (   I =< NC
    ->  arg(I, Pi, V), V1 is V + D*W, setarg(I, Pi, V1)
    ;   I =< 2*NC
    ->  J is I - NC, arg(J, Al, V), V1 is V + D*W, setarg(J, Al, V1)
    ;   K is I - 2*NC - 1, arg(K, Ex, V), V1 is V + D*W, setarg(K, Ex, V1)
    ),
    add_charge(Ws, D, NC, Al, Pi, Ex).

charge_block(Ch, block(I,D,A,Z,Es0,Ne,H), block(I,D,A,Z,Es,Ne,Once)) :-
    arg(5, Ch, Once),
    charge_entries(Es0, Ch, H, Es).
charge_entries([], _, _, []).
charge_entries([E0|Es0], Ch, H, [E|Es]) :-
    charge_entry(Ch, H, E0, E), charge_entries(Es0, Ch, H, Es).
charge_entry(ch(Al,Pi,Wait,Each,_), H, e(J,T,Z,Ms,Lo,Hi,_,_), E) :-
    arg(J, Al, A), arg(J, Pi, P0),
    ( H =:= 0 -> P1 = P0 ; P1 is P0 - Wait*H*T ),
    (   Each =\= 0, compound(T)
    ->  charge_each(Ms, T, A, P1, Each, Ms1),
        entry(J, T, Z, Ms1, E, _)
    ;   Ms = [m(L,H1,P,0)]
    ->  Q is A*P + P1, E = e(J,T,Z,[m(L,H1,Q,0)],Lo,Hi,Q,0)
    ;   charge_modes(Ms, A, P1, Ms1),
        entry(J, T, Z, Ms1, E, _)
    ).
charge_each([], _, _, _, _, []).
charge_each([m(L,H,P,F)|Ms], T, A, P1, Each, [m(L,H,Q,G)|Out]) :-
    Q is A*P + P1,
    ( exceptional(T, L) -> G is A*F + Each ; G is A*F ),
    charge_each(Ms, T, A, P1, Each, Out).
charge_modes([], _, _, []).
charge_modes([m(L,H,P,F)|Ms], A, P1, [m(L,H,Q,G)|Out]) :-
    Q is A*P + P1, G is A*F, charge_modes(Ms, A, P1, Out).

%! evaluate(+ChargedBlocks, +Ctx, -LB, -Sol) is semidet.
%  Every block at its cheapest, packs together. LB is proven; Sol attains it
%  unless a pack was too hard to finish.
evaluate(CBs, G, LB, Sol) :-
    g_in_pack(G, GInPack), g_packs(G, GPacks),
    F = GInPack,
    (   F == none
    ->  free_blocks(CBs, 0, LB, Sol)
    ;   free_blocks(CBs, 1, F, 0, LB0, Sol, Vars),
        CA =.. [bs|CBs], VA =.. [v|Vars],
        solve_packs(GPacks, CA, VA, LB0, LB)
    ).
free_blocks([], C, C, []).
free_blocks([B|Bs], C0, C, [Id-Xs|Sol]) :-
    arg(1, B, Id),
    block_min(B, CB, Xs), !,
    C1 is C0 + CB,
    free_blocks(Bs, C1, C, Sol).
free_blocks([], _, _, C, C, [], []).
free_blocks([B|Bs], I, F, C0, C, [Id-Xs|Sol], [Xs|Vs]) :-
    arg(1, B, Id),
    ( arg(I, F, 1) -> C1 = C0 ; block_min(B, CB, Xs), !, C1 is C0 + CB ),
    I1 is I + 1,
    free_blocks(Bs, I1, F, C1, C, Sol, Vs).

%% ------------------------------------------------------------------ %%
%%  Packs                                                              %%
%% ------------------------------------------------------------------ %%

solve_packs([], _, _, C, C).
solve_packs([pack(Is,Bns)|Ps], CA, VA, C0, C) :-
    pack_min(Is, Bns, CA, LB, Xss), !,
    maplist(give(VA), Is, Xss),
    C1 is C0 + LB,
    solve_packs(Ps, CA, VA, C1, C).
give(VA, I, Xs) :- arg(I, VA, Xs).

%! pack_min(+Indexes, +Bundles, +Blocks, -LB, -Xss) is semidet.
%  Depth-first over which bundles to take. The relaxed answer lets every
%  bundle price stand alone. After a set number of nodes the rest of the tree
%  counts at its bound, so a hard pack gives a weaker bound, never a wrong one.
pack_min(Is, Bns, CA, LB, Xss) :-
    findall(I-B, ( member(I, Is), arg(I, CA, B) ), IB),
    list_to_assoc([], E0),
    foldl(solve_member, IB, 0-E0, LB0-St0),
    B = best(inf, none, inf, 0),                 % cost, state, open bound, nodes
    pack_search(Bns, St0, LB0, B),
    B = best(U, St1, Left, _),
    (   U == inf
    ->  Left \== inf, LB = Left, St = St0        % none finished: only a bound
    ;   St = St1, LB is min(U, Left) ),
    maplist(member_xs(St), Is, Xss).
solve_member(I-B, C0-A0, C-A) :-
    block_min(B, CB, Xs), !, C is C0 + CB, put_assoc(I, A0, m(B,CB,Xs), A).
member_xs(St, I, Xs) :- get_assoc(I, St, m(_,_,Xs)).

pack_budget(300).

pack_search(Bns, St, LB, Best) :-
    Best = best(U, _, Left, N),
    (   geq(LB, U) -> true
    ;   conflict(Bns, St, 0, none, Pick), Pick \== none
    ->  (   pack_budget(Max), N >= Max
        ->  ( Left == inf -> nb_setarg(3, Best, LB) ; L1 is min(Left, LB), nb_setarg(3, Best, L1) )
        ;   N1 is N + 1, nb_setarg(4, Best, N1),
            findall(L-S, ( member(How, [in,out]), pack_step(How, Pick, Bns, St, LB, L, S) ), Kids0),
            keysort(Kids0, Kids),
            forall(member(L-S, Kids), pack_search(Bns, S, L, Best))
        )
    ;   nb_setarg(1, Best, LB), nb_setarg(2, Best, St)
    ).

%  The bundle that breaks its terms with the most at stake.
conflict([], _, _, P, P).
conflict([Bn|Bns], St, W0, P0, P) :-
    Bn = bundle(Ats),
    bundle_use(Ats, St, 0, Used, 0, Idle, 0, Clash, 0, W),
    (   Used > 0, ( Idle > 0 ; Clash > 0 ), W >= W0
    ->  conflict(Bns, St, W, Bn, P)
    ;   conflict(Bns, St, W0, P0, P)
    ).
bundle_use([], _, U, U, I, I, C, C, W, W).
bundle_use([at(B,E,Rv)|Ats], St, U0, U, I0, I, C0, C, W0, W) :-
    get_assoc(B, St, m(_,Cost,Xs)),
    nth1(E, Xs, X),
    (   X > 0
    ->  U1 is U0 + 1, I1 = I0, W1 is W0 + abs(Cost),
        ( member(R, Rv), nth1(R, Xs, Y), Y > 0 -> C1 is C0 + 1 ; C1 = C0 )
    ;   I1 is I0 + 1, U1 = U0, C1 = C0, W1 = W0
    ),
    bundle_use(Ats, St, U1, U, I1, I, C1, C, W1, W).

pack_step(How, bundle(Ats), Bns, St0, LB0, LB, St) :-
    in_out(How, Ats, St0, St1, [], Ch1),
    spread_out(Bns, St1, St2, Ch1, Ch2),
    sort(Ch2, Ch),
    resolve(Ch, St2, LB0, LB, St).

%  Change the entries, note which blocks changed, and let every bundle that
%  lost an entry go too.
in_out(_, [], St, St, Ch, Ch).
in_out(How, [at(B,I,Rv)|Ats], St0, St, Ch0, Ch) :-
    get_assoc(B, St0, m(Bl,C,Xs)),
    Bl = block(Id,D,Mn,Mx,Es0,Ne,H),
    put_entries(Es0, 1, How, I, Rv, Es),
    (   Es == Es0 -> St1 = St0, Ch1 = Ch0
    ;   put_assoc(B, St0, m(block(Id,D,Mn,Mx,Es,Ne,H),C,Xs), St1), Ch1 = [B|Ch0] ),
    in_out(How, Ats, St1, St, Ch1, Ch).
spread_out(Bns, St0, St, Ch0, Ch) :-
    (   member(bundle(Ats), Bns), member(at(B,I,_), Ats), state_entry(St0, B, I, E), arg(4, E, []),
        member(at(B2,I2,_), Ats), state_entry(St0, B2, I2, E2), \+ arg(4, E2, [])
    ->  in_out(out, Ats, St0, St1, Ch0, Ch1),
        spread_out(Bns, St1, St, Ch1, Ch)
    ;   St = St0, Ch = Ch0
    ).
state_entry(St, B, I, E) :- get_assoc(B, St, m(block(_,_,_,_,Es,_,_),_,_)), nth1(I, Es, E).

resolve([], St, LB, LB, St).
resolve([B|Bs], St0, LB0, LB, St) :-
    get_assoc(B, St0, m(Bl,C0,_)),
    block_min(Bl, C, Xs), !,
    LB1 is LB0 - C0 + C,
    put_assoc(B, St0, m(Bl,C,Xs), St1),
    resolve(Bs, St1, LB1, LB, St).

%% ------------------------------------------------------------------ %%
%%  The bound of one node                                              %%
%% ------------------------------------------------------------------ %%

%! bound(+Node, +Ctx, +State, -Node1, -Mix, -TimedOut) is semidet.
%  Column generation. Node1 is the node with its bound raised and its options
%  narrowed; Mix = [W-award(Totals,Sol), ...] the convex combination that
%  attains the bound. Fails when the node holds nothing better than the best
%  award so far.
bound(bb(LB0, Blocks0, Sws0, Warm, Mu), G, S, bb(LB, Blocks1, Sws, Lam1, Mu), Mix, Timed) :-
    g_nc(G, GNc), g_unit(G, GUnit), g_level(G, GLevel),
    narrow(Blocks0, Sws0, G, Blocks, Sws, Rows),
    factors(Sws, GNc, GUnit, Fs),
    maplist(row_bound, Rows, Bs),
    g_size(G, GSize),
    maplist(row_scale(GNc, GLevel, GSize), Rows, Scales),
    maplist(warm_charge(Warm), Rows, Start),
    N = n(Blocks, Rows, Bs, Scales, Fs),
    price_step(Start, N, G, S, LBs, Col),
    Col = col(Cost, Act, Award),
    (   within_bounds(Act, Bs), Cost =< LBs                % legal here, at the bound
    ->  LP = none, LBn = LBs, Mix = [1.0-Award], Lam = Start, Timed = false
    ;   unit_scale(Blocks, GUnit, Big),
        maplist(shrink, Bs, Scales, BsF),
        scaled_col(Col, Scales, Col1),
        lp_start(Col1, BsF, Big, LP0), lp_solve(LP0, LP1),
        cg(200, N, G, S, LP1, LBs, [Start], LP, LBn, Lam, Timed),
        lp_mix(LP, Mix)
    ),
    LB is max(LB0, LBn),
    upper(S, U0), \+ geq(LB, U0),
    price_of(N, Lam, G, Ch),
    ( LP == none -> true ; make_awards(N, Mix, Ch, G, S) ),
    upper(S, U), \+ geq(LB, U),
    ( U == inf -> Blocks1 = Blocks ; tighten(N, Lam, Ch, U, G, Blocks1) ),
    maplist(keep_charge, Rows, Lam, Lam1).

%  Everything that follows, until a round settles no further switch: each one
%  settled can owe a row of its own.
narrow(Blocks0, Sws0, G, Blocks, Sws, Rows) :-
    g_nc(G, NC), g_rows(G, Rows0),
    settle(Blocks0, Sws0, G, Blocks1, Sws1),
    findall(R, switch_row(Sws1, NC, R), Extra),
    append(Rows0, Extra, Rows1),
    propagate(4, Blocks1, Rows1, NC, Blocks2),
    (   Blocks2 == Blocks1
    ->  Blocks = Blocks1, Sws = Sws1, Rows = Rows1
    ;   settle(Blocks2, Sws1, G, Blocks3, Sws3),
        ( Sws3 == Sws1 -> Blocks = Blocks3, Sws = Sws3, Rows = Rows1 ; narrow(Blocks3, Sws3, G, Blocks, Sws, Rows) )
    ).

%  A switch known to be at a level owes what that level asks for.
switch_row(Sws, NC, row(Id, ge, B, Ws, Plain)) :-
    member(sw(Js,Lo,_,Lv), Sws), nth0(Lo, Lv, lv(on,U,Sp,_)), Js = [J|_],
    (   U > 0, Id = units(J), B = U, Plain = Js, findall(I-1, member(I, Js), Ws)
    ;   Sp > 0, Id = spend(J), B = Sp, Plain = none, findall(I-1, ( member(I0, Js), I is NC + I0 ), Ws)
    ).

row_bound(row(_,S,B,_,_), V) :- ( S == le -> V = B ; V is -B ).
row_activity(Tot, row(_,S,_,Ws,_), A) :- weigh(Ws, Tot, 0, V), ( S == le -> A = V ; A is -V ).
row_scale(_, _, _, row(_,_,_,_,P), 1.0) :- P \== none, !.
row_scale(NC, _, Size, row(_,_,_,[I-_],_), Sc) :- I > 2*NC, !, Sc is 1/Size.
row_scale(NC, Level, _, row(_,_,_,Ws,_), Sc) :-
    findall(V, ( member(I-W, Ws), ( I > NC -> V is abs(W)*Level ; V is float(abs(W)) ) ), Vs),
    max_list([1.0|Vs], Sc).
warm_charge(Warm, row(Id,_,_,_,_), L) :- ( memberchk(Id-L0, Warm) -> L = L0 ; L = 0 ).
keep_charge(row(Id,_,_,_,_), L, Id-L).
shrink(B, Sc, V) :- V is B / Sc.
scaled_col(col(C,A,W), Scales, col(C,A1,W)) :- maplist(shrink, A, Scales, A1).
within_bounds([], []).
within_bounds([A|As], [B|Bs]) :- A =< B, within_bounds(As, Bs).

unit_scale(Blocks, Unit, Big) :-
    findall(V, ( member(block(_,D,_,_,Es,_,H), Blocks),
                 member(e(_,T,_,Ms,_,_,_,_), Es),
                 member(m(_,_,P,F), Ms), ( H =:= 0 -> W = 0 ; W is abs(H*T) ), V is abs(P) + W + abs(F) / max(1, D) ), Vs),
    ( Vs == [] -> Big = 1.0 ; max_list(Vs, M), Big is (4.0 * M + 1.0) * Unit ).

price_of(N, ILam, G, Ch) :-
    n_rows(N, NRows), n_factors(N, NFactors),
    charged(NRows, ILam, NFactors, G, Ch).

%! price_step(+ILam, +N, +Ctx, +State, -LB, -Col) is semidet.
%  One round at whole charges ILam: solve every block, prove a bound, and
%  keep the answer as a column. Its cost is at this node's factors.
price_step(ILam, N, G, S, LB, col(C, Act, award(Tot, Sol))) :-
    n_blocks(N, NBlocks), n_bounds(N, NBounds), g_grain(G, GGrain), g_nc(G, GNc), n_rows(N, NRows), n_factors(N, NFactors), g_unit(G, GUnit),
    price_of(N, ILam, G, Ch),
    maplist(charge_block(Ch), NBlocks, CBs),
    evaluate(CBs, G, Fine, Sol),
    dot(ILam, NBounds, 0, Off),
    LB is -((Off - Fine) div GGrain),                      % ceiling
    totals(NBlocks, Sol, GNc, Tot),
    maplist(row_activity(Tot), NRows, Act),
    factored_cost(Tot, NFactors, GNc, GUnit, C),
    offer(NBlocks, Sol, Tot, G, S).

cg(K, N, G, S, LP0, LB0, Seen, LP, LB, Lam, Timed) :-
    g_ceil(G, GCeil), g_grain(G, GGrain), n_scales(N, NScales), g_deadline(G, GDeadline),
    upper(S, U),
    \+ geq(LB0, U),
    LB0 =< GCeil,                                          % else proven infeasible
    lp_prices(LP0, Lam0),
    maplist(whole_charge(GGrain), Lam0, NScales, ILam),
    (   ( late(GDeadline) ; K =:= 0 )
    ->  LP = LP0, LB = LB0, Lam = ILam, Timed = true
    ;   memberchk(ILam, Seen)
    ->  (   lp_short(LP0), lp_dearer(LP0, LP1)
        ->  cg(K, N, G, S, LP1, LB0, [], LP, LB, Lam, Timed)
        ;   LP = LP0, LB = LB0, Lam = ILam, Timed = false
        )
    ;   price_step(ILam, N, G, S, LB1, Col),
        scaled_col(Col, NScales, Col1),
        lp_add(Col1, LP0, LPa), lp_solve(LPa, LP1),
        LB2 is max(LB0, LB1),
        lp_value(LP1, V),
        (   LB2 >= V - 0.5e-9*abs(V) - 0.999, \+ lp_short(LP1)
        ->  \+ geq(LB2, U),
            LP = LP1, LB = LB2, Timed = false,
            lp_prices(LP1, Lam1), maplist(whole_charge(GGrain), Lam1, NScales, Lam)
        ;   K1 is K - 1,
            cg(K1, N, G, S, LP1, LB2, [ILam|Seen], LP, LB, Lam, Timed)
        )
    ).
whole_charge(Grain, L, Sc, I) :- I is max(0, round(L/Sc*Grain)).

%  Build awards from the mix.
make_awards(N, Mix, Ch, G, S) :-
    n_blocks(N, NBlocks), n_rows(N, NRows0), n_scales(N, NScales0), n_factors(N, NFactors), g_nc(G, GNc), g_unit(G, GUnit), g_in_pack(G, GInPack), g_deadline(G, GDeadline),
    movable(NRows0, NScales0, GNc, NRows, NScales),
    P = p(NBlocks, NRows, NScales, NFactors, Ch, GNc, GUnit, GInPack, GDeadline),
    forall(candidate(P, Mix, Sol),
           ( totals(NBlocks, Sol, GNc, Tot), offer(NBlocks, Sol, Tot, G, S) )).

%  Moving units inside modes never changes how many exceptions there are.
movable([], [], _, [], []).
movable([R|Rs], [S|Ss], NC, Rs1, Ss1) :-
    (   R = row(_,_,_,[I-_],_), I > 2*NC -> Rs1 = Rs2, Ss1 = Ss2
    ;   Rs1 = [R|Rs2], Ss1 = [S|Ss2] ),
    movable(Rs, Ss, NC, Rs2, Ss2).

%! tighten(+N, +Lam, +Charge, +U, +Ctx, -Blocks) is semidet.
%  Drop every option that, at these charges, would already cost more than
%  the best award found. Most blocks collapse to a single choice.
tighten(N, Lam, Ch, U, G, Blocks) :-
    n_blocks(N, NBlocks), n_bounds(N, NBounds), g_grain(G, GGrain),
    maplist(charge_block(Ch), NBlocks, CBs),
    dot(Lam, NBounds, 0, Off),
    maplist(block_cost, CBs, Costs),
    sum_list(Costs, Tot),
    Slack is (U-1)*GGrain - (Tot - Off),
    Slack >= 0,
    maplist(tighten_block(Ch, Slack), NBlocks, CBs, Costs, Blocks).
block_cost(B, C) :- block_min(B, C, _), !.

tighten_block(Ch, Slack, B0, CB, C, B) :-
    B0 = block(I,D,A,Z,Es0,Ne,H), CB = block(_,_,_,_,CEs,_,_),
    Max is C + Slack,
    tighten_entries(Es0, CEs, [], w(D,A,Z,Ne,H,Ch,Max), Es, Changed),
    ( Changed == true -> B = block(I,D,A,Z,Es,Ne,H) ; B = B0 ).

%  Done holds the charged entries already passed, in reverse.
tighten_entries([], [], _, _, [], _).
tighten_entries([E|Es], [CE|CEs], Done, W, [E1|Out], Changed) :-
    E = e(J,T,Zf,Ms,_,_,_,_),
    (   ( Ms == [] ; Zf == nz, Ms = [_] )
    ->  E1 = E, CE1 = CE
    ;   findall(M, ( member(M, Ms), within(J, T, nz, [M], Done, CEs, W) ), Ms1),
        ( Zf == z, within(J, T, z, [], Done, CEs, W) -> Zf1 = z ; Zf1 = nz ),
        (   Ms1 == Ms, Zf1 == Zf -> E1 = E, CE1 = CE
        ;   entry(J, T, Zf1, Ms1, E1, true), Changed = true,
            W = w(_,_,_,_,H,Ch,_), charge_entry(Ch, H, E1, CE1) )
    ),
    tighten_entries(Es, CEs, [CE1|Done], W, Out, Changed).

within(J, T, Zf, Ms, Done, Later, w(D,A,Z,Ne,H,Ch,Max)) :-
    entry(J, T, Zf, Ms, E, true),
    charge_entry(Ch, H, E, CE),
    reverse(Done, [CE|Later], Es),
    arg(5, Ch, Once),
    relaxed_min(block(x,D,A,Z,Es,Ne,Once), LB), !,
    LB =< Max.
reverse([], L, L).
reverse([X|Xs], L0, L) :- reverse(Xs, [X|L0], L).

%% ------------------------------------------------------------------ %%
%%  Branching                                                          %%
%% ------------------------------------------------------------------ %%

%! children(+Node, +Mix, +Ctx, +State, -Kids) is semidet.
%  Settle a switch whose terms the mix does not earn; else split where the
%  awards in the mix disagree most about which mode an entry is in; else cut
%  a quantity; else settle a bundle. Fails when nothing is open.
children(Node, Mix, G, S, Kids) :-
    Node = bb(LB, Blocks, Sws, Lam, Mu),
    (   split_switch(Sws, Mix, G, SwA, SwB)
    ->  settle_terms(Node, Mix, G, S, SwA, SwB, Kids)
    ;   split_block(Blocks, Mix, G, BI, Sides)
    ->  nth1(BI, Blocks, block(Id,D,A,Z,_,Ne,H), Others),
        findall(bb(LB, Bs, Sws, Lam, Mu),
                ( member(E1, Sides), E1 \== none,
                  nth1(BI, Bs, block(Id,D,A,Z,E1,Ne,H), Others) ),
                Kids)
    ).

%! settle_terms(+Node, +Mix, +Ctx, +U, -Kids) is det.
%  Ask terms.pl for a bound that sees the terms. It also bounds every level
%  of every switch, which rules some out and shows which switch to split on:
%  the one where both sides cost the most. Kids is [] if nothing is left.
settle_terms(bb(LB0, Blocks, Sws0, Warm, Mu0), Mix, G, S, SwA0, SwB0, Kids) :-
    upper(S, U0),
    ( U0 == inf -> Aim is LB0 + abs(LB0) // 50 + 1 ; Aim = U0 ),
    g_nc(G, NC), g_unit(G, Unit), g_grain(G, Grain), g_max_on(G, MaxOn), g_deadline(G, DL), g_rows(G, Rows0),
    findall(R, switch_row(Sws0, NC, R), Extra), append(Rows0, Extra, Rows),
    factors(Sws0, NC, Unit, Fs),
    maplist(warm_charge(Warm), Rows, Lam),
    maplist(row_bound, Rows, Bounds),
    dot(Lam, Bounds, 0, Off),
    charged(Rows, Lam, Fs, G, Ch),
    maplist(charge_block(Ch), Blocks, CBs),
    Target is Aim*Grain + Off,
    ( Mu0 == none -> Rounds = 150 ; Rounds = 30 ),
    terms_bound(t(Blocks, CBs, Sws0, Fs, NC, Grain, MaxOn), Mu0, fill(G, S, Blocks), lim(Rounds, Target, DL), Mu, B),
    (   B == none
    ->  LB = LB0, Found = []
    ;   B = b(Fine, _, _), LB is max(LB0, -((Off - Fine) div Grain)),
        findall(I-(L-C), ( level_bound(B, I, L, C0), ( C0 == inf -> C = inf ; C is -((Off - C0) div Grain) ) ), Found),
        ( chosen_levels(B, Ls) -> guess(4, Ls, Blocks, Rows0, Warm, G, S) ; true )
    ),
    upper(S, U),
    (   geq(LB, U)
    ->  Kids = []
    ;   findall(I-(L-C), ( member(I-(L-C), Found), C \== inf, \+ geq(C, U) ), Open),
        length(Sws0, NS), numlist(1, NS, Is),
        maplist(open_levels(Found, Open), Is, Sws0, Sws)
    ->  mean_totals(Mix, Tot),
        findall(Score-k(I,A,LA,LC),
                ( nth1(I, Sws, sw(Js,Lo,Hi,Lv)), Lo < Hi,
                  split_level(sw(Js,Lo,Hi,Lv), Tot, G, A),
                  side(I, Lo, A, Open, U, LB, LA), A1 is A + 1, side(I, A1, Hi, Open, U, LB, LC),
                  score(LA, LC, LB, Score) ), Cands),
        (   Cands == []
        ->  ( Sws == Sws0
            ->  Kids = [bb(LB, Blocks, SwA0, Warm, Mu), bb(LB, Blocks, SwB0, Warm, Mu)]
            ;   Kids = [bb(LB, Blocks, Sws, Warm, Mu)] )
        ;   keysort(Cands, Up), last(Up, _-k(I,A,LA,LC)),
            nth1(I, Sws, sw(Js,Lo,Hi,Lv), Rest), A1 is A + 1,
            nth1(I, SwA, sw(Js,Lo,A,Lv), Rest), nth1(I, SwB, sw(Js,A1,Hi,Lv), Rest),
            K1 = bb(LA, Blocks, SwA, Warm, Mu), K2 = bb(LC, Blocks, SwB, Warm, Mu),
            ( ( LA == inf ; LC \== inf, LA > LC ) -> Kids = [K2,K1] ; Kids = [K1,K2] )
        )
    ;   Kids = []
    ).
score(A, B, LB, Score) :-
    (   A == inf -> ( B == inf -> Score = 1.0e300 ; Score is 1.0e200 + B - LB )
    ;   B == inf -> Score is 1.0e200 + A - LB
    ;   Score is float((min(A, B) - LB)*4 + max(A, B) - LB) ).

%  Every answer on the way may be a good award in its own right.
fill(G, S, Blocks, Bs, Fine-Sol) :-
    evaluate(Bs, G, Fine, Sol),
    g_nc(G, NC), totals(Blocks, Sol, NC, Tot), offer(Blocks, Sol, Tot, G, S).

%! guess(+Rounds, +Levels, +Blocks, +Rows, +Warm, +Ctx, +State) is det.
%  Buy as if these levels were settled, see which levels that earns, repeat.
guess(0, _, _, _, _, _, _) :- !.
guess(N, Ls, Blocks, Rows, Warm, G, S) :-
    (   buy_at(Ls, Blocks, Rows, Warm, G, S, Won), Won \== Ls
    ->  N1 is N - 1, guess(N1, Won, Blocks, Rows, Warm, G, S)
    ;   true
    ).

%! buy_at(+Levels, +Blocks, +Rows, +Warm, +Ctx, +State, -Won) is semidet.
%  Every block at its cheapest with each supplier at the given level. A
%  supplier who does not reach theirs is made to look cheaper, a few times.
buy_at(Ls, Blocks0, Rows, Warm, G, S, Won) :-
    g_sws(G, Sws0), g_nc(G, NC), g_unit(G, Unit),
    maplist(at_level, Ls, Sws0, Sws1),
    settle(Blocks0, Sws1, G, Blocks, Sws),
    factors(Sws, NC, Unit, Fs),
    maplist(warm_charge(Warm), Rows, Lam),
    Step is max(1, Unit // 100),
    buy_rounds(4, Step, Fs, Ls, Sws, Blocks, Rows, Lam, G, S, Won).
buy_rounds(N, Step, Fs, Ls, Sws, Blocks, Rows, Lam, G, S, Won) :-
    g_nc(G, NC),
    charged(Rows, Lam, Fs, G, Ch),
    maplist(charge_block(Ch), Blocks, CBs),
    evaluate(CBs, G, _, Sol),
    totals(Blocks, Sol, NC, Tot),
    offer(Blocks, Sol, Tot, G, S),
    maplist(level_won(Tot, NC), Sws, Won0),
    (   N > 0, favour(Ls, Won0, Sws, Step, Fs, Fs1), Fs1 \== Fs
    ->  N1 is N - 1, Step1 is 2*Step,
        buy_rounds(N1, Step1, Fs1, Ls, Sws, Blocks, Rows, Lam, G, S, Won)
    ;   Won = Won0
    ).
favour([], [], [], _, Fs, Fs).
favour([L|Ls], [W|Ws], [sw(Js,_,_,_)|Ss], Step, Fs0, Fs) :-
    ( W < L -> duplicate_term(Fs0, Fs1), cheaper(Js, Step, Fs1) ; Fs1 = Fs0 ),
    favour(Ls, Ws, Ss, Step, Fs1, Fs).
cheaper([], _, _).
cheaper([J|Js], Step, Fs) :- arg(J, Fs, F), F1 is F - Step, setarg(J, Fs, F1), cheaper(Js, Step, Fs).

%! polish(+Ctx, +State) is det.
%  Move one supplier of the best award to another level at a time, for as
%  long as that helps. Takes at most a tenth of the time that is left.
polish(G, S) :-
    g_sws(G, Sws), g_deadline(G, DL), arg(1, S, U), arg(5, S, Last),
    (   ( Sws == [] ; U == none ; U == Last )
    ->  true
    ;   get_time(T0),
        ( DL == inf -> Stop is T0 + 10 ; Stop is T0 + (DL - T0) / 10 ),
        polish_rounds(G, S, Stop),
        arg(1, S, U1), nb_setarg(5, S, U1)
    ).
polish_rounds(G, S, Stop) :-
    g_sws(G, Sws), g_nc(G, NC), g_blocks(G, Blocks), g_rows(G, Rows),
    arg(1, S, U), arg(2, S, Sol),
    totals(Blocks, Sol, NC, Tot),
    maplist(level_now(Tot, NC), Sws, Ls),
    (   nth1(I, Sws, sw(_,Lo,Hi,_)), Lo < Hi,
        nth1(I, Ls, L, Others), between(Lo, Hi, L1), L1 =\= L,
        ( past(Stop) -> ! , fail ; true ),
        nth1(I, Try, L1, Others),
        \+ \+ buy_at(Try, Blocks, Rows, [], G, S, _),
        arg(1, S, U1), U1 < U
    ->  polish_rounds(G, S, Stop)
    ;   true
    ).
level_now(Tot, NC, sw(Js,_,_,Lv), L) :- won(Js, Tot, NC, U, Sp), reached(Lv, U, Sp, L).
past(T) :- get_time(Now), Now >= T.
at_level(L, sw(Js,_,_,Lv), sw(Js,L,L,Lv)).
level_won(Tot, NC, sw(Js,L0,_,Lv), L) :-
    won(Js, Tot, NC, U, Sp), ( reached(Lv, U, Sp, L1), L1 \== none -> L = L1 ; L = L0 ).

%  Fails if every level is out.
open_levels([], _, _, Sw, Sw) :- !.
open_levels(_, Open, I, sw(Js,_,_,Lv), sw(Js,Lo,Hi,Lv)) :-
    findall(L, member(I-(L-_), Open), Ls), Ls \== [],
    min_list(Ls, Lo), max_list(Ls, Hi).

split_level(Sw, Tot, G, A) :- unearned(Sw, Tot, G, A, _), !.
split_level(sw(Js,0,_,[lv(off,_,_,_)|_]), Tot, G, 0) :-
    g_max_on(G, Max), Max \== inf, g_nc(G, NC), won(Js, Tot, NC, U, _), U > 1.0e-9.

%  The cheapest bound among levels A to B, never below the node's own.
side(I, A, B, Open, U, LB0, LB) :-
    findall(C, ( member(I-(L-C), Open), L >= A, L =< B ), Cs),
    ( Cs == [] -> LB = U ; min_list(Cs, C), LB is max(LB0, C) ).

split_switch(Sws, Mix, G, SwA, SwB) :-
    g_max_on(G, GMaxOn), g_nc(G, GNc),
    Sws \== [],
    mean_totals(Mix, Tot),
    findall(Err-(I-A), ( nth1(I, Sws, Sw), unearned(Sw, Tot, G, A, Err) ), Es),
    (   Es \== []
    ->  keysort(Es, Up), last(Up, _-(I-A))
    ;   GMaxOn \== inf,
        findall(Sp-(I-0), ( nth1(I, Sws, sw(Js,0,_,[lv(off,_,_,_)|_])), won(Js, Tot, GNc, U, Sp), U > 1.0e-9 ), Us),
        include(is_on, Sws, On), length(On, NOn), length(Us, NUs),
        NOn + NUs > GMaxOn
    ->  keysort(Us, [_-(I-A)|_])
    ),
    nth1(I, Sws, sw(Js,Lo,Hi,Lv), Rest),
    A1 is A + 1,
    nth1(I, SwA, sw(Js,Lo,A,Lv), Rest),
    nth1(I, SwB, sw(Js,A1,Hi,Lv), Rest).

%  Err: how much too cheap the open terms make this supplier.
unearned(sw(Js,Lo,Hi,Lv), Tot, G, A, Err) :-
    g_nc(G, GNc), g_unit(G, GUnit),
    Lo < Hi,
    won(Js, Tot, GNc, U, Sp),
    U > 1.0e-9,
    nth0(Hi, Lv, lv(_,_,_,Best)),
    reached(Lv, U + 1.0e-7*U, Sp + 1.0e-9*abs(Sp), A0),
    (   A0 == none
    ->  A = 0, Err is (GUnit - Best)*Sp + Sp + 1.0
    ;   A is max(Lo, min(A0, Hi)), A < Hi,
        nth0(A, Lv, lv(_,_,_,F)),
        Err is (F - Best)*Sp, Err > 0
    ).

%  Totals of the whole mix. One award alone keeps its exact integers.
mean_totals([_-award(Tot,_)], Tot) :- !.
mean_totals(Mix, Tot) :-
    findall(L, ( member(W-award(T,_), Mix), T =.. [_|L0], maplist(weighted(W), L0, L) ), [L1|Ls]),
    foldl(add_lists, Ls, L1, L), Tot =.. [z|L].
weighted(W, X, Y) :- Y is W*X.
add_lists(A, B, C) :- maplist(plus_, A, B, C).
plus_(X, Y, Z) :- Z is X + Y.

split_block(Blocks, Mix, G, BI, Sides) :-
    g_packs(G, GPacks),
    pairs_keys_values(Mix, Ws, Aws), maplist(arg(2), Aws, Sols),
    B0 = best(0.0, none, low),
    disagree(Blocks, Sols, Ws, 1, B0),
    (   B0 = best(_, at(BI, EI, X), Side)
    ->  nth1(BI, Blocks, block(_,_,_,_,Es,_,_)),
        split_at(EI, Es, X, EsA, EsB),
        ( Side == high -> Sides = [EsB, EsA] ; Sides = [EsA, EsB] )
    ;   spread(Sols, Ws, BI, EI, X)
    ->  nth1(BI, Blocks, block(_,_,_,_,Es,_,_)),
        nth1(EI, Es, E, Rest),
        cut_entry(E, X, A1, B1),
        ( A1 == none -> EsA = none ; nth1(EI, EsA, A1, Rest) ),
        ( B1 == none -> EsB = none ; nth1(EI, EsB, B1, Rest) ),
        Sides = [EsA, EsB]
    ;   open_bundle(GPacks, Blocks, BI, EI, Es)
    ->  split_at(EI, Es, 0, EsA, EsB), Sides = [EsB, EsA]
    ).

open_bundle(Packs, Blocks, B, I, Es) :-
    member(pack(_,Bns), Packs), member(bundle([at(B,I,_)|_]), Bns),
    nth1(B, Blocks, block(_,_,_,_,Es,_,_)), nth1(I, Es, e(_,_,z,[_|_],_,_,_,_)), !.

spread(Sols, Ws, BI, EI, X) :-
    Sols = [First|_],
    nth1(BI, First, _-Xs0), nth1(EI, Xs0, X0),
    findall(V, ( member(Sol, Sols), nth1(BI, Sol, _-Xs), nth1(EI, Xs, V) ), Vs),
    member(V1, Vs), V1 =\= X0, !,
    foldl(add_product, Vs, Ws, 0.0, S),
    sum_list(Ws, WT),
    min_list(Vs, Mn), max_list(Vs, Mx),
    X is max(Mn, min(Mx - 1, floor(S / WT))).
add_product(V, W, S0, S) :- S is S0 + V*W.

cut_entry(e(J,T,Z,Ms,_,_,_,_), X, A, B) :-
    findall(m(L,H1,P,F), ( member(m(L,H,P,F), Ms), L =< X, H1 is min(H,X) ), LowMs),
    findall(m(L1,H,P,F), ( member(m(L,H,P,F), Ms), H > X, L1 is max(L,X+1) ), HighMs),
    entry(J, T, Z, LowMs, A0, OkA),
    ( OkA == true -> A = A0 ; A = none ),
    entry(J, T, nz, HighMs, B0, OkB),
    ( OkB == true -> B = B0 ; B = none ).

disagree([], _, _, _, _).
disagree([block(_,_,_,NMax,Es,_,_)|Bs], Sols, Ws, I, Best) :-
    heads(Sols, Hs, Ts),
    (   Hs = [_-X0|Hr], \+ ( member(_-X1, Hr), X1 \== X0 )
    ->  true
    ;   pairs_values(Hs, Xss),
        disagree_entries(Es, Xss, Ws, NMax, I, 1, Best)
    ),
    I1 is I + 1,
    disagree(Bs, Ts, Ws, I1, Best).
heads([], [], []).
heads([[H|T]|Os], [H|Hs], [T|Ts]) :- heads(Os, Hs, Ts).

disagree_entries([], _, _, _, _, _, _).
disagree_entries([E|Es], Xss, Ws, NMax, I, K, Best) :-
    heads(Xss, Xs, Ts),
    E = e(_,Pd,Z,Ms,_,_,_,_),
    (   ( Ms = [_], Z == nz ; Ms == []
        ; Ms = [m(1,_,_,0)], NMax >= 1000, \+ exceptional(Pd, 1) )      % 0 or 1 upwards is no choice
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
