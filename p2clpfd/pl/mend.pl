:- module(mend, [candidate/3]).

/** <module> From a mix of answers to an award

The best charges on the rows leave a few blocks undecided between answers.
candidate/3 turns such a mix into whole awards that keep every row. It only
looks for good awards: alloc.pl checks and prices what comes out, and proves
bounds without it.
*/

:- set_prolog_flag(optimise, true).
:- use_module(library(lists)).
:- use_module(library(apply)).
:- use_module(library(pairs)).
:- use_module(library(record)).
:- use_module(block).

%  What alloc.pl hands over. Each field has a reader, such as p_rows(P, Rows).
:- record p(blocks, rows, scales, factors, charge, nc, unit, in_pack, deadline).

%! candidate(+P, +Mix, -Sol) is nondet.
%  Start from each of the heaviest awards in the mix and from their average.
%  Rows that only count units make a network once modes are fixed, so moves
%  are shortest paths and whole units come for free. Rows on spend do not:
%  there, moves go one at a time, the least costly per unit of rule first.
candidate(P, Mix, Sol) :-
    p_rows(P, PRows), p_deadline(P, PDeadline),
    pairs_keys_values(Mix, Ws, Aws), maplist(arg(2), Aws, Sols0),
    first_few(4, Sols0, Sols),
    (   \+ member(row(_,_,_,_,none), PRows)
    ->  maplist(unit_row, PRows, Rows),
        nth1(I, Sols, Start), \+ ( I > 1, late(PDeadline) ),
        select(Start, Sols, Others),
        blend(P, Start, Others, Rows, Sol1),
        repair(P, Sol1, Rows, Sol)
    ;   (   Sols = [_,_|_], average(P, Sols0, Ws, Start)
        ;   nth1(I, Sols, Start), \+ ( I > 1, late(PDeadline) )
        ),
        nudge(P, Start, Sol)
    ).

first_few(N, L, F) :- ( length(F, N), append(F, _, L) -> true ; F = L ).
unit_row(row(_,S,B,_,Cs), row(S,B,Cs)).

late(inf) :- !, fail.
late(DL) :- get_time(T), T >= DL.

in_pack(none, _) :- !, fail.
in_pack(F, I) :- arg(I, F, 1).

%  Units per class.
units(Blocks, Sol, NC, Tot) :-
    length(L, NC), maplist(=(0), L), Tot =.. [u|L],
    add_units(Blocks, Sol, Tot).
add_units([], [], _).
add_units([block(_,_,_,_,Es,_,_)|Bs], [_-Xs|Ss], Tot) :-
    add_block(Es, Xs, Tot), add_units(Bs, Ss, Tot).
add_block([], [], _).
add_block([E|Es], [X|Xs], Tot) :-
    ( X =:= 0 -> true ; arg(1, E, J), arg(J, Tot, V), V1 is V + X, setarg(J, Tot, V1) ),
    add_block(Es, Xs, Tot).

sum_args([], _, S, S).
sum_args([C|Cs], T, S0, S) :- arg(C, T, V), S1 is S0 + V, sum_args(Cs, T, S1, S).

%% ------------------------------------------------------------------ %%
%%  Starting points                                                    %%
%% ------------------------------------------------------------------ %%

%  Walk the blocks; where another solution in the mix would bring violated
%  rows closer to their limit without breaking others, take it. Blocks in a
%  pack stay as they are: they only change together.
blend(P, Start, Others, Rows, Sol) :-
    p_blocks(P, PBlocks), p_nc(P, PNc), p_in_pack(P, PInPack),
    units(PBlocks, Start, PNc, Tot),
    row_excess(Rows, Tot, 0, V0),
    transpose_sols(Start, Others, Alts),
    blend_(PBlocks, 1, PInPack, Alts, Rows, Tot, V0, Sol).

transpose_sols([], _, []).
transpose_sols([S|Ss], Os, [S-Hs|Out]) :-
    heads(Os, Hs, Ts), transpose_sols(Ss, Ts, Out).
heads([], [], []).
heads([[H|T]|Os], [H|Hs], [T|Ts]) :- heads(Os, Hs, Ts).

blend_([], _, _, [], _, _, _, []).
blend_([B|Bs], I, F, [(Id-Xs)-Alts|As], Rows, Tot, V0, [Id-Ys|Sol]) :-
    (   V0 > 0, \+ in_pack(F, I), B = block(_,_,_,_,Es,_,_),
        member(_-Zs, Alts), Zs \== Xs,
        swap_totals(Es, Xs, Zs, Tot, Tot1),
        row_excess(Rows, Tot1, 0, V1), V1 < V0
    ->  Ys = Zs, Tot2 = Tot1, V2 = V1
    ;   Ys = Xs, Tot2 = Tot, V2 = V0
    ),
    I1 is I + 1,
    blend_(Bs, I1, F, As, Rows, Tot2, V2, Sol).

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

