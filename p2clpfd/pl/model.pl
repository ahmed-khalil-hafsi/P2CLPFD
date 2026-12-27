:- module(model, [
       load_facts/1, patch_facts/1, clear_facts/0,
       parts/1, suppliers/1, quoted/2, qualified/2, disqualified/3,
       qty_bounds/5, unit_price/4, price_tiers/3, min_count/2, max_count/2,
       step_of/2, total_demand/1, periods/1, horizon/2,
       compile/4, solve_model/2, award_lines/3, award_total/3, award_violation/2,
       supplier_units/3, share_units/2, landed/4, region_of/3, must_award/2,
       money/2, pct/2
   ]).

/** <module> The sourcing model

What the buyer wrote, as Prolog facts, and what each fact means.

Every rule is one fact. Loading a file asserts them; a what-if asserts or
retracts a few inside snapshot/1, so nothing it does can outlive it.

Units: quantities are whole numbers. Money is an integer in 1/money_scale of
the buyer's currency unit, so 4.20 is exact. Percentages are parts per
million of the whole (5% = 50000), so 33.3% is exact too.
*/

:- set_prolog_flag(optimise, true).
:- use_module(library(lists)).
:- use_module(library(apply)).
:- use_module(library(pairs)).
:- use_module(library(assoc)).
:- use_module(library(error)).
:- use_module(alloc).

:- dynamic
    demand/2,             % Part, Units
    cost/3,               % Supplier, Part, Money
    tier/4,               % Supplier, Part, FromUnits, Money
    capacity/3,           % Supplier, Part, Units
    moq/3,                % Supplier, Part, Units
    share_min/3,          % Part, Supplier, Ppm
    share_max/3,          % Part, Supplier, Ppm
    at_least/3,           % Part, Supplier, Units      (used by "why not?")
    fixed_cost/3,         % Supplier, Part, Money
    min_suppliers/2,      % Part, N
    dual_source/1,        % Part
    max_suppliers/2,      % Part, N
    min_award/2,          % Part, Ppm of demand, for whoever is awarded any
    share_increment/2,    % Part, Ppm
    default_increment/1,  % Ppm
    global_capacity/2,    % Supplier, Units
    max_global_share/2,   % Supplier, Ppm
    noncost_adjustment/2, % Supplier, Money per unit
    region/2,             % Supplier, Region
    fx_rate/2,            % Region, Ppm
    logistics_cost/2,     % Region, Money per unit
    rebate/3,             % Supplier, Units, Ppm
    supplier_route/2,     % Supplier, Route
    route_capacity/2,     % Route, Units
    max_route_share/2,    % Route, Ppm
    otif/2,               % Supplier, Ppm
    min_otif/1,           % Ppm
    lead_time/3,          % Supplier, Part, Days
    max_lead_time/2,      % Part, Days
    certification/2,      % Supplier, Cert
    required_cert/2,      % Part, Cert
    period_demand/3,      % Part, Period, Units
    period_capacity/4,    % Supplier, Part, Period, Units
    holding_cost/2,       % Part, Money per unit per period
    price_shift/3,        % Supplier, Part, Money off the landed price
    model_gap/1,          % stop within this fraction of the bound
    ignore_portfolio/0,   % present: leave out rules that span parts
    money_scale/1.        % Integer

fact(F) :-
    member(N/A, [demand/2, cost/3, tier/4, capacity/3, moq/3, share_min/3,
        share_max/3, at_least/3, fixed_cost/3, min_suppliers/2, dual_source/1,
        max_suppliers/2, min_award/2, share_increment/2, default_increment/1,
        global_capacity/2, max_global_share/2, noncost_adjustment/2, region/2,
        fx_rate/2, logistics_cost/2, rebate/3, supplier_route/2,
        route_capacity/2, max_route_share/2, otif/2, min_otif/1, lead_time/3,
        max_lead_time/2, certification/2, required_cert/2, period_demand/3,
        period_capacity/4, holding_cost/2, price_shift/3, model_gap/1, ignore_portfolio/0,
        money_scale/1]),
    functor(F, N, A).

