:- module(lp, [
       lp_start/4, lp_add/3, lp_solve/2, lp_prices/2, lp_value/2,
       lp_short/1, lp_dearer/2, lp_mix/2, dot/4
   ]).

/** <module> The restricted master LP

Floats, and only used to propose prices: every bound that comes from them is
recomputed in integers by alloc.pl.
*/

:- set_prolog_flag(optimise, true).
:- use_module(library(lists)).
:- use_module(library(apply)).
:- use_module(library(pairs)).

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

%! dot(+As, +Bs, +S0, -S)
dot([], [], S, S).
dot([A|As], [B|Bs], S0, S) :- S1 is S0 + A*B, dot(As, Bs, S1, S).

%  Named rather than lambdas: SWI-Prolog 10 compiles a lambda on first use,
%  and a first use inside snapshot/1 is undone when it ends.
to_float(X, Y) :- Y is float(X).
zero(_, 0.0).
dual_price(Y, L) :- L is max(0.0, -Y).
raise_short(Big, b(short(K),_,X,R), B) :- !, B = b(short(K),Big,X,R).
raise_short(_, B, B).