%  The average of the mix, block by block, where that is an award; else what
%  the heaviest solution says.
average(P, Sols, Ws, Sol) :-
    p_blocks(P, PBlocks), p_in_pack(P, PInPack),
    sum_list(Ws, W),
    average_(PBlocks, 1, PInPack, Sols, Ws, W, Sol).
average_([], _, _, _, _, _, []).
average_([B|Bs], I, F, Sols, Ws, W, [Id-Ys|Out]) :-
    heads(Sols, Hs, Ts),
    Hs = [Id-Xs|Hr],
    (   \+ ( member(_-Zs, Hr), Zs \== Xs ) -> Ys = Xs
    ;   \+ in_pack(F, I), pairs_values(Hs, Xss), mean_split(B, Xss, Ws, W, Ys) -> true
    ;   Ys = Xs
    ),
    I1 is I + 1,
    average_(Bs, I1, F, Ts, Ws, W, Out).

mean_split(block(_,D,Mn,Mx,Es,Ne,_), Xss, Ws, W, Ys) :-
    Ne == [],
    mean_each(Es, Xss, Ws, W, Fs),
    maplist(whole_part, Fs, Fl), sum_list(Fl, S), Miss is D - S,
    findall(R-I, ( nth1(I, Fs, V), R is floor(V) - V ), Rs0), keysort(Rs0, Rs),
    length(Up, Miss), append(Up, _, Rs), pairs_values(Up, Is),
    bump(Fl, 1, Is, Ys),
    maplist(allowed, Es, Ys),
    include(<(0), Ys, On), length(On, N), N >= Mn, N =< Mx.
mean_each([], _, _, _, []).
mean_each([_|Es], Xss, Ws, W, [V|Vs]) :-
    heads(Xss, Xs, Ts), weighted_sum(Xs, Ws, 0.0, S), V is S/W, mean_each(Es, Ts, Ws, W, Vs).
weighted_sum([], [], S, S).
weighted_sum([X|Xs], [W|Ws], S0, S) :- S1 is S0 + X*W, weighted_sum(Xs, Ws, S1, S).
whole_part(V, I) :- I is floor(V + 1.0e-9).
bump([], _, _, []).
bump([X|Xs], I, Is, [Y|Ys]) :-
    ( memberchk(I, Is) -> Y is X + 1 ; Y = X ), I1 is I + 1, bump(Xs, I1, Is, Ys).
allowed(E, X) :- entry_cost(E, X, _).

%% ------------------------------------------------------------------ %%
%%  Blocks with their modes held                                       %%
%% ------------------------------------------------------------------ %%

%  flex(Block, [f(Class,Period,X,Lo,Hi,Price,Spend,Charged), ...]) lives in a
%  mutable compound so that moves are cheap; everything is undone on
%  backtracking. Price is what a unit costs at this node's terms, Spend what
%  it is quoted at, Charged what it costs with the charges on the rows.
flexed(P, Sol, Arr) :-
    p_blocks(P, PBlocks), p_in_pack(P, PInPack), p_factors(P, PFactors), p_charge(P, PCharge), p_unit(P, PUnit),
    flex_blocks(PBlocks, 1, PInPack, Sol, p(PFactors, PCharge, PUnit), Flex),
    Arr =.. [fx|Flex].
flex_blocks([], _, _, [], _, []).
flex_blocks([block(_,D,_,NMax,Es,Ne,H)|Bs], I, F, [_-Xs|Ss], Pr, [flex(Fs,Ne,D)|Out]) :-
    ( NMax >= 1000, \+ in_pack(F, I) -> May = true ; May = false ),
    flex_entries(Es, Xs, May, H, Pr, Fs),
    I1 is I + 1,
    flex_blocks(Bs, I1, F, Ss, Pr, Out).
flex_entries([], [], _, _, _, []).
flex_entries([E|Es], [X|Xs], May, H, Pr, [f(J,T,X,Lo,Hi,P,V,R)|Fs]) :-
    E = e(J,T,_,Ms,_,_,_,_),
    (   X =:= 0
    ->  Lo = 0, ( May == true, Ms = [m(1,Hi,V,0)|_], \+ exceptional(T, 1) -> true ; Hi = 0, V = 0 )
    ;   entry_mode(Ms, X, m(Lo,Hi,V,_)) ),
    Pr = p(Fa, ch(Al,Pi,Wait,_,_), Unit),
    ( H =:= 0 -> HT = 0 ; HT is H*T ),
    arg(J, Fa, K), arg(J, Al, A), arg(J, Pi, P0),
    P is V*K - HT*Unit,
    R is V*A + P0 - HT*Wait,
    flex_entries(Es, Xs, May, H, Pr, Fs).