%% ------------------------------------------------------------------ %%
%%  Loading and patching                                               %%
%% ------------------------------------------------------------------ %%

clear_facts :- forall(fact(F), retractall(F)).

%! load_facts(+Rows) is det.
%  Rows = [[Name|Args], ...], replacing everything loaded before.
load_facts(Rows) :-
    clear_facts,
    maplist(assert_row, Rows).

assert_row(Row) :-
    row_fact(Row, F),
    assertz(F).

row_fact(Row, F) :-
    F =.. Row,
    functor(F, N, A), functor(G, N, A),
    ( fact(G) -> true ; throw(error(domain_error(model_fact, Row), _)) ).

%! patch_facts(+Edits) is det.
%  [set|Row] replaces the fact with the same key; [add|Row] adds one;
%  [del|Row] removes all matches, where '*' matches anything.
patch_facts([]).
patch_facts([[Op|Row]|Es]) :-
    patch(Op, Row), patch_facts(Es).

patch(add, Row) :- assert_row(Row).
patch(set, Row) :-
    row_fact(Row, F),
    key_of(F, K), retractall(K), assertz(F).
patch(del, Row) :-
    maplist(any_or_same, Row, Pattern),
    row_fact(Pattern, F), retractall(F).

%  The key is every argument but the value.
key_of(F, K) :-
    functor(F, N, A), functor(K, N, A),
    ( memberchk(N, [tier]) -> Keep is A - 1
    ; N == rebate -> Keep = 1
    ; memberchk(N, [dual_source, certification, required_cert]) -> Keep = A
    ; Keep is A - 1 ),
    forall_keep(1, Keep, F, K).
forall_keep(I, N, _, _) :- I > N, !.
forall_keep(I, N, F, K) :- arg(I, F, X), arg(I, K, X), I1 is I+1, forall_keep(I1, N, F, K).

%% ------------------------------------------------------------------ %%
%%  Reading the model                                                  %%
%% ------------------------------------------------------------------ %%

parts(Ps) :- findall(P, demand(P,_), L), sort(L, Ps).
suppliers(Ss) :- findall(S, ( cost(S,_,_) ; tier(S,_,_,_) ), L), sort(L, Ss).
quoted(S, P) :- ( cost(S,P,_) -> true ; tier(S,P,_,_) -> true ).

%! disqualified(+Part, +Supplier, -Reason) is nondet.
%  Gates remove a supplier before price is looked at. No record counts as
%  a fail: unknown performance is not a pass.
disqualified(_, S, otif(Actual, Need)) :-
    min_otif(Need),
    ( otif(S, A) -> A < Need, Actual = A ; Actual = unknown ).
disqualified(P, S, lead_time(Actual, Max)) :-
    max_lead_time(P, Max),
    ( lead_time(S, P, A) -> A > Max, Actual = A ; Actual = unknown ).
disqualified(P, S, certification(C)) :-
    required_cert(P, C),
    \+ certification(S, C).

qualified(P, S) :- \+ disqualified(P, S, _).

min_count(P, N) :-
    ( min_suppliers(P, A) -> true ; A = 0 ),
    ( dual_source(P) -> N is max(A, 2) ; N = A ).
max_count(P, N) :- ( max_suppliers(P, N0) -> N = N0 ; N = 1000 ).

step_of(P, Ppm) :-
    ( share_increment(P, X) -> Ppm = X ; default_increment(X), Ppm = X ).

total_demand(T) :- findall(D, demand(_,D), Ds), sum_list(Ds, T).

periods(Ts) :- findall(T, period_demand(_,T,_), L), sort(L, Ts).

%! qty_bounds(+Supplier, +Part, +Demand, -Lo, -Hi) is det.
%  Smallest and largest non-zero award the pair's own rules allow.
qty_bounds(S, P, D, Lo, Hi) :-
    findall(L, lower(S, P, D, L), Ls), max_list([1|Ls], Lo),
    findall(H, upper(S, P, D, H), Hs), min_list([D|Hs], Hi).

