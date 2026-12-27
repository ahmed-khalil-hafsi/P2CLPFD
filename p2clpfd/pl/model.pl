:- module(model, [
       load_facts/1, patch_facts/1, clear_facts/0,
       parts/1, suppliers/1, quoted/2, qualified/2, disqualified/3,
       qty_bounds/5, unit_price/4, price_tiers/3, min_count/2, max_count/2,
       step_of/2, total_demand/1, periods/1, horizon/2,
       solve_model/2, award_lines/3, award_total/3, award_violation/2,
       cross_violation/2, supplier_units/3, share_units/2, supplier_spend/3, total_spend/2,
       group_spend/3, group_has/2, suppliers_used/2, rebate_level/4, rebate_earned/4,
       landed/4, region_of/3, must_award/2,
       bundle/3, bundle_bounds/6, offer_price/5, broken_rule/3, liftable/1, excused/2,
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
:- use_module(library(solution_sequences)).
:- use_module(block).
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
    rebate_tier/4,        % Supplier, units|spend, From, Ppm
    spend_cap/2,          % Supplier, Money
    spend_share_cap/2,    % Supplier, Ppm of the award's spend
    min_total_award/2,    % Supplier, Money: nothing, or at least this
    max_total_suppliers/1,% N
    supplier_group/2,     % Supplier, Group
    group_share_min/2,    % Group, Ppm of the award's spend
    group_share_max/2,    % Group, Ppm of the award's spend
    bundle_cost/4,        % Supplier, Bundle, Part, Money
    bundle_moq/4,         % Supplier, Bundle, Part, Units
    bundle_fixed/4,       % Supplier, Bundle, Part, Money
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
    excepted/1,           % Rule that an award may break, see broken_rule/3
    max_exceptions/1,     % N awards may break those rules
    max_exception_parts/1, % N parts may have such awards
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
        excepted/1, max_exceptions/1, max_exception_parts/1,
        rebate_tier/4, spend_cap/2, spend_share_cap/2, min_total_award/2,
        max_total_suppliers/1, supplier_group/2, group_share_min/2, group_share_max/2,
        bundle_cost/4, bundle_moq/4, bundle_fixed/4,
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
suppliers(Ss) :- findall(S, ( cost(S,_,_) ; tier(S,_,_,_) ; bundle_cost(S,_,_,_) ), L), sort(L, Ss).
quoted(S, P) :- ( alone(S, P) -> true ; bundle_cost(S,_,P,_) -> true ).
%  A price that does not depend on winning other parts.
alone(S, P) :- ( cost(S,P,_) -> true ; tier(S,P,_,_) -> true ).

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
    bounds(strict, S, P, 1, D, Lo, Hi).

%! bounds(+How, +Supplier, +Part, +Offer, +Demand, -Lo, -Hi) is det.
%  How is `strict`, or `loose` to leave out the rules that may be broken.
bounds(How, S, P, b(B), D, Lo, Hi) :- !,
    ( bundle_moq(S, B, P, M) -> true ; M = D ),
    findall(L, ( lower(R, S, P, D, L), counts(How, R) ), Ls), max_list([1,M|Ls], Lo),
    findall(H, ( upper(R, S, P, D, H), counts(How, R) ), Hs), min_list([D|Hs], Hi).
bounds(How, S, P, _, D, Lo, Hi) :-
    findall(L, ( moq(S, P, L), counts(How, moq) ; lower(R, S, P, D, L), counts(How, R) ), Ls), max_list([1|Ls], Lo),
    findall(H, ( upper(R, S, P, D, H), counts(How, R) ), Hs), min_list([D|Hs], Hi).
counts(strict, _).
counts(loose, Rule) :- \+ excepted(Rule).

lower(share_min, S, P, D, Q) :- share_min(P, S, Ppm), Q is -((-Ppm*D) div 1000000).
lower(min_award, _, P, D, Q) :- min_award(P, Ppm), Q is -((-Ppm*D) div 1000000).
lower(at_least, S, P, _, Q) :- at_least(P, S, Q).
upper(capacity, S, P, _, Q) :- capacity(S, P, Q).
upper(share_max, S, P, D, Q) :- share_max(P, S, Ppm), Q is (Ppm*D) // 1000000.

%! bundle(?Supplier, ?Name, -Parts) is nondet.
%  Prices that hold only if the supplier wins every one of these parts.
bundle(S, B, Ps) :- setof(P, C^bundle_cost(S, B, P, C), Ps).

%! bundle_bounds(+Supplier, +Bundle, +Part, +Demand, -Lo, -Hi) is det.
%  A bundle covers all of a part unless its row says how little will do.
%  The minimum order of the supplier's other quote does not apply to it.
bundle_bounds(S, B, P, D, Lo, Hi) :- bounds(strict, S, P, b(B), D, Lo, Hi).

%% ------------------------------------------------------------------ %%
%%  Exceptions                                                         %%
%% ------------------------------------------------------------------ %%

%! liftable(?Rule) is nondet.
%  Rules that can be broken for one supplier on one part. min_suppliers is
%  broken by buying a part from one supplier where two are asked for.
liftable(max_lead_time).
liftable(required_cert).
liftable(min_otif).
liftable(min_suppliers).
liftable(share_max).
liftable(min_award).
liftable(capacity).
liftable(moq).

reason_rule(lead_time(_,_), max_lead_time).
reason_rule(certification(_), required_cert).
reason_rule(otif(_,_), min_otif).

%  Qualified, but for rules that may be broken.
admitted(P, S) :- \+ ( disqualified(P, S, R), reason_rule(R, Rule), \+ excepted(Rule) ).

%  Two suppliers are asked for and one may do: then nobody getting everything
%  is the same rule, and one supplier getting everything is the exception.
may_be_sole(P) :- excepted(min_suppliers), min_count(P, 2).

%! offer_range(+Supplier, +Part, +Offer, +Demand, -Range, -Lo, -Hi) is det.
%  What may be bought, Lo to Hi, and Range = x(From,To) for what of that
%  breaks no rule. Range is 1 when no rule may be broken.
offer_range(S, P, O, D, 1, Lo, Hi) :- \+ excepted(_), !, bounds(strict, S, P, O, D, Lo, Hi).
offer_range(S, P, O, D, Range, Lo, Hi) :-
    bounds(loose, S, P, O, D, Lo, Hi),
    bounds(strict, S, P, O, D, From, To0),
    ( may_be_sole(P) -> To is min(To0, D-1) ; To = To0 ),
    ( qualified(P, S), From =< To -> Range = x(From,To) ; Range = x(1,0) ).

%  No mode has quantities both inside and outside the range.
range_modes(1, Ms, Ms) :- !.
range_modes(x(From,To), Ms0, Ms) :-
    ( From > To -> Cuts = [0-inf] ; A is From - 1, B is To + 1, Cuts = [0-A,From-To,B-inf] ),
    findall(r(L,H,P,F),
            ( member(r(L0,H0,P,F), Ms0), member(X-Y, Cuts),
              L is max(L0, X), ( Y == inf -> H = H0 ; H is min(H0, Y) ), L =< H ), Ms).

%! broken_rule(+Award, -At, -Rule) is nondet.
%  At = at(Supplier,Part,Units) breaks Rule = Name-Actual-Limit, one of those
%  that may be broken. Read off the facts, not off the optimizer.
broken_rule(Award, at(S,P,Q), Rule-Actual-Limit) :-
    member(P-Ls, Award), member(S-[O-Q], Ls), demand(P, D),
    excepted(Rule),
    broken(Rule, S, P, O, Q, D, Ls, Actual, Limit).
broken(max_lead_time, S, P, _, _, _, _, A, M) :- disqualified(P, S, lead_time(A, M)).
broken(min_otif, S, P, _, _, _, _, A, M) :- disqualified(P, S, otif(A, M)).
broken(required_cert, S, P, _, _, _, _, missing, C) :- disqualified(P, S, certification(C)).
broken(min_suppliers, _, P, _, _, _, [_], 1, 2) :- min_count(P, 2).
broken(share_max, S, P, _, Q, D, _, A, M) :- share_max(P, S, M), Q*1000000 > M*D, A is Q*1000000 rdiv D.
broken(min_award, _, P, _, Q, D, _, A, M) :- min_award(P, M), Q*1000000 < M*D, A is Q*1000000 rdiv D.
broken(capacity, S, P, _, Q, _, _, Q, C) :- capacity(S, P, C), Q > C.
broken(moq, S, P, O, Q, _, _, Q, M) :- integer(O), moq(S, P, M), Q < M.

%! excused(+Award, +Violation) is semidet.
%  A violation, see award_violation/2, of nothing but rules that may be broken.
excused(_, count(P,1)) :- may_be_sole(P).
excused(Award, pair(S,P,Q)) :-
    memberchk(P-Ls, Award), memberchk(S-[O-Q], Ls), demand(P, D),
    admitted(P, S), bounds(loose, S, P, O, D, Lo, Hi), Q >= Lo, Q =< Hi.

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

%! offer_price(+Supplier, +Part, +Offer, +Units, -Price) is semidet.
%  Offer is b(Bundle), or a period (1 when there are none) for a plain quote.
offer_price(S, P, b(B), _, Price) :- !, bundle_cost(S, B, P, Raw), landed(b(B), S, P, Raw, Price).
offer_price(S, P, _, Q, Price) :- unit_price(S, P, Q, Price).

landed(S, P, Raw, Price) :- landed(1, S, P, Raw, Price).
%  A trial discount is on the plain quote: a bundle keeps its price.
landed(Offer, S, P, Raw, Price) :-
    region_of(S, Fx, Log),
    ( noncost_adjustment(S, Adj0) -> true ; Adj0 = 0 ),
    ( integer(Offer), price_shift(S, P, Off) -> Adj is Adj0 - Off ; Adj = Adj0 ),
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
%%  Rebates                                                            %%
%% ------------------------------------------------------------------ %%

%! rebate_level(?Supplier, -Basis, -From, -Ppm) is nondet.
%  From this many units, or this much spend, the whole bill is this much less.
rebate_level(S, units, At, Ppm) :- rebate(S, At, Ppm), Ppm > 0.
rebate_level(S, Basis, At, Ppm) :- rebate_tier(S, Basis, At, Ppm), Ppm > 0.

%! rebate_earned(+Supplier, +Units, +Spend, -Ppm): the best level reached.
rebate_earned(S, U, Sp, Ppm) :-
    findall(X, ( rebate_level(S, Basis, At, X), ( Basis == units -> U >= At ; Sp >= At ) ), Xs),
    max_list([0|Xs], Ppm).

%% ------------------------------------------------------------------ %%
%%  Compiling to the optimizer's terms                                 %%
%% ------------------------------------------------------------------ %%

%! horizon(-Kind, -Periods): `single`, or `multi` when the caller asks for
%  the multi-period plan.
horizon(single, [1]).
horizon(multi, Ts) :- periods(Ts), Ts = [_|_].

%! compile(+Kind, +Parts, +Picks, -Problem) is semidet.
%
%  Picks = [pick(Supplier, Part, Offer), ...] says how a supplier who must be
%  awarded a part wins it, where they have more than one way to.
%  Problem = problem(Event, Scale, Constant, Offers): real cost in money units
%  is (event cost + Constant) / Scale. Offers names the Supplier-Offer behind
%  every entry of every block. Fails when some part has no legal award at all by its own rules.
%
%  Prices go in as spend, before rebates: that is what caps on spend count
%  and what a rebate is taken off.
compile(Kind, Parts, Picks, problem(event(Blocks, Rows, Sws, Packs, NC, Unit, MaxOn), Scale, Const, Offers)) :-
    suppliers(Ss),
    horizon(Kind, Ts),
    length(Ss, NS), length(Ts, NT),
    NC is max(1, NS*NT),
    findall(S-I, nth1(I, Ss, S), SI0), list_to_assoc(SI0, SI),
    findall(S-B, live_bundle(Kind, Parts, Picks, S, B), Live),
    maplist(raw_block(Kind, Ts, Ss, NS, Live, Picks), Parts, Raws, Consts),
    common_scale(Raws, Consts, Money),
    maplist(final_block(Money), Raws, Blocks0),
    maplist(offers_of, Raws, Offers),
    findall(D, ( rebate_level(_,_,_,Ppm), K is (1000000-Ppm) rdiv 1000000, D is denominator(K) ), Ds),
    foldl(common_multiple, Ds, 1, Unit),
    Scale is Money*Unit,
    sum_rationals(Consts, 0, C0), Const is C0*Scale,
    (   ignore_portfolio
    ->  Rows = [], Sws = [], Packs = [], MaxOn = inf, Blocks = Blocks0
    ;   J = j(SI, NS, NT, NC),
        findall(R, rule_row(J, Money, R), Rows),
        findall(W, switch(J, Money, Unit, W), Sws),
        ( max_total_suppliers(MaxOn) -> true ; MaxOn = inf ),
        packs(Live, Parts, Offers, Packs),
        foldl(even_out(Parts, Offers), Live, Blocks0, Blocks)
    ).

sum_rationals([], S, S).
sum_rationals([X|Xs], S0, S) :- S1 is S0+X, sum_rationals(Xs, S1, S).

%  A bundle that can be won: every part is being bought, and there is an offer
%  on each that the part's own rules allow.
live_bundle(single, Parts, Picks, S, B) :-
    bundle(S, B, Ps),
    (   ignore_portfolio                             % each part on its own terms
    ->  \+ ( member(P, Ps), memberchk(P, Parts), \+ bundle_part(S, B, Picks, P) )
    ;   \+ ( member(P, Ps), \+ ( memberchk(P, Parts), bundle_part(S, B, Picks, P) ) )
    ).
bundle_part(S, B, Picks, P) :-
    demand(P, D), admitted(P, S),
    ( step_of(P, Step) -> true ; Step = 0 ),
    raw_offer(S, P, D, 1, Step, [S-B], Picks, re(_,_,_,_,_-b(B))), !.

raw_block(single, _, Ss, _, Live, Picks, P, raw(P,D,NMin,NMax,Es,[],0), 0) :-
    demand(P, D),
    ( may_be_sole(P) -> NMin = 0 ; min_count(P, NMin) ), max_count(P, NMax),
    ( step_of(P, Step) -> true ; Step = 0 ),
    findall(E, ( nth1(J, Ss, S), quoted(S, P), admitted(P, S),
                 raw_offer(S, P, D, J, Step, Live, Picks, E) ), Es),
    \+ ( must_win(S, P), \+ ( nth1(J, Ss, S), member(re(J,_,_,_,_), Es) ) ).
raw_block(multi, Ts, Ss, NS, _, _, P, raw(P,D,0,1000,Es,Nested,H), Const) :-
    findall(U-Q, ( nth1(U, Ts, T), period_demand(P, T, Q) ), UQ),
    pairs_values(UQ, Qs), sum_list(Qs, D),
    ( holding_cost(P, H) -> true ; H = 0 ),
    foldl(add_carried(H), UQ, 0, Const),
    length(Ts, NT), Last is NT - 1,
    findall(U-Max, ( between(1, Last, U),
                     findall(Q, ( member(V-Q, UQ), V > U ), L), sum_list(L, Max) ), Nested),
    findall(E, ( nth1(U, Ts, T), nth1(I, Ss, S), alone(S, P), qualified(P, S),
                 J is (U-1)*NS + I,
                 period_entry(S, P, T, U, D, J, E) ), Es).

must_win(S, P) :- distinct(S, ( share_min(P, S, _) ; at_least(P, S, _) )), must_award(S, P), quoted(S, P).

%  re(Class, Period, Zero, [r(Lo,Hi,Price,Fixed), ...], Offer), rational money.
raw_offer(S, P, D, J, Step, Live, Picks, re(J,Range,Z,Ms,S-Offer)) :-
    (   alone(S, P), Offer = 1,
        offer_range(S, P, Offer, D, Range, Lo, Hi), Lo =< Hi,
        ( fixed_cost(S, P, F) -> true ; F = 0 ),
        price_tiers(S, P, Tiers)
    ;   member(S-B, Live), bundle_cost(S, B, P, C), Offer = b(B),
        offer_range(S, P, Offer, D, Range, Lo, Hi), Lo =< Hi,
        ( bundle_fixed(S, B, P, F) -> true ; F = 0 ),
        Tiers = [0-C]
    ),
    (   memberchk(pick(S,P,Pick), Picks) -> Offer = Pick, Z = nz
    ;   Z = z
    ),
    tier_modes(Tiers, Offer, S, P, Lo, Hi, F, Ms0),
    grid_modes(Step, D, Ms0, Ms1),
    range_modes(Range, Ms1, Ms),
    Ms \== [].

%! picks(+Kind, +Parts, -Picks) is nondet.
%  One way for every supplier who must win a part to win it.
picks(multi, _, []).
picks(single, Parts, Picks) :-
    findall(S-P, ( member(P, Parts), must_win(S, P) ), SP),
    maplist(pick_offer, SP, Picks).
pick_offer(S-P, pick(S,P,Offer)) :-
    ( alone(S, P), Offer = 1 ; bundle_cost(S, B, P, _), Offer = b(B) ).

period_entry(S, P, T, U, D, J, re(J,U,z,Ms,S-T)) :-
    ( moq(S, P, M) -> Lo is max(1, M) ; Lo = 1 ),
    ( period_capacity(S, P, T, C) -> Hi is min(C, D)
    ; capacity(S, P, C) -> Hi is min(C, D)
    ; Hi = D ),
    Lo =< Hi,
    price_tiers(S, P, Tiers),
    tier_modes(Tiers, T, S, P, Lo, Hi, 0, Ms),
    Ms \== [].

tier_modes([], _, _, _, _, _, _, []).
tier_modes([F-C|Ts], O, S, P, Lo, Hi, Fixed, Ms) :-
    ( Ts = [N-_|_] -> Top is min(Hi, N-1) ; Top = Hi ),
    Bot is max(Lo, F),
    (   Bot =< Top
    ->  landed(O, S, P, C, Pr),
        Ms = [r(Bot,Top,Pr,Fixed)|Ms1]
    ;   Ms = Ms1
    ),
    tier_modes(Ts, O, S, P, Lo, Hi, Fixed, Ms1).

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
    findall(V, ( member(raw(_,_,_,_,Es,_,H), Raws),
                 ( V = H ; member(re(_,_,_,Ms,_), Es), member(r(_,_,P,F), Ms), ( V = P ; V = F ) ) ), Vs0),
    append(Consts, Vs0, Vs1), sort(Vs1, Vs),
    foldl(common_denominator, Vs, 1, Lcm),
    foldl(common_divisor(Lcm), Vs, 0, Gcd),
    ( Gcd =< 1 -> Scale = Lcm ; Scale is Lcm rdiv Gcd ).

final_block(Scale, raw(P,D,A,Z,Es0,Ne,H0), block(P,D,A,Z,Es,Ne,H)) :-
    H is H0*Scale,
    maplist(final_entry(Scale), Es0, Es).
final_entry(Scale, re(J,T,Z,Ms0,_), E) :-
    maplist(scaled_mode(Scale), Ms0, Ms),
    entry(J, T, Z, Ms, E, true).
offers_of(raw(_,_,_,_,Es,_,_), Os) :- maplist(arg(5), Es, Os).

%% ---- bundles ----

%  Bundles that share a part are decided together.
packs([], _, _, []) :- !.
packs(Live, Parts, Offers, Packs) :-
    findall(Is-[bundle(Ats)],
            ( member(S-B, Live), bundle(S, B, Ps), bundle_at(Ps, S, B, Parts, Offers, Ats),
              findall(I, member(at(I,_,_), Ats), Is0), sort(Is0, Is) ),
            Sets),
    foldl(join_pack, Sets, [], Joined),
    findall(pack(Is, Bns), member(Is-Bns, Joined), Packs).

%  Rivals: the same supplier's other offers on the part.
bundle_at(Ps, S, B, Parts, Offers, Ats) :-
    findall(at(I,E,Rv),
            ( member(P, Ps), nth1(I, Parts, P), nth1(I, Offers, Os), nth1(E, Os, S-b(B)),
              findall(R, ( nth1(R, Os, S-O), O \== b(B) ), Rv) ),
            Ats).

join_pack(Is-Bns, Packs0, [Js-Cns|Rest]) :-
    partition(shares_part(Is), Packs0, Hit, Rest),
    pairs_keys_values(Hit, Iss, Bss),
    append([Is|Iss], Js0), sort(Js0, Js), append([Bns|Bss], Cns).
shares_part(Is, Js-_) :- member(I, Is), memberchk(I, Js), !.

%! even_out(+Parts, +Offers, +Bundle, +Blocks0, -Blocks) is det.
%  Only the total of a bundle matters, not how the supplier spread it over the
%  parts. Spreading it like the prices it competes with keeps one cheap part
%  from being picked alone while bounds are computed, which makes them tight.
even_out(Parts, Offers, S-B, Blocks0, Blocks) :-
    bundle(S, B, Ps),
    bundle_at(Ps, S, B, Parts, Offers, Ats),
    (   maplist(whole_part(Blocks0, Offers, S), Ats, Costs, Refs),
        sum_list(Refs, Ref), Ref > 0
    ->  sum_list(Costs, Total),
        spread_cost(Ats, Refs, Ref, Total, Total, Blocks0, Blocks)
    ;   Blocks = Blocks0
    ).
whole_part(Blocks, Offers, S, at(I,E,_), Cost, Ref) :-
    nth1(I, Blocks, block(_,D,_,_,Es,_,_)), nth1(I, Offers, Os),
    nth1(E, Es, e(_,_,_,[m(D,D,P,F)],_,_,_,_)),
    Cost is P*D + F, Cost >= 0,
    findall(V, ( nth1(K, Es, e(_,_,_,[_|_],_,_,R,Bs)), nth1(K, Os, S1-O), S1 \== S, integer(O), V is R*D + Bs ), Vs),
    ( Vs == [] -> Ref = Cost ; min_list(Vs, Ref) ),
    Ref >= 0.
spread_cost([], _, _, _, _, Bs, Bs).
spread_cost([at(I,E,_)|Ats], [R|Rs], Ref, Total, Left, Bs0, Bs) :-
    ( Ats == [] -> C = Left ; C is Total*R // Ref ),
    Left1 is Left - C,
    nth1(I, Bs0, block(Id,D,A,Z,Es0,Ne,H), Others),
    nth1(E, Es0, e(J,T,Zr,[m(D,D,_,_)],_,_,_,_), Es1),
    P is C // D, F is C mod D,
    entry(J, T, Zr, [m(D,D,P,F)], En, true),
    nth1(E, Es, En, Es1),
    nth1(I, Bs1, block(Id,D,A,Z,Es,Ne,H), Others),
    spread_cost(Ats, Rs, Ref, Total, Left1, Bs1, Bs).

%% ---- rules that span parts ----

rule_row(j(_,_,_,NC), _, row(exceptions, le, Most, [I-1], none)) :-
    max_exceptions(Most), I is 2*NC + 2.
rule_row(j(_,_,_,NC), _, row(exceptions, le, Most, [I-1], none)) :-
    max_exception_parts(Most), I is 2*NC + 3.
%  Row bounds are whole numbers: what a rule allows is rounded inward.
rule_row(J, _, row(capacity(S,U), le, Cap, Ws, Cs)) :-
    global_capacity(S, Cap), supplier_at(J, S, I), in_period(J, U, [I], Cs), ones(Cs, Ws).
rule_row(J, _, row(share(S), le, Cap, Ws, Cs)) :-
    max_global_share(S, Ppm), supplier_at(J, S, I),
    share_units(Ppm, Cap), all_periods(J, [I], Cs), ones(Cs, Ws).
rule_row(J, _, row(route(R,U), le, Cap, Ws, Cs)) :-
    route_capacity(R, Cap), route_members(J, R, Is), in_period(J, U, Is, Cs), ones(Cs, Ws).
rule_row(J, _, row(route_share(R), le, Cap, Ws, Cs)) :-
    max_route_share(R, Ppm), route_members(J, R, Is),
    share_units(Ppm, Cap), all_periods(J, Is, Cs), ones(Cs, Ws).
rule_row(J, Money, row(spend(S), le, Cap, Ws, none)) :-
    spend_cap(S, Most), supplier_at(J, S, I),
    Cap is floor(Most*Money), all_periods(J, [I], Cs), J = j(_,_,_,NC), spend_ones(Cs, NC, Ws).
rule_row(J, _, row(spend_share(S), le, 0, Ws, none)) :-
    spend_share_cap(S, Ppm), Ppm < 1000000, supplier_at(J, S, I), part_of_spend(J, [I], Ppm, Ws).
rule_row(J, _, row(group_max(Gr), le, 0, Ws, none)) :-
    group_share_max(Gr, Ppm), Ppm < 1000000, group_members(J, Gr, Is), part_of_spend(J, Is, Ppm, Ws).
rule_row(J, _, row(group_min(Gr), ge, 0, Ws, none)) :-
    group_share_min(Gr, Ppm), Ppm > 0, group_members(J, Gr, Is), part_of_spend(J, Is, Ppm, Ws).

share_units(Ppm, Cap) :- total_demand(T), Cap is (Ppm*T) // 1000000.
supplier_at(j(SI,_,_,_), S, I) :- get_assoc(S, SI, I).
route_members(j(SI,_,_,_), R, Is) :-
    findall(I, ( supplier_route(S, R), get_assoc(S, SI, I) ), Is), Is \== [].
group_members(j(SI,_,_,_), G, Is) :-
    findall(I, ( supplier_group(S, G), get_assoc(S, SI, I) ), Is).
all_periods(j(_,NS,NT,_), Is, Cs) :-
    findall(C, ( between(1, NT, U), member(I, Is), C is (U-1)*NS + I ), Cs).
in_period(j(_,NS,NT,_), U, Is, Cs) :-
    between(1, NT, U), findall(C, ( member(I, Is), C is (U-1)*NS + I ), Cs).
ones(Cs, Ws) :- findall(C-1, member(C, Cs), Ws).
spend_ones(Cs, NC, Ws) :- findall(I-1, ( member(C, Cs), I is NC + C ), Ws).

%  Their spend less this fraction of everyone's spend.
part_of_spend(J, Is, Ppm, Ws) :-
    J = j(_,_,_,NC),
    G is gcd(Ppm, 1000000), Num is Ppm // G, Den is 1000000 // G,
    all_periods(J, Is, Cs),
    findall(I-W, ( between(1, NC, C), I is NC + C,
                   ( memberchk(C, Cs) -> W is Den - Num ; W is -Num ), W =\= 0 ), Ws).

%! switch(+J, +Money, +Unit, -Switch) is nondet.
%  Suppliers whose terms or obligations depend on their total.
switch(J, Money, Unit, sw(Js, 0, Hi, Lv)) :-
    J = j(SI,_,_,_), gen_assoc(S, SI, I),
    findall(At-(Basis-Ppm), rebate_level(S, Basis, At, Ppm), Rs0), keysort(Rs0, Rs),
    ( min_total_award(S, Min), Min > 0 -> Least is ceiling(Min*Money), Off = true
    ; Least = 0, ( max_total_suppliers(_) -> Off = true ; Off = false ) ),
    ( Rs \== [] -> true ; Off == true ),
    all_periods(J, [I], Js),
    findall(lv(on,U,Sp,F),
            ( member(At-(Basis-Ppm), Rs), F is (1000000 - Ppm)*Unit // 1000000,
              ( Basis == units -> U = At, Sp = Least ; U = 0, Sp is max(Least, ceiling(At*Money)) ) ), Ups),
    ( Off == true -> Lv = [lv(off,0,0,Unit),lv(on,0,Least,Unit)|Ups] ; Lv = [lv(on,0,Least,Unit)|Ups] ),
    length(Lv, N), Hi is N - 1.

%% ------------------------------------------------------------------ %%
%%  Solving                                                            %%
%% ------------------------------------------------------------------ %%

%! solve_model(+Options, -Result) is det.
%
%  Options: kind(single|multi), parts(Ps), deadline(T), max_cost(Money),
%  any_award to stop at the first one, and near(Money) to stop at one that is
%  close to the best, as seen from Money.
%  Result = award(Status, Cost, Bound, [Part-[Supplier-[Offer-Q,...],...],...])
%         | infeasible | unknown(Bound).
%  Status is `optimal` or `feasible`; Cost and Bound are rational money.
%  Offer is b(Bundle), or the period (1 when there are none).
solve_model(Options, Result) :-
    ( memberchk(kind(Kind), Options) -> true ; Kind = single ),
    ( memberchk(parts(Ps), Options) -> true ; all_parts(Kind, Ps) ),
    ( memberchk(deadline(DL), Options) -> true ; DL = inf ),
    ( memberchk(any_award, Options) -> Gap = inf ; memberchk(near(A), Options) -> Gap = near(A) ; model_gap(Gap) -> true ; Gap = 1.0e-6 ),
    ( memberchk(max_cost(Max), Options) -> true ; Max = inf ),
    S = inc(none, none, Max, inf),
    forall(picks(Kind, Ps, Picks), solve_picks(Kind, Ps, Picks, DL, Gap, S)),
    S = inc(Cost, Award, _, Bound),
    (   Cost == none
    ->  ( Bound == inf -> Result = infeasible ; Result = unknown(Bound) )
    ;   ( Bound == inf ; Bound >= Cost )
    ->  Result = award(optimal, Cost, Cost, Award)
    ;   Result = award(feasible, Cost, Bound, Award)
    ).

all_parts(single, Ps) :- parts(Ps).
all_parts(multi, Ps) :- findall(P, period_demand(P,_,_), L), sort(L, Ps).

solve_picks(Kind, Ps, Picks, DL, Gap0, S) :-
    (   \+ ( Gap0 == inf, arg(1, S, C0), C0 \== none ),
        compile(Kind, Ps, Picks, problem(Event, Scale, Const, Offers))
    ->  cutoff(S, Scale, Const, Cut),
        ( Gap0 = near(A0) -> A is floor(A0*Scale - Const), Gap = near(A) ; Gap = Gap0 ),
        optimize(Event, [deadline(DL), cutoff(Cut), gap(Gap)], R),
        note_result(R, Kind, Scale, Const, Offers, S)
    ;   true
    ).

%  Costs strictly below the best so far, or at most max_cost.
cutoff(inc(none,_,inf,_), _, _, inf) :- !.
cutoff(inc(none,_,Max,_), Scale, Const, C) :- !, C is floor(Max*Scale - Const) + 1.
cutoff(inc(Best,_,_,_), Scale, Const, C) :- C is ceiling(Best*Scale - Const).

%  Every award is priced again from the facts. A difference is a bug here.
note_result(infeasible, _, _, _, _, _).
note_result(unknown(LB), _, Scale, Const, _, S) :- note_bound(LB, Scale, Const, S).
note_result(optimal(C,Sol), Kind, Scale, Const, Offers, S) :- note_award(C, Sol, Kind, Scale, Const, Offers, S).
note_result(feasible(C,LB,Sol), Kind, Scale, Const, Offers, S) :-
    note_bound(LB, Scale, Const, S), note_award(C, Sol, Kind, Scale, Const, Offers, S).

note_bound(LB, Scale, Const, S) :-
    V is (LB + Const) rdiv Scale, arg(4, S, B0),
    ( B0 \== inf, B0 =< V -> true ; nb_setarg(4, S, V) ).
note_award(C, Sol, Kind, Scale, Const, Offers, S) :-
    award_terms(Offers, Sol, Award),
    award_total(Kind, Award, True),
    Claimed is (C + Const) rdiv Scale,
    (   True =:= Claimed ; ignore_portfolio, True =< Claimed ), !,
    nb_setarg(1, S, True), nb_setarg(2, S, Award).
note_award(C, _, _, Scale, Const, _, _) :-
    Claimed is (C + Const) rdiv Scale,
    throw(error(system_error(cost_mismatch(Claimed)), _)).

%  Everything one supplier bills, and what it is all together, before rebates.
supplier_spend(Award, S, V) :- award_lines(single, Award, Ls), line_spend(Ls, S, V).
total_spend(Award, V) :- award_lines(single, Award, Ls), line_spend(Ls, _, V).
line_spend(Lines, S, V) :-
    findall(X, ( member(line(_,S0,_,Q,U,F), Lines), \+ S0 \= S, X is Q*U + F ), Xs), sum_rationals(Xs, 0, V).
group_has(G, S) :- supplier_group(S, G).
group_spend(Award, G, V) :-
    findall(X, ( supplier_group(S, G), supplier_spend(Award, S, X) ), Xs), sum_rationals(Xs, 0, V).
suppliers_used(Award, N) :-
    findall(S, ( member(_-Ls, Award), member(S-_, Ls) ), L), sort(L, Ss), length(Ss, N).

supplier_units(Award, S, Q) :-
    findall(X, ( member(_-Ls, Award), member(S-Os, Ls), member(_-X, Os) ), Xs),
    sum_list(Xs, Q).

%% ------------------------------------------------------------------ %%
%%  From quantities back to the buyer's terms                          %%
%% ------------------------------------------------------------------ %%

award_terms([], [], []).
award_terms([Os|Oss], [P-Xs|Ss], [P-Ls|Out]) :-
    orders(Os, Xs, L0), keysort(L0, L), group_pairs_by_key(L, Ls),
    award_terms(Oss, Ss, Out).
orders([], [], []).
orders([S-O|Os], [X|Xs], L) :-
    ( X =:= 0 -> L = L1 ; L = [S-(O-X)|L1] ),
    orders(Os, Xs, L1).

%! award_lines(+Kind, +Award, -Lines) is det.
%  line(Part, Supplier, Offer, Units, UnitPrice, Fixed), priced from the
%  facts and not from anything the optimizer computed.
award_lines(Kind, Award, Lines) :-
    findall(line(P,S,O,Q,U,F),
            ( member(P-Ls, Award), member(S-Os, Ls), member(O-Q, Os),
              offer_price(S, P, O, Q, U),
              ( Kind == single, offer_fixed(S, P, O, F0) -> F = F0 ; F = 0 ) ),
            Lines).
offer_fixed(S, P, b(B), F) :- !, bundle_fixed(S, B, P, F).
offer_fixed(S, P, _, F) :- fixed_cost(S, P, F).

award_total(Kind, Award, Total) :-
    award_lines(Kind, Award, Lines),
    findall(S-V, ( member(line(_,S,_,Q,U,F), Lines), V is Q*U + F ), SV0),
    keysort(SV0, SV), group_pairs_by_key(SV, Groups),
    foldl(supplier_bill(Award), Groups, 0, T0),
    ( Kind == multi -> carrying(Award, Hold) ; Hold = 0 ),
    Total is T0 + Hold.

supplier_bill(Award, S-Vs, T0, T) :-
    sum_rationals(Vs, 0, V),
    (   rebate_level(S, _, _, _)
    ->  supplier_units(Award, S, Q), rebate_earned(S, Q, V, Ppm),
        T is T0 + V*(1000000-Ppm) rdiv 1000000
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
%  solution here is a bug in the solver, and callers treat it as one. It
%  knows nothing of exceptions: see ops.pl for how those are checked.
award_violation(Award, demand(P)) :-
    demand(P, D), \+ ( memberchk(P-Ls, Award), part_units(Ls, D) ).
award_violation(Award, pair(S,P,Q)) :-
    member(P-Ls, Award), member(S-[O-Q|More], Ls), demand(P, D),
    \+ ( More == [], qualified(P, S), offer_bounds(S, P, O, D, Lo, Hi), Q >= Lo, Q =< Hi ).
award_violation(Award, count(P,N)) :-
    member(P-Ls, Award), length(Ls, N), min_count(P, A), max_count(P, Z),
    ( N < A ; N > Z ).
award_violation(Award, owed(S,P)) :-
    member(P-Ls, Award), must_win(S, P), \+ memberchk(S-_, Ls).
award_violation(Award, V) :- cross_violation(Award, V).

offer_bounds(S, P, b(B), D, Lo, Hi) :- !, bundle_bounds(S, B, P, D, Lo, Hi).
offer_bounds(S, P, _, D, Lo, Hi) :- qty_bounds(S, P, D, Lo, Hi).

%! cross_violation(+Award, -What) is nondet.
%  The same for the rules that span parts.
cross_violation(Award, supplier(S,Q)) :-
    ( global_capacity(S, Cap) ; max_global_share(S, Ppm), share_units(Ppm, Cap) ),
    supplier_units(Award, S, Q), Q > Cap.
cross_violation(Award, route(R,Q)) :-
    ( route_capacity(R, Cap) ; max_route_share(R, Ppm), share_units(Ppm, Cap) ),
    findall(X, ( supplier_route(S, R), supplier_units(Award, S, X) ), Xs),
    sum_list(Xs, Q), Q > Cap.
cross_violation(Award, spend(S,V)) :-
    spend_cap(S, Cap), supplier_spend(Award, S, V), V > Cap.
cross_violation(Award, spend_share(S)) :-
    once(spend_share_cap(_, _)), total_spend(Award, T),
    spend_share_cap(S, Ppm), supplier_spend(Award, S, V), V*1000000 > Ppm*T.
cross_violation(Award, group_share(G)) :-
    once(( group_share_min(_, _) ; group_share_max(_, _) )), total_spend(Award, T),
    ( group_share_max(G, Ppm), group_spend(Award, G, V), V*1000000 > Ppm*T
    ; group_share_min(G, Ppm), group_spend(Award, G, V), V*1000000 < Ppm*T ).
cross_violation(Award, small_total(S,V)) :-
    min_total_award(S, Min), supplier_spend(Award, S, V), V > 0, V < Min.
cross_violation(Award, suppliers(N)) :-
    max_total_suppliers(Max), suppliers_used(Award, N), N > Max.
cross_violation(Award, bundle(S,B)) :-
    member(_-Ls, Award), member(S-[b(B)-_], Ls),
    bundle(S, B, Ps), member(P1, Ps),
    \+ ( memberchk(P1-Ls1, Award), memberchk(S-[b(B)-_], Ls1) ).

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
common_denominator(V, L0, L) :- D is denominator(V), L is L0*D // gcd(L0,D).
common_divisor(Lcm, V, G0, G) :- N is V*Lcm, G is gcd(G0,N).
scaled_mode(K, r(L,H,P,F), m(L,H,P1,F1)) :- P1 is P*K, F1 is F*K.
common_multiple(D, L0, L) :- L is L0*D // gcd(L0,D).