rebuild([], [], []).
rebuild([Id-_|Ss], [flex(Fs,_,_)|Fl], [Id-Ys|Out]) :-
    maplist(arg(3), Fs, Ys), rebuild(Ss, Fl, Out).

%% ------------------------------------------------------------------ %%
%%  Rows with spend in them: one move at a time                        %%
%% ------------------------------------------------------------------ %%

%! nudge(+P, +Sol0, -Sol) is semidet.
%  Move units inside blocks until no row is violated, then while it saves
%  money. rm(Room, Scale, UnitWeights, SpendWeights) is a row turned so that
%  activity uses up room.
nudge(P, Sol0, Sol) :-
    p_nc(P, PNc), p_rows(P, PRows), p_scales(P, PScales), p_deadline(P, PDeadline),
    flexed(P, Sol0, Arr),
    maplist(room_row(PNc), PRows, PScales, Rooms0),
    functor(Arr, _, NB),
    use_all(1, NB, Arr, Rooms0, Rooms),
    ( NB > 300 -> Max = 60 ; Max = 400 ),
    nudge_loop(Max, NB, Arr, Rooms, PDeadline),
    Arr =.. [_|Flex],
    rebuild(Sol0, Flex, Sol).

room_row(NC, row(_,S,B,Ws,_), Sc, rm(R,Sc,WU,WS)) :-
    length(L1, NC), maplist(=(0), L1), WU =.. [w|L1],
    length(L2, NC), maplist(=(0), L2), WS =.. [w|L2],
    ( S == le -> G = 1, R = B ; G = -1, R is -B ),
    ( member(I-W, Ws), V is G*W,
      ( I =< NC -> nb_setarg(I, WU, V) ; J is I - NC, nb_setarg(J, WS, V) ), fail ; true ).

%  Charges that come once stay out of the moves but do use up room.
use_all(I, NB, _, Rs, Rs) :- I > NB, !.
use_all(I, NB, Arr, Rs0, Rs) :-
    arg(I, Arr, flex(Fs,_,_)), use_entries(Fs, Rs0, Rs1), I1 is I + 1, use_all(I1, NB, Arr, Rs1, Rs).
use_entries([], Rs, Rs).
use_entries([f(J,_,X,_,_,_,V,_)|Fs], Rs0, Rs) :-
    ( X =:= 0 -> Rs1 = Rs0 ; use_room(Rs0, J, V, X, Rs1) ), use_entries(Fs, Rs1, Rs).
use_room([], _, _, _, []).
use_room([rm(R0,Sc,WU,WS)|Rs], J, V, X, [rm(R,Sc,WU,WS)|Out]) :-
    arg(J, WU, A), arg(J, WS, B), R is R0 - (A + B*V)*X, use_room(Rs, J, V, X, Out).

nudge_loop(N, NB, Arr, Rooms, DL) :-
    worst_row(Rooms, 1, 0, none, V),
    B = best(inf, 0, 0, 0, 0),
    (   V \== none
    ->  N > 0,
        scan_moves(1, NB, Arr, Rooms, V, B),
        make_move(B, Arr, Rooms, Rooms1),
        N1 is N - 1,
        nudge_loop(N1, NB, Arr, Rooms1, DL)
    ;   N > 0, \+ late(DL),
        scan_moves(1, NB, Arr, Rooms, save, B),
        make_move(B, Arr, Rooms, Rooms1)
    ->  N1 is N - 1,
        nudge_loop(N1, NB, Arr, Rooms1, DL)
    ;   true
    ).

worst_row([], _, _, V, V).
worst_row([rm(R,Sc,_,_)|Rs], I, W0, V0, V) :-
    W is -R/Sc,
    ( R < 0, W > W0 -> W1 = W, V1 = I ; W1 = W0, V1 = V0 ),
    I1 is I + 1, worst_row(Rs, I1, W1, V1, V).

make_move(best(Sc,I,IA,IB,Am), Arr, Rooms, Rooms2) :-
    Sc \== inf,
    arg(I, Arr, flex(Fs,Ne,D)),
    nth1(IA, Fs, f(JA,_,_,_,_,_,VA,_)), nth1(IB, Fs, f(JB,_,_,_,_,_,VB,_)),
    move(Fs, 1, IA, IB, Am, Fs1),
    setarg(I, Arr, flex(Fs1,Ne,D)),
    Back is -Am,
    use_room(Rooms, JA, VA, Back, Rooms1), use_room(Rooms1, JB, VB, Am, Rooms2).