lower(S, P, _, Q) :- moq(S, P, Q).
lower(S, P, D, Q) :- share_min(P, S, Ppm), Q is -((-Ppm*D) div 1000000).
lower(_, P, D, Q) :- min_award(P, Ppm), Q is -((-Ppm*D) div 1000000).
lower(S, P, _, Q) :- at_least(P, S, Q).
upper(S, P, _, Q) :- capacity(S, P, Q).
upper(S, P, D, Q) :- share_max(P, S, Ppm), Q is (Ppm*D) // 1000000.

%  A minimum share (or an explicit at_least) is a promise to the supplier:
%  they are in the award. A minimum order only applies if they are.
must_award(S, P) :- share_min(P, S, Ppm), Ppm > 0, !.
must_award(S, P) :- at_least(P, S, Q), Q > 0.

%! unit_price(+Supplier, +Part, +Units, -Price) is semidet.
%  Landed price per unit: quote x FX + freight + adjustment. A rational in
%  money units, never rounded.
unit_price(S, P, Q, Price) :-
    price_tiers(S, P, Tiers),
    active_tier(Tiers, Q, Raw),
    landed(S, P, Raw, Price).

active_tier([F-C|Ts], Q, Raw) :- Q >= F, active_tier(Ts, Q, C, Raw).
active_tier([F-C|Ts], Q, _, Raw) :- Q >= F, !, active_tier(Ts, Q, C, Raw).
active_tier(_, _, C, C).

%! price_tiers(+Supplier, +Part, -Tiers) is semidet.
%  [From-Money, ...] ascending. A flat quote is one tier from 1. A quote
%  with both reads the flat price as what applies below the first break.
price_tiers(S, P, Tiers) :-
    findall(F-C, tier(S,P,F,C), Ts0),
    (   Ts0 == []
    ->  cost(S, P, C), Tiers = [0-C]
    ;   sort(1, @<, Ts0, Ts),
        ( Ts = [F1-_|_], F1 > 1, cost(S, P, C0) -> Tiers = [0-C0|Ts] ; Tiers = Ts )
    ).

landed(S, P, Raw, Price) :-
    region_of(S, Fx, Log),
    ( noncost_adjustment(S, Adj0) -> true ; Adj0 = 0 ),
    ( price_shift(S, P, Off) -> Adj is Adj0 - Off ; Adj = Adj0 ),
    (   Fx =:= 1000000 -> Price is Raw + Log + Adj
    ;   Price is (Raw*Fx) rdiv 1000000 + Log + Adj
    ).
region_of(S, Fx, Log) :-
    (   region(S, R)
    ->  ( fx_rate(R, Fx) -> true ; Fx = 1000000 ),
        ( logistics_cost(R, Log) -> true ; Log = 0 )
    ;   Fx = 1000000, Log = 0
    ).

%% ------------------------------------------------------------------ %%
%%  Compiling to blocks and rows                                       %%
%% ------------------------------------------------------------------ %%

%! horizon(-Kind, -Periods): `single`, or `multi` when the caller asks for
%  the multi-period plan.
horizon(single, [1]).
horizon(multi, Ts) :- periods(Ts), Ts = [_|_].

%! compile(+Kind, +Parts, +Rebates, -Problem) is semidet.
%
%  Rebates = [Supplier-State, ...] with State `earned`, `open` or `no`.
%  Problem = problem(Blocks, Rows, NClasses, Scale, Constant): real cost in
%  money units is (block cost + Constant) / Scale. Fails when some part has
%  no legal award at all by its own rules.
compile(Kind, Parts, Rebates, problem(Blocks, Rows, NC, Scale, Const)) :-
    suppliers(Ss),
    horizon(Kind, Ts),
    length(Ss, NS), length(Ts, NT),
    NC is max(1, NS*NT),
    findall(S-I, nth0(I, Ss, S), SI0), list_to_assoc(SI0, SI),
    maplist(raw_block(Kind, Ts, Ss, NS, Rebates), Parts, Raws, Consts),
    common_scale(Raws, Consts, Scale),
    maplist(final_block(Scale), Raws, Blocks),
    sum_rationals(Consts, 0, C0), Const is C0*Scale,
    ( ignore_portfolio -> Rows = []
    ; findall(R, rule_row(Kind, Ts, NS, SI, Rebates, R), Rows) ).

sum_rationals([], S, S).
sum_rationals([X|Xs], S0, S) :- S1 is S0+X, sum_rationals(Xs, S1, S).

raw_block(single, _, Ss, _, Reb, P, raw(P,D,NMin,NMax,Es,[]), 0) :-
    demand(P, D),
    min_count(P, NMin), max_count(P, NMax),
    ( step_of(P, Step) -> true ; Step = 0 ),
    findall(E, ( nth1(J, Ss, S), quoted(S, P), qualified(P, S),
                 raw_entry(S, P, D, J, Step, Reb, E) ), Es),
    \+ ( member(S, Ss), must_award(S, P), quoted(S, P), \+ usable(S, P, D) ).
raw_block(multi, Ts, Ss, NS, Reb, P, raw(P,D,0,1000,Es,Nested), Const) :-
    findall(U-Q, ( nth1(U, Ts, T), period_demand(P, T, Q) ), UQ),
    pairs_values(UQ, Qs), sum_list(Qs, D),
    ( holding_cost(P, H) -> true ; H = 0 ),
    foldl(add_carried(H), UQ, 0, Const),
    length(Ts, NT), Last is NT - 1,
    findall(U-Max, ( between(1, Last, U),
                     findall(Q, ( member(V-Q, UQ), V > U ), L), sum_list(L, Max) ), Nested),
    findall(E, ( nth1(U, Ts, T), nth1(I, Ss, S), quoted(S, P), qualified(P, S),
                 J is (U-1)*NS + I,
                 period_entry(S, P, T, U, H, D, J, Reb, E) ), Es).

usable(S, P, D) :- qualified(P, S), qty_bounds(S, P, D, Lo, Hi), Lo =< Hi.

%  re(Class, Period, Zero, [r(Lo,Hi,Price,Fixed), ...]) with rational money.
raw_entry(S, P, D, J, Step, Reb, re(J,1,Z,Ms)) :-
    qty_bounds(S, P, D, Lo, Hi),
    Lo =< Hi,
    ( must_award(S, P) -> Z = nz ; Z = z ),
    ( fixed_cost(S, P, F0) -> true ; F0 = 0 ),
    discount(S, Reb, K),
    Fixed is F0*K,
    price_tiers(S, P, Tiers),
    tier_modes(Tiers, S, P, K, Lo, Hi, Fixed, Ms0),
    grid_modes(Step, D, Ms0, Ms),
    Ms \== [].

period_entry(S, P, T, U, H, D, J, Reb, re(J,U,z,Ms)) :-
    ( moq(S, P, M) -> Lo is max(1, M) ; Lo = 1 ),
    ( period_capacity(S, P, T, C) -> Hi is min(C, D)
    ; capacity(S, P, C) -> Hi is min(C, D)
    ; Hi = D ),
    Lo =< Hi,
    discount(S, Reb, K),
    price_tiers(S, P, Tiers),
    tier_modes(Tiers, S, P, K, Lo, Hi, 0, Ms0),
    Off is U*H, maplist(cheaper_by(Off), Ms0, Ms),
    Ms \== [].

discount(S, Reb, K) :-
    (   memberchk(S-St, Reb), St \== no, rebate(S, _, Ppm)
    ->  K is (1000000 - Ppm) rdiv 1000000
    ;   K = 1
    ).