scan_moves(I, NB, _, _, _, _) :- I > NB, !.
scan_moves(I, NB, Arr, Rooms, Goal, B) :-
    arg(I, Arr, flex(Fs,Ne,_)),
    givers(Fs, 1, Gs),
    (   Gs == [] -> true
    ;   takers(Fs, 1, Ts),
        ( member(g(_,T1,R1,_,IA), Gs), member(g(_,T2,R2,_,IB), Ts), IA =\= IB,
          Top0 is min(R1, R2),
          ( Ne == [] -> Top = Top0 ; nested_move(Ne, Fs, T1, T2, Top0, Top), Top > 0 ),
          nth1(IA, Fs, A), nth1(IB, Fs, C),
          move_value(Goal, A, C, Rooms, Top, Score, Am),
          arg(1, B, S0), ( S0 == inf -> true ; Score < S0 ),
          nb_setarg(1, B, Score), nb_setarg(2, B, I), nb_setarg(3, B, IA), nb_setarg(4, B, IB), nb_setarg(5, B, Am),
          fail
        ; true )
    ),
    I1 is I + 1,
    scan_moves(I1, NB, Arr, Rooms, Goal, B).

%  Score: lower is better. To fix a row, what the move costs beyond the
%  charges per unit of rule it frees; to save, the money.
move_value(save, f(JA,_,_,_,_,PA,VA,_), f(JB,_,_,_,_,PB,VB,_), Rooms, Top, Score, Am) :-
    PB < PA,
    move_room(Rooms, 0, 1, JA, VA, JB, VB, Top, Am, _),
    Am >= 1,
    Score is (PB - PA)*Am.
move_value(V, f(JA,_,_,_,_,_,VA,RA), f(JB,_,_,_,_,_,VB,RB), Rooms, Top, Score, Am) :-
    integer(V),
    move_room(Rooms, V, 1, JA, VA, JB, VB, Top, Am, Frees),
    Am >= 1,
    Score is (RB - RA) / Frees.

%  How far the move can go. Row V is the one to fix; other rows that are
%  already violated must not get worse.
move_room([], _, _, _, _, _, _, Am, Am, _).
move_room([rm(R,Sc,WU,WS)|Rs], V, K, JA, VA, JB, VB, Am0, Am, Frees) :-
    arg(JA, WU, UA), arg(JA, WS, SA), arg(JB, WU, UB), arg(JB, WS, SB),
    Use is UB + SB*VB - UA - SA*VA,
    (   K =:= V
    ->  Use < 0, Frees is -Use/Sc,
        Am1 is min(Am0, (R + Use + 1) // Use)               % ceiling of R/Use, both negative
    ;   Use =< 0 -> Am1 = Am0
    ;   R >= Use, Am1 is min(Am0, R // Use)
    ),
    K1 is K + 1,
    move_room(Rs, V, K1, JA, VA, JB, VB, Am1, Am, Frees).

%% ------------------------------------------------------------------ %%
%%  Rows that count units: shortest paths                              %%
%% ------------------------------------------------------------------ %%

%! repair(+P, +Sol0, +Rows, -Sol) is semidet.
%
%  Keep every entry in the mode it is in and move units between entries of
%  the same block: first until no row is violated, then while it saves
%  money. Each move is a shortest path, so with modes fixed the result is
%  the network-flow optimum.
repair(P, Sol0, Rows, Sol) :-
    p_blocks(P, PBlocks), p_nc(P, PNc), p_deadline(P, PDeadline),
    units(PBlocks, Sol0, PNc, Tot),
    flexed(P, Sol0, Arr),
    repair_loop(4000, Arr, Rows, PNc, PDeadline, Tot),
    Arr =.. [_|Flex],
    rebuild(Sol0, Flex, Sol).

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
givers([f(J,T,X,Lo,_,P,_,_)|Fs], I, Out) :-
    ( X > Lo -> R is X-Lo, Out = [g(J,T,R,P,I)|O1] ; Out = O1 ),
    I1 is I+1, givers(Fs, I1, O1).
takers([], _, []).
takers([f(J,T,X,_,Hi,P,_,_)|Fs], I, Out) :-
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
later_x([f(_,T1,X,_,_,_,_,_)|Fs], T, U0, U) :-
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
    F = f(J,T,X,Lo,Hi,P,V,R),
    (   I =:= IA -> X1 is X-Am, X1 >= Lo, F1 = f(J,T,X1,Lo,Hi,P,V,R)
    ;   I =:= IB -> X1 is X+Am, X1 =< Hi, F1 = f(J,T,X1,Lo,Hi,P,V,R)
    ;   F1 = F
    ),
    I1 is I+1, move(Fs, I1, IA, IB, Am, Out).