tier_modes([], _, _, _, _, _, _, []).
tier_modes([F-C|Ts], S, P, K, Lo, Hi, Fixed, Ms) :-
    ( Ts = [N-_|_] -> Top is min(Hi, N-1) ; Top = Hi ),
    Bot is max(Lo, F),
    (   Bot =< Top
    ->  landed(S, P, C, L), Pr is L*K,
        Ms = [r(Bot,Top,Pr,Fixed)|Ms1]
    ;   Ms = Ms1
    ),
    tier_modes(Ts, S, P, K, Lo, Hi, Fixed, Ms1).

%  An award step of 5% on 333 units is 16.65: a level is allowed at either
%  whole unit next to it, and the part still totals exactly.
grid_modes(0, _, Ms, Ms) :- !.
grid_modes(Step, D, Ms0, Ms) :-
    N is 1000000 // Step,
    findall(r(A,B,P,F),
            ( between(0, N, L),
              X is L*Step*D, Lo is X // 1000000, Hi is -((-X) div 1000000),
              member(r(A0,B0,P,F), Ms0),
              A is max(A0, Lo), B is min(B0, Hi), A =< B ),
            Ms1),
    sort(Ms1, Ms).

%  Smallest factor that makes every price an integer, divided by whatever
%  they all share: smaller numbers, and a coarser grid of possible totals.
common_scale(Raws, Consts, Scale) :-
    findall(V, ( member(raw(_,_,_,_,Es,_), Raws), member(re(_,_,_,Ms), Es),
                 member(r(_,_,P,F), Ms), ( V = P ; V = F ) ), Vs0),
    append(Consts, Vs0, Vs1), sort(Vs1, Vs),
    foldl(common_denominator, Vs, 1, Lcm),
    foldl(common_divisor(Lcm), Vs, 0, Gcd),
    ( Gcd =< 1 -> Scale = Lcm ; Scale is Lcm rdiv Gcd ).

final_block(Scale, raw(P,D,A,Z,Es0,Ne), block(P,D,A,Z,Es,Ne)) :-
    maplist(final_entry(Scale), Es0, Es).
final_entry(Scale, re(J,T,Z,Ms0), E) :-
    maplist(scaled_mode(Scale), Ms0, Ms),
    entry(J, T, Z, Ms, E, true).

%% ---- rules that span parts ----

rule_row(Kind, Ts, NS, SI, _, row(le, Cap, Cs)) :-
    global_capacity(S, Cap), get_assoc(S, SI, I),
    per_period(Kind, Ts, NS, [I], Cs).
rule_row(_, Ts, NS, SI, _, row(le, Cap, Cs)) :-
    max_global_share(S, Ppm), get_assoc(S, SI, I),
    share_units(Ppm, Cap), all_periods(Ts, NS, [I], Cs).
rule_row(Kind, Ts, NS, SI, _, row(le, Cap, Cs)) :-
    route_capacity(R, Cap), route_members(R, SI, Is),
    per_period(Kind, Ts, NS, Is, Cs).
rule_row(_, Ts, NS, SI, _, row(le, Cap, Cs)) :-
    max_route_share(R, Ppm), route_members(R, SI, Is),
    share_units(Ppm, Cap), all_periods(Ts, NS, Is, Cs).
rule_row(_, Ts, NS, SI, Reb, row(ge, Min, Cs)) :-
    member(S-earned, Reb), rebate(S, Min, _), get_assoc(S, SI, I),
    all_periods(Ts, NS, [I], Cs).

share_units(Ppm, Cap) :- total_demand(T), Cap is (Ppm*T) // 1000000.
route_members(R, SI, Is) :-
    findall(I, ( supplier_route(S, R), get_assoc(S, SI, I) ), Is), Is \== [].
all_periods(Ts, NS, Is, Cs) :-
    findall(C, ( nth0(U, Ts, _), member(I, Is), C is U*NS + I + 1 ), Cs).
per_period(_, Ts, NS, Is, Cs) :-
    nth0(U, Ts, _), findall(C, ( member(I, Is), C is U*NS + I + 1 ), Cs).

%% ------------------------------------------------------------------ %%
%%  Solving, including rebates                                         %%
%% ------------------------------------------------------------------ %%

%! solve_model(+Options, -Result) is det.
%
%  Options: kind(single|multi), parts(Ps), deadline(T), max_cost(Money).
%  Result = award(Status, Cost, Bound, [Part-[Supplier-[Period-Q,...],...],...])
%         | infeasible | unknown(Bound).
%  Status is `optimal` or `feasible`; Cost and Bound are rational money.
%
%  A rebate is a jump in the objective: reach the volume and the whole
%  spend is discounted. Leave it `open` and the discount is assumed without
%  the volume, which can only be too cheap: a valid bound. If the answer
%  happens to reach the volume it is right as it stands; otherwise split
%  into "reach it" and "pay full price".
solve_model(Options, Result) :-
    ( memberchk(kind(Kind), Options) -> true ; Kind = single ),
    ( memberchk(parts(Ps), Options) -> true ; all_parts(Kind, Ps) ),
    ( memberchk(deadline(DL), Options) -> true ; DL = inf ),
    ( model_gap(Gap) -> true ; Gap = 1.0e-6 ),
    % Without the rules that span parts nothing holds an award to a rebate's
    % volume, so callers that ignore them ask only whether an award exists.
    findall(S-open, ( \+ ignore_portfolio, rebate(S,_,Ppm), Ppm > 0 ), Reb0), sort(Reb0, Reb),
    ( memberchk(max_cost(Max), Options) -> true ; Max = inf ),
    S0 = inc(none, none, Max),
    rebate_search([Reb], Kind, Ps, DL-Gap, S0, inf, Bound),
    S0 = inc(Cost, Award, _),
    (   Cost == none
    ->  ( Bound == inf -> Result = infeasible ; Result = unknown(Bound) )
    ;   ( Bound == inf ; Bound >= Cost )
    ->  Result = award(optimal, Cost, Cost, Award)
    ;   Result = award(feasible, Cost, Bound, Award)
    ).

all_parts(single, Ps) :- parts(Ps).
all_parts(multi, Ps) :- findall(P, period_demand(P,_,_), L), sort(L, Ps).

rebate_search([], _, _, _, _, B, B).
rebate_search([Reb|Queue], Kind, Ps, DL-Gap, S, B0, B) :-
    (   compile(Kind, Ps, Reb, problem(Blocks,Rows,NC,Scale,Const))
    ->  cutoff(S, Scale, Const, Cut),
        optimize(Blocks, Rows, NC, [deadline(DL), cutoff(Cut), gap(Gap)], R),
        rebate_node(R, Reb, Kind, Scale, Const, NC, Blocks, S, Kids, B0, B1)
    ;   Kids = [], B1 = B0
    ),
    append(Kids, Queue, Queue1),
    rebate_search(Queue1, Kind, Ps, DL-Gap, S, B1, B).

%  Costs strictly below the best so far, or at most max_cost.
cutoff(inc(none,_,inf), _, _, inf) :- !.
cutoff(inc(none,_,Max), Scale, Const, C) :- !, C is floor(Max*Scale - Const) + 1.
cutoff(inc(Best,_,_), Scale, Const, C) :- C is ceiling(Best*Scale - Const).

rebate_node(infeasible, _, _, _, _, _, _, _, [], B, B).
rebate_node(unknown(LB), _, _, Scale, Const, _, _, _, [], B0, B) :-
    V is (LB + Const) rdiv Scale, min_bound(B0, V, B).
rebate_node(optimal(C,Sol), Reb, Kind, Scale, Const, _, Blocks, S, Kids, B0, B) :-
    rebate_done(C, C, Sol, Reb, Kind, Scale, Const, Blocks, S, Kids, B0, B).
rebate_node(feasible(C,LB,Sol), Reb, Kind, Scale, Const, _, Blocks, S, Kids, B0, B) :-
    rebate_done(C, LB, Sol, Reb, Kind, Scale, Const, Blocks, S, Kids, B0, B).

rebate_done(C, LB, Sol, Reb, Kind, Scale, Const, Blocks, S, Kids, B0, B) :-
    award_terms(Kind, Blocks, Sol, Award),
    award_total(Kind, Award, True),
    S = inc(Best, _, Max),
    (   ( Max == inf -> true ; True =< Max ), ( Best == none -> true ; True < Best )
    ->  nb_setarg(1, S, True), nb_setarg(2, S, Award)
    ;   true
    ),
    Low is (LB + Const) rdiv Scale,
    Claimed is (C + Const) rdiv Scale,
    (   True =< Claimed
    ->  Kids = [],
        ( LB < C -> min_bound(B0, Low, B) ; B = B0 )
    ;   LB < C                                    % out of time already
    ->  Kids = [], min_bound(B0, Low, B)
    ;   open_rebate(Reb, Award, S1)
    ->  B = B0,
        maplist(settle(S1, earned), Reb, Yes),
        maplist(settle(S1, no), Reb, No),
        Kids = [Yes, No]
    ;   throw(error(system_error(cost_mismatch(True, Claimed)), _))
    ).

min_bound(inf, V, V) :- !.
min_bound(A, B, V) :- V is min(A, B).

%  The open rebate whose assumed discount is worth the most.
open_rebate(Reb, Award, S) :-
    findall(V-S0, ( member(S0-open, Reb), rebate(S0, Need, _),
                    supplier_units(Award, S0, Q), Q > 0, Q < Need, V is -Q ), L),
    keysort(L, [_-S|_]).

supplier_units(Award, S, Q) :-
    findall(X, ( member(_-Ls, Award), member(S-Os, Ls), member(_-X, Os) ), Xs),
    sum_list(Xs, Q).

%% ------------------------------------------------------------------ %%
%%  From quantities back to the buyer's terms                          %%
%% ------------------------------------------------------------------ %%

award_terms(Kind, Blocks, Sol, Award) :-
    suppliers(Ss), Names =.. [s|Ss], functor(Names, _, NS),
    horizon(Kind, Ts), Pers =.. [t|Ts],
    award_terms_(Blocks, Sol, Names, NS, Pers, Award).
award_terms_([], [], _, _, _, []).
award_terms_([block(P,_,_,_,Es,_)|Bs], [P-Xs|Ss], Names, NS, Pers, [P-Ls|Out]) :-
    orders(Es, Xs, Names, NS, Pers, Os0),
    keysort(Os0, Os), group_pairs_by_key(Os, Ls),
    award_terms_(Bs, Ss, Names, NS, Pers, Out).
orders([], [], _, _, _, []).
orders([E|Es], [X|Xs], Names, NS, Pers, Os) :-
    (   X =:= 0 -> Os = Os1
    ;   arg(1, E, J), I is (J-1) mod NS + 1, U is (J-1) // NS + 1,
        arg(I, Names, S), arg(U, Pers, T),
        Os = [S-(T-X)|Os1]
    ),
    orders(Es, Xs, Names, NS, Pers, Os1).

%! award_lines(+Kind, +Award, -Lines) is det.
%  line(Part, Supplier, Period, Units, UnitPrice, Fixed), priced from the
%  facts and not from anything the optimizer computed.
award_lines(Kind, Award, Lines) :-
    findall(line(P,S,T,Q,U,F),
            ( member(P-Ls, Award), member(S-Os, Ls), member(T-Q, Os),
              unit_price(S, P, Q, U),
              ( Kind == single, fixed_cost(S, P, F0) -> F = F0 ; F = 0 ) ),
            Lines).

award_total(Kind, Award, Total) :-
    award_lines(Kind, Award, Lines),
    findall(S-V, ( member(line(_,S,_,Q,U,F), Lines), V is Q*U + F ), SV0),
    keysort(SV0, SV), group_pairs_by_key(SV, Groups),
    foldl(supplier_bill(Award), Groups, 0, T0),
    ( Kind == multi -> carrying(Award, Hold) ; Hold = 0 ),
    Total is T0 + Hold.

supplier_bill(Award, S-Vs, T0, T) :-
    sum_rationals(Vs, 0, V),
    (   rebate(S, Need, Ppm), supplier_units(Award, S, Q), Q >= Need
    ->  T is T0 + V*(1000000-Ppm) rdiv 1000000
    ;   T is T0 + V
    ).

carrying(Award, Hold) :-
    periods(Ts),
    findall(C, ( member(P-Ls, Award), holding_cost(P, H), member(T, Ts),
                 findall(Q, ( member(_-Os, Ls), member(T1-Q, Os), T1 =< T ), In),
                 findall(Q, ( period_demand(P, T1, Q), T1 =< T ), Used),
                 sum_list(In, I), sum_list(Used, U), C is H*(I-U) ), Cs),
    sum_rationals(Cs, 0, Hold).

%! award_violation(+Award, -What) is nondet.
%  Independent check of a single-period award against the facts. Any
%  solution here is a bug in the solver, and callers treat it as one.
award_violation(Award, demand(P)) :-
    demand(P, D), \+ ( memberchk(P-Ls, Award), part_units(Ls, D) ).
award_violation(Award, pair(S,P,Q)) :-
    member(P-Ls, Award), member(S-[_-Q], Ls), demand(P, D),
    \+ ( qualified(P, S), qty_bounds(S, P, D, Lo, Hi), Q >= Lo, Q =< Hi ).
award_violation(Award, count(P,N)) :-
    member(P-Ls, Award), length(Ls, N), min_count(P, A), max_count(P, Z),
    ( N < A ; N > Z ).
award_violation(Award, owed(S,P)) :-
    member(P-Ls, Award), quoted(S0, P), S = S0, must_award(S, P),
    \+ memberchk(S-_, Ls).
award_violation(Award, supplier(S,Q)) :-
    ( global_capacity(S, Cap) ; max_global_share(S, Ppm), share_units(Ppm, Cap) ),
    supplier_units(Award, S, Q), Q > Cap.
award_violation(Award, route(R,Q)) :-
    ( route_capacity(R, Cap) ; max_route_share(R, Ppm), share_units(Ppm, Cap) ),
    findall(X, ( supplier_route(S, R), supplier_units(Award, S, X) ), Xs),
    sum_list(Xs, Q), Q > Cap.

part_units(Ls, D) :-
    findall(Q, ( member(_-Os, Ls), member(_-Q, Os) ), Qs), sum_list(Qs, D).

%% ------------------------------------------------------------------ %%
%%  Numbers for people                                                 %%
%% ------------------------------------------------------------------ %%

%! money(+Money, -Value): rational in the buyer's currency unit.
money(V, X) :- ( money_scale(S) -> true ; S = 1 ), X is V rdiv S.
%! pct(+Ppm, -Percent)
pct(P, X) :- X is P rdiv 10000.

%% ------------------------------------------------------------------ %%
%%  Small things for maplist and foldl (no lambdas: see alloc.pl)      %%
%% ------------------------------------------------------------------ %%

any_or_same('*', _) :- !.
any_or_same(X, X).
add_carried(H, U-Q, C0, C) :- C is C0 + U*Q*H.
cheaper_by(Off, r(A,B,X,F), r(A,B,Y,F)) :- Y is X - Off.
common_denominator(V, L0, L) :- D is denominator(V), L is L0*D // gcd(L0,D).
common_divisor(Lcm, V, G0, G) :- N is V*Lcm, G is gcd(G0,N).
scaled_mode(K, r(L,H,P,F), m(L,H,P1,F1)) :- P1 is P*K, F1 is F*K.
settle(S, St, S-_, S-St) :- !.
settle(_, _, X, X).
