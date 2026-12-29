:- module(ops, [handle/2]).

/** <module> What a caller can ask

handle(+Request, -Response), both dicts. A request may carry `patch`, a list
of edits to the loaded facts. Every request runs inside snapshot/1, so a
what-if can never change what the next request sees.
*/

:- use_module(library(lists)).
:- use_module(library(apply)).
:- use_module(library(pairs)).
:- use_module(library(assoc)).
:- use_module(library(dicts)).
:- use_module(library(solution_sequences)).
:- use_module(model).

%! handle(+Request, -Response) is det.
handle(Req, Res) :-
    (   Req.op == load
    ->  load_facts(Req.facts),
        Res = _{ok:true}
    ;   snapshot(run(Req, Res))
    ).

run(Req, Res) :-
    ( get_dict(patch, Req, Es) -> patch_facts(Es) ; Es = [] ),
    nb_setval(edits, Es),
    ( get_dict(time_limit, Req, L) -> true ; L = 30 ),
    get_time(T0), DL is T0 + L,
    op(Req.op, Req, DL, Res0),
    get_time(T1), Sec is T1 - T0,
    Res = Res0.put(seconds, Sec).

%% ------------------------------------------------------------------ %%
%%  solve / scenarios / plan                                           %%
%% ------------------------------------------------------------------ %%

op(solve, Req, DL, Res) :-
    max_cost(Req, Opts),
    solve_checked([deadline(DL)|Opts], R),
    result_json(R, Res).
op(scenarios, Req, _, _{results:Rs}) :-
    ( get_dict(time_limit, Req, L) -> true ; L = 30 ),
    maplist(scenario(L), Req.scenarios, Rs).
op(plan, _, DL, Res) :-
    (   periods([_|_])
    ->  solve_model([kind(multi), deadline(DL)], R),
        plan_json(R, Res0)
    ;   Res0 = _{status:no_periods}
    ),
    findall(N, unapplied(N), Ns0), sort(Ns0, Ns),
    Res = Res0.put(rules_not_applied, Ns).
op(levers, Req, DL, Res) :- levers(Req, DL, Res).
op(why, Req, DL, Res) :- why(Req, DL, Res).
op(targets, Req, DL, Res) :- targets(Req, DL, Res).
op(diagnose, _, DL, Res) :- diagnose(DL, Res).
op(exceptions, Req, DL, Res) :- exceptions(Req, DL, Res).
op(why_not, _, DL, Res) :- why_not(DL, Res).
op(validate, _, _, Res) :- validate(Res).
op(rules, _, _, Res) :- rules(Res).
op(trace, Req, DL, Res) :- trace(Req, DL, Res).

max_cost(Req, Opts) :-
    ( get_dict(max_cost, Req, M) -> Opts = [max_cost(M)] ; Opts = [] ).

scenario(L, Sc, Res) :-
    get_time(T), DL is T + L,
    snapshot(( patch_facts(Sc.patch), solve_checked([deadline(DL)], R),
               result_json(R, Res0) )),
    Res = Res0.put(name, Sc.name).

%  Every award is re-checked against the facts before anyone sees it.
solve_checked(Opts, R) :-
    solve_model(Opts, R),
    (   R = award(_,_,_,Award), \+ memberchk(parts(_), Opts), \+ model:ignore_portfolio,
        award_violation(Award, V)
    ->  throw(error(system_error(illegal_award(V)), _))
    ;   true
    ).

%  Proven impossible, or out of time before anything was found.
none_status(infeasible, infeasible).
none_status(unknown(_), unknown).

result_json(infeasible, _{status:infeasible}).
result_json(unknown(B), _{status:unknown, bound:J}) :- mnum(B, J).
result_json(award(St,C,B,Award), Res) :-
    award_lines(single, Award, Lines),
    findall(_{part:P, suppliers:Rows},
            ( member(P-_, Award),
              findall(Row,
                      ( member(line(P,S,O,Q,U,F), Lines),
                        V is Q*U, mnum(U,UJ), mnum(V,VJ), mnum(F,FJ),
                        Row0 = _{supplier:S, qty:Q, unit_cost:UJ, subtotal:VJ, fixed_cost:FJ},
                        ( O = b(Name) -> put_dict(bundle, Row0, Name, Row) ; Row = Row0 ) ),
                      Rows) ),
            As),
    findall(_{supplier:S, basis:Basis, volume:Q, spend:VJ, threshold:TJ, pct:PJ, saving:SJ},
            ( distinct(S, rebate_level(S,_,_,_)),
              supplier_units(Award,S,Q), supplier_spend(Award,S,V), rebate_earned(S,Q,V,Ppm), Ppm > 0,
              once(rebate_level(S,Basis,T,Ppm)),
              ( Basis == units -> TJ = T ; mnum(T,TJ) ),
              Sav is V*Ppm rdiv 1000000, mnum(V,VJ), mnum(Sav,SJ), pct(Ppm,P0), num(P0,PJ) ),
            Rb),
    mnum(C, CJ), mnum(B, BJ),
    Res = _{status:St, tco:CJ, bound:BJ, allocations:As, rebates:Rb}.

plan_json(infeasible, _{status:infeasible}).
plan_json(unknown(B), _{status:unknown, bound:J}) :- mnum(B, J).
plan_json(award(St,C,B,Award), _{status:St, tco:CJ, bound:BJ, plan:Rows}) :-
    periods(Ts), mnum(C, CJ), mnum(B, BJ),
    findall(_{part:P, period:T, demand:D, suppliers:Ss, end_inventory:Inv},
            ( member(T, Ts), member(P-Ls, Award),
              ( model:period_demand(P,T,D) -> true ; D = 0 ),
              findall(_{supplier:S, qty:Q, unit_cost:UJ},
                      ( member(S-Os, Ls), member(T-Q, Os), unit_price(S,P,Q,U), mnum(U,UJ) ), Ss),
              findall(Q, ( member(_-Os,Ls), member(T1-Q,Os), T1 =< T ), In),
              findall(Q, ( model:period_demand(P,T1,Q), T1 =< T ), Out),
              sum_list(In, I), sum_list(Out, O), Inv is I-O ),
            Rows).

unapplied(fixed_cost) :- once(( model:fixed_cost(_,_,F), F > 0 )).
unapplied(share_min) :- once(( model:share_min(_,_,F), F > 0 )).
unapplied(share_max) :- once(( model:share_max(_,_,F), F < 1000000 )).
unapplied(min_award_pct) :- once(( model:min_award(_,F), F > 0 )).
unapplied(supplier_count) :- once(( model:min_suppliers(_,N), N > 1 ; model:dual_source(_) ; model:max_suppliers(_,_) )).
unapplied(share_increment) :- once(step_of(_, _)).
unapplied(bundle) :- once(model:bundle_cost(_,_,_,_)).

%% ------------------------------------------------------------------ %%
%%  levers: what each binding rule costs                               %%
%% ------------------------------------------------------------------ %%

levers(Req, DL, Res) :-
    get_time(T0),
    solve_checked([deadline(DL)], R),
    get_time(T1), Sec is T1 - T0,
    result_json(R, Sol0), Sol = Sol0.put(seconds, Sec),
    (   R = award(St, Cost, _, Award)
    ->  ( get_dict(step, Req, Step) -> true ; Step = auto ),
        findall(B, binding(Award, B), Bs),
        portfolio_free(Cost, DL, Free),
        maplist(classify, Bs, Keyed), keysort(Keyed, Sorted), pairs_values(Sorted, Bs1),
        price_levers(Bs1, Step, Cost, Award, Free, DL, Ls, 0, Skipped),
        maplist(binding_json, Bs, BJ),
        findall(S-J, ( member(lever(B,New,C1,S), Ls), lever_json(B,New,C1,S,J) ), Ps),
        sort(1, @>=, Ps, Ps1), pairs_values(Ps1, LJ),
        mnum(Cost, CJ),
        Res = _{status:St, tco:CJ, solution:Sol, binding_constraints:BJ,
                negotiation_levers:LJ, not_priced:Skipped}
    ;   Res = _{status:(Sol.status), solution:Sol, binding_constraints:[], negotiation_levers:[], not_priced:0}
    ).

%  Portfolio rules first: there are few, and they are worth the most.
classify(B, K-B) :- ( B = b(_,_,P,_,_), P == null -> K = 0 ; K = 1 ).

%  Do the rules that span parts cost anything at all? If not, a rule on one
%  part can be priced by re-solving that part alone.
portfolio_free(Cost, DL, Free) :-
    (   \+ rebate_level(_,_,_,_), \+ model:bundle_cost(_,_,_,_),
        snapshot(( patch_facts([[add,ignore_portfolio]]),
                   solve_model([deadline(DL)], award(optimal, C, _, _)) )),
        C =:= Cost
    ->  Free = true ; Free = false ).

%! binding(+Award, -b(Rule, Supplier, Part, Used, Limit)) is nondet.
%  Rules the award is pressed against. Percent limits are in ppm.
binding(A, b(capacity,S,P,Q,C)) :-
    member(P-Ls, A), member(S-[_-Q], Ls), model:capacity(S,P,C), Q =:= C.
binding(A, b(share_max,S,P,Q,M)) :-
    member(P-Ls, A), member(S-[_-Q], Ls), model:share_max(P,S,M), M < 1000000,
    model:demand(P,D), Q =:= (M*D) // 1000000.
binding(A, b(share_min,S,P,Q,M)) :-
    member(P-Ls, A), member(S-[_-Q], Ls), model:share_min(P,S,M), M > 0,
    model:demand(P,D), Q =:= -((-M*D) div 1000000).
binding(A, b(moq,S,P,Q,M)) :-
    member(P-Ls, A), member(S-[_-Q], Ls), model:moq(S,P,M), M > 1, Q =:= M.
binding(A, b(min_award,null,P,Q,M)) :-
    member(P-Ls, A), model:min_award(P,M), M > 0, model:demand(P,D), D > 0,
    Q is -((-M*D) div 1000000), Q < D, once(( member(_-[_-X], Ls), X =:= Q )).
binding(A, b(min_suppliers,null,P,N,N)) :-
    member(P-Ls, A), min_count(P,N), N > 1, length(Ls,N).
binding(A, b(max_suppliers,null,P,N,N)) :-
    member(P-Ls, A), model:max_suppliers(P,N), length(Ls,N).
binding(A, b(global_capacity,S,null,Q,C)) :-
    model:global_capacity(S,C), supplier_units(A,S,Q), Q > 0, Q =:= C.
binding(A, b(max_global_share,S,null,Q,M)) :-
    model:max_global_share(S,M), M < 1000000, supplier_units(A,S,Q), Q > 0,
    share_units(M,C), Q =:= C.
binding(A, b(route_capacity,R,null,Q,C)) :-
    model:route_capacity(R,C), route_units(A,R,Q), Q > 0, Q =:= C.
binding(A, b(max_route_share,R,null,Q,M)) :-
    model:max_route_share(R,M), M < 1000000, route_units(A,R,Q), Q > 0,
    share_units(M,C), Q =:= C.

%  Spend comes in jumps, so a limit on it counts as pressed from 90% on.
binding(A, b(spend_cap,S,null,V,M)) :-
    model:spend_cap(S,M), supplier_spend(A,S,V), V > 0, 10*V >= 9*M.
binding(A, b(spend_share_cap,S,null,X,M)) :-
    once(model:spend_share_cap(_,_)), total_spend(A,T), T > 0,
    model:spend_share_cap(S,M), M < 1000000, supplier_spend(A,S,V), X is V*1000000 rdiv T, X > 0, 10*X >= 9*M.
binding(A, b(group_share_max,G,null,X,M)) :-
    model:group_share_max(G,M), M < 1000000, group_part(A,G,X), X > 0, 10*X >= 9*M.
binding(A, b(group_share_min,G,null,X,M)) :-
    model:group_share_min(G,M), M > 0, group_part(A,G,X), 10*X =< 11*M.
binding(A, b(min_total_award,S,null,V,M)) :-
    model:min_total_award(S,M), supplier_spend(A,S,V), V > 0, 10*V =< 11*M.
binding(A, b(max_total_suppliers,null,null,N,N)) :-
    model:max_total_suppliers(N), suppliers_used(A,N).

group_part(A, G, X) :- total_spend(A,T), T > 0, group_spend(A,G,V), X is V*1000000 rdiv T.
route_units(A, R, Q) :-
    findall(X, ( model:supplier_route(S,R), supplier_units(A,S,X) ), Xs), sum_list(Xs, Q).

price_levers([], _, _, _, _, _, [], N, N).
price_levers([B|Bs], Step, Cost, A, Free, DL, Out, N0, N) :-
    (   relax(B, Step, New, Es)
    ->  (   get_time(T), T < DL
        ->  relaxed_cost(B, Es, Cost, A, Free, DL, C1),
            S is Cost - C1,
            Out = [lever(B,New,C1,S)|Out1], N1 = N0
        ;   Out = Out1, N1 is N0+1
        )
    ;   Out = Out1, N1 = N0
    ),
    price_levers(Bs, Step, Cost, A, Free, DL, Out1, N1, N).

relaxed_cost(b(_,_,P,_,_), Es, Cost, A, true, DL, C1) :-
    P \== null,
    memberchk(P-Ls, A),
    award_total(single, [P-Ls], Old),
    snapshot(( patch_facts(Es),
               solve_model([parts([P]), deadline(DL)], award(optimal, New, _, [P-Ls1])),
               selectchk(P-_, A, P-Ls1, A1),
               \+ cross_violation(A1, _) )), !,
    C1 is Cost - Old + New.
relaxed_cost(_, Es, Cost, _, _, DL, C1) :-
    snapshot(( patch_facts(Es), solve_checked([deadline(DL), max_cost(Cost)], R) )),
    ( R = award(_, C, _, _) -> C1 = C ; C1 = Cost ).

%  One step looser. `auto` moves a quantity by a tenth and a share by five
%  points: a change worth negotiating, not one unit.
relax(b(capacity,S,P,_,C), St, N, [[set,capacity,S,P,N]]) :- up(C,St,N).
relax(b(global_capacity,S,_,_,C), St, N, [[set,global_capacity,S,N]]) :- up(C,St,N).
relax(b(route_capacity,R,_,_,C), St, N, [[set,route_capacity,R,N]]) :- up(C,St,N).
relax(b(moq,S,P,_,C), St, N, [[set,moq,S,P,N]]) :- down(C,St,N).
relax(b(share_max,S,P,_,M), St, N, [[set,share_max,P,S,N]]) :- points(St,D), N is min(1000000,M+D).
relax(b(share_min,S,P,_,M), St, N, [[set,share_min,P,S,N]]) :- points(St,D), N is max(0,M-D).
relax(b(min_award,_,P,_,M), St, N, [[set,min_award,P,N]]) :- points(St,D), N is max(0,M-D).
relax(b(max_global_share,S,_,_,M), St, N, [[set,max_global_share,S,N]]) :- points(St,D), N is min(1000000,M+D).
relax(b(max_route_share,R,_,_,M), St, N, [[set,max_route_share,R,N]]) :- points(St,D), N is min(1000000,M+D).
relax(b(min_suppliers,_,P,_,C), _, N, [[del,dual_source,P],[set,min_suppliers,P,N]]) :- N is C-1.
relax(b(max_suppliers,_,P,_,C), _, N, [[set,max_suppliers,P,N]]) :- N is C+1.

relax(b(spend_cap,S,_,_,M), St, N, [[set,spend_cap,S,N]]) :- ( St == auto -> N is M*11 rdiv 10 ; N is M*101 rdiv 100 ).
relax(b(min_total_award,S,_,_,M), St, N, [[set,min_total_award,S,N]]) :- ( St == auto -> N is M*9 rdiv 10 ; N is M*99 rdiv 100 ).
relax(b(spend_share_cap,S,_,_,M), St, N, [[set,spend_share_cap,S,N]]) :- points(St,D), N is min(1000000,M+D).
relax(b(group_share_max,G,_,_,M), St, N, [[set,group_share_max,G,N]]) :- points(St,D), N is min(1000000,M+D).
relax(b(group_share_min,G,_,_,M), St, N, [[set,group_share_min,G,N]]) :- points(St,D), N is max(0,M-D).
relax(b(max_total_suppliers,_,_,_,C), _, N, [[set,max_total_suppliers,N]]) :- N is C+1.

up(C, auto, N) :- !, N is C + max(1, C // 10).
up(C, St, N) :- N is C + St.
down(C, auto, N) :- !, N is C - max(1, C // 10).
down(C, St, N) :- N is max(0, C - St).
points(auto, 50000) :- !.
points(_, 10000).

share_rule(R) :- memberchk(R, [share_min,share_max,min_award,max_global_share,max_route_share]), !.
share_rule(R) :- spend_share_rule(R).
spend_share_rule(R) :- memberchk(R, [spend_share_cap,group_share_max,group_share_min]).
money_rule(R) :- memberchk(R, [spend_cap,min_total_award]).
limit_json(R, V, J) :-
    ( share_rule(R) -> pct(V,X), num(X,J) ; money_rule(R) -> mnum(V,J) ; J = V ).

rule_json(R, Who, P, J) :-
    (   memberchk(R, [route_capacity,max_route_share])
    ->  J = _{constraint:R, supplier:null, part:null, route:Who}
    ;   memberchk(R, [group_share_max,group_share_min])
    ->  J = _{constraint:R, supplier:null, part:null, group:Who}
    ;   J = _{constraint:R, supplier:Who, part:P}
    ).
binding_json(b(R,S,P,U,L), J) :-
    rule_json(R,S,P,J0), limit_json(R,L,LJ),
    ( ( spend_share_rule(R) ; money_rule(R) ) -> limit_json(R,U,UJ) ; UJ = U ),
    J = J0.put(_{used:UJ, limit:LJ}).
lever_json(b(R,S,P,_,L), New, C1, Sv, J) :-
    rule_json(R,S,P,J0), limit_json(R,New,NJ), limit_json(R,L,LJ), mnum(C1,CJ), mnum(Sv,SJ),
    J = J0.put(_{limit:LJ, relaxed_limit:NJ, new_tco:CJ, savings:SJ}).

%% ------------------------------------------------------------------ %%
%%  why: a supplier's position on a part                               %%
%% ------------------------------------------------------------------ %%

why(Req, DL, Res) :-
    S = Req.supplier, P = Req.part,
    findall(X, disqualified(P,S,X), Ds),
    (   \+ quoted(S,P)
    ->  Res = _{status:no_quote}
    ;   Ds \== []
    ->  maplist(reason_text, Ds, Ts), Res = _{status:disqualified, reasons:Ts}
    ;   model:demand(P,D), qty_bounds(S,P,D,Lo,Hi),
        (   Lo > Hi
        ->  Res = _{status:own_rules, min_qty:Lo, max_qty:Hi}
        ;   solve_checked([deadline(DL)], R),
            (   R = award(_, Cost, _, Award)
            ->  pair_units(Award, P, S, Q),
                mnum(Cost, CJ),
                Base = _{status:ok, tco:CJ, awarded:Q, demand:D, min_qty:Lo, max_qty:Hi},
                want(Req, D, Q, Lo, Hi, Want),
                forced(S, P, Want, Cost, Base, DL, Res1),
                ( Q =:= 0 -> portfolio_free(Cost, DL, Free),
                    win_price(S, P, Cost, Award, Free, DL, W), Res = Res1.put(W)
                ; Res = Res1 )
            ;   none_status(R, St), Res = _{status:St}
            )
        )
    ).

pair_units(Award, P, S, Q) :-
    ( memberchk(P-Ls, Award), memberchk(S-Os, Ls) -> pairs_values(Os, L), sum_list(L, Q) ; Q = 0 ).

want(Req, _, _, _, _, W) :- get_dict(qty, Req, W), !.
want(Req, D, _, _, _, W) :- get_dict(share, Req, Ppm), !, W is -((-Ppm*D) div 1000000).
want(_, D, Q, Lo, Hi, W) :- ( Q =:= 0 -> W = Lo ; W is min(Hi, Q + max(1, D // 10)) ).

%  What it costs to give the supplier at least Want.
forced(_, _, Want, _, Base, _, Res) :-
    ( Want > Base.max_qty ; Want =< Base.awarded ), !,
    Res = Base.put(_{asked:Want}).
forced(S, P, Want, Cost, Base, DL, Res) :-
    snapshot(( patch_facts([[set,at_least,P,S,Want]]),
               solve_checked([deadline(DL)], R),
               ( R = award(_, C, _, A)
               -> pair_units(A, P, S, Q), X is C - Cost, mnum(X, XJ), mnum(C, CJ),
                  Res = Base.put(_{asked:Want, forced_qty:Q, forced_tco:CJ, extra_cost:XJ})
               ;  Res = Base.put(_{asked:Want, impossible:true}) ) )).

%% ---- the price at which a losing quote starts to win ----

%! win_price(+S, +P, +Cost, +Award, +Free, +DL, -Dict) is det.
%
%  The landed price at which this supplier starts to win volume. `exact` is
%  false if time ran out: they win at that price, but a higher one may do, as
%  long as it is below `winning_quote_below`. When not even that is known, all
%  there is to say is `undecided`.
%
%  Where rules or rebates look at spend, a price that loses can win again when
%  it is raised, because the supplier then bills enough. The search takes the
%  first loss above a price that wins as the end.
win_price(S, P, Cost, Award, Free, DL, W) :-
    quote(S, P, Cost, Award, Free, DL, Q0),
    win_prices(DL, [Q0], [Q]),
    quote_json(Q, W).

%  quote(q(Supplier, Part, Goal, Options, Least, All, Near), State)
%
%  Goal   what today's award costs
%  Least  the smallest award they accept
%  All    the discount that leaves a quote of 0
%  Near   the step in which discounts are looked at
%
%  State = new
%        | at(Bad, Next, Step)     no award pays at Bad; Next is worth a try
%        | in(Bad, Off-Award)      nor there, but Award does at Off
%        | won(Off, Award)         they start to win at Off, with this award. If
%                                  Off leaves a quote of 0 it is `none`: no
%                                  price wins
%        | never                   no award can use them
%
%  When the rules across parts cost nothing (Free), the part can be priced
%  alone, which is faster. That answer stands only if the award behind it
%  keeps those rules too: they may bind once this supplier wins.
quote(S, P, Cost, Award, Free, DL, quote(Q, State)) :-
    model:demand(P,D), qty_bounds(S,P,D,Lo,_),
    region_of(S, Fx, _),
    price_tiers(S, P, [_-Raw|_]),
    All is Raw*Fx rdiv 1000000,
    fine(All, 1 rdiv 100, Near),
    Q = q(S, P, Cost, [], Lo, All, Near),
    (   Free == true,
        snapshot(( patch_facts([[add,ignore_portfolio]]),
                   solve_model([deadline(DL), parts([P])], award(_, Goal, _, _)),
                   win_prices(DL, [quote(q(S, P, Goal, [parts([P])], Lo, All, Near), new)], [quote(_, St)]) )),
        alone_stands(St, P, Award)
    ->  State = St
    ;   State = new ).
alone_stands(won(_, [_-Ls]), P, Award) :-
    selectchk(P-_, Award, P-Ls, Mixed), \+ cross_violation(Mixed, _).

%  How fine discounts are looked at: a cent, and less for a cheap part.
fine(All, Near0, Near) :-
    (   All < 2000*Near0, Near0 > 1 rdiv 1000000
    ->  Near1 is Near0 rdiv 10, fine(All, Near1, Near)
    ;   Near = Near0 ).

undecided(new).
undecided(at(_,_,_)).

quote_json(quote(q(S,P,_,_,Lo,_,_), State), W) :-
    (   State == never -> W = _{}
    ;   undecided(State) -> W = _{undecided:true}
    ;   ( State = won(Off, _) -> Exact = true ; State = in(Bad, Off-_), Exact = false ),
        region_of(S, Fx, _), price_tiers(S, P, [_-Raw|_]),
        unit_price(S, P, Lo, Now),
        Win is Now - Off,
        Cut is Off*1000000 rdiv Fx,
        Quote is Raw - Cut,
        mnum(Now, NJ), mnum(Win, WJ), mnum(Quote, QJ), mnum(Raw, RJ), mnum(Cut, OJ),
        W0 = _{landed_price:NJ, winning_landed_price:WJ, quoted_price:RJ,
               winning_quote:QJ, price_gap:OJ, exact:Exact},
        (   Exact == true -> W = W0
        ;   Most is Raw - max(0, Bad)*1000000 rdiv Fx, mnum(Most, MJ), W = W0.put(winning_quote_below, MJ) )
    ).

%! win_prices(+DL, +Quotes0, -Quotes) is det.
%  Everyone gets a quick look first, then a longer one at what is still open.
%  One hard quote must not use up the time of all the others.
win_prices(DL, Qs0, Qs) :- win_prices(0.05, DL, Qs0, Qs).
win_prices(Look, DL, Qs0, Qs) :-
    looks(Look, DL, Qs0, Qs1),
    get_time(T),
    (   ( T >= DL ; \+ ( member(quote(_, St), Qs1), open_state(St) ) ) -> Qs = Qs1
    ;   Look1 is Look*4, win_prices(Look1, DL, Qs1, Qs) ).
%  Quotes do not depend on each other, so each core takes the next one. The
%  what-if of this request is not in the shared facts: snapshot/1 hides it
%  from other threads, so each makes its own.
looks(Look, DL, Qs0, Qs) :-
    current_prolog_flag(cpu_count, Cores), length(Qs0, Len), N is min(Len, min(4, Cores)),
    (   N < 2
    ->  maplist(look(Look, DL), Qs0, Qs)
    ;   nb_getval(edits, Es),
        findall(I-Q, nth1(I, Qs0, Q), Jobs),
        setup_call_cleanup(
            ( message_queue_create(In), message_queue_create(Out) ),
            setup_call_cleanup(
                findall(T, ( between(1, N, _), thread_create(looker(In, Out, Es, Look, DL), T) ), Ts),
                ( forall(member(J, Jobs), thread_send_message(In, J)),
                  findall(R, ( member(_, Jobs), thread_get_message(Out, R) ), Rs) ),
                ( forall(member(_, Ts), thread_send_message(In, done)), maplist(thread_join, Ts, _) )),
            ( message_queue_destroy(In), message_queue_destroy(Out) )),
        forall(member(failed(E), Rs), throw(E)),
        keysort(Rs, Rs1), pairs_values(Rs1, Qs) ).

%  Every job gets an answer, also when it fails, or the others would wait.
looker(In, Out, Es, Look, DL) :-
    snapshot(( patch_facts(Es), look_on(In, Out, Look, DL) )).
look_on(In, Out, Look, DL) :-
    thread_get_message(In, Job),
    (   Job = I-Q0
    ->  (   catch(look(Look, DL, Q0, Q), E, true)
        ->  ( var(E) -> R = I-Q ; R = failed(E) )
        ;   R = failed(error(system_error(look_failed), _)) ),
        thread_send_message(Out, R),
        look_on(In, Out, Look, DL)
    ;   true ).

open_state(new).
open_state(at(_,_,_)).
open_state(in(_,_)).

look(Look, DL, quote(Q, St0), quote(Q, St)) :-
    (   open_state(St0)
    ->  look(St0, l(Q, Look, DL), St1), arg(7, Q, Near), settled(Near, St1, St)
    ;   St = St0 ).

%! settled(+Near, +State0, -State) is det.
%  Nothing is left between the two, also if time ran out before anyone looked.
%  At a discount of 0 there never was: at today's price they tie.
settled(Near, in(Bad, Good-A), won(Good, A)) :-
    ( Good =< 0 ; one_below(Near, Good, Under), Under =< Bad ), !.
settled(_, St, St).
one_below(Near, Good, Under) :- Under is (ceiling(Good / Near) - 1)*Near.

look(St0, L, St) :-
    L = l(_, _, DL), get_time(T),
    (   T < DL, move(St0, L, St1, Go)
    ->  ( Go == go -> look(St1, L, St) ; St = St1 )
    ;   St = St0 ).

%! move(+State0, +Look, -State, -Go) is semidet.
%  One step nearer. Go is `stop` when this look was too short to get further.
move(new, L, St, Go) :-
    L = l(q(S,P,Goal,Opts,Lo,All,Near), Look, DL),
    until(Look, DL, Soon),
    snapshot(( patch_facts([[set,at_least,P,S,Lo]]),
               solve_model([deadline(Soon), near(Goal)|Opts], R0) )),
    First is -Near,
    (   R0 = award(_, _, _, A0), needed(A0, S, P, Goal, Off0), Off0 =< All
    ->  Go = go,
        ( legal_at(L, Off0, A0) -> St = in(First, Off0-A0) ; Step is max(Near, All rdiv 200), St = at(First, Off0, Step) )
    ;   % No award can use them at today's price, or the one found would not
        % pay even if they gave the part away. Another one might.
        try_at(L, All, R),
        (   R = wins(A) -> won_at(L, First, All, A, Off), St = in(First, Off-A), Go = go
        ;   R == loses, R0 == infeasible -> St = never, Go = stop
        ;   R == loses -> Step is All rdiv 16, St = at(First, Step, Step), Go = go
        ;   St = new, Go = stop ) ).
move(at(Bad, Next, Step), L, St, Go) :-
    % The award that pays there breaks a limit there. Look for the nearest
    % discount where one keeps them.
    L = l(q(_,_,_,_,_,All,_), _, _),
    Off is min(All, Next), Step1 is Step*4, Next1 is Off + Step,
    try_at(L, Off, R),
    (   R = wins(A) -> won_at(L, Bad, Off, A, Good), St = in(Bad, Good-A), Go = go
    ;   R == loses -> ( Off >= All -> St = won(All, none), Go = stop ; St = at(Off, Next1, Step1), Go = go )
    ;   Off >= All -> St = new, Go = stop
    ;   St = at(Bad, Next1, Step1), Go = go ).
%  Whether an award is the first to win is asked one step below what it needs.
%  There every award that ties is clearly too dear, which is far quicker to
%  prove than a tie. When that gains little, ask half way, but not below a
%  discount that this look was too short for.
move(in(Bad, Good-A), L, St, stop) :-
    close_in(Bad, Bad, Good-A, L, St).

close_in(Bad, Dim, Good-A, L, St) :-
    L = l(q(_,_,_,_,_,_,Near), _, _),
    one_below(Near, Good, Under),
    (   settled(Near, in(Bad, Good-A), won(_, _)) -> St = won(Good, A)
    ;   Under =< Dim -> St = in(Bad, Good-A)
    ;   try_at(L, Under, R),
        (   R == loses -> St = won(Good, A)
        ;   R == unknown -> raise(Bad, Good-A, L, St)
        ;   R = wins(A1), won_at(L, Bad, Under, A1, Good1),
            (   4*(Good - Good1) >= Good - Dim -> close_in(Bad, Dim, Good1-A1, L, St)
            ;   between(Dim, Good1, L, Mid)
            ->  try_at(L, Mid, R1),
                (   R1 == loses -> close_in(Mid, Mid, Good1-A1, L, St)
                ;   R1 == unknown -> close_in(Bad, Mid, Good1-A1, L, St)
                ;   R1 = wins(A2), won_at(L, Bad, Mid, A2, Good2), close_in(Bad, Dim, Good2-A2, L, St) )
            ;   close_in(Bad, Dim, Good1-A1, L, St) ) ) ).

%  Just below the best award is too hard for this look. Rule out what it can.
raise(Bad, Good-A, L, St) :-
    (   between(Bad, Good, L, Mid)
    ->  try_at(L, Mid, R),
        (   R == loses -> raise(Mid, Good-A, L, St)
        ;   R = wins(A1) -> won_at(L, Bad, Mid, A1, Good1), raise(Bad, Good1-A1, L, St)
        ;   St = in(Bad, Good-A) )
    ;   St = in(Bad, Good-A) ).

between(Bad, Good, L, Mid) :-
    L = l(q(_,_,_,_,_,_,Near), _, _),
    Mid is round((Bad + Good) / (2*Near))*Near, Mid > Bad, Mid < Good.

%  The award pays at Off and keeps the limits there. The smallest discount
%  where both are still true: limits on shares of spend move with the price,
%  so it may be more than what the award needs.
won_at(L, Bad, Off, A, Good) :-
    L = l(q(S,P,Goal,_,_,_,Near), _, _),
    (   needed(A, S, P, Goal, Off1), Off1 < Off
    ->  (   legal_at(L, Off1, A) -> Good = Off1
        ;   Low is max(Off1, Bad), legal_from(L, A, Near, Low, Off, Good) )
    ;   Good = Off ).
legal_from(L, A, Near, Bad, Good0, Good) :-
    Mid is ceiling((Bad + Good0) / (2*Near))*Near,
    (   ( Good0 - Bad =< Near ; Mid >= Good0 ) -> Good = Good0
    ;   legal_at(L, Mid, A) -> legal_from(L, A, Near, Bad, Mid, Good)
    ;   legal_from(L, A, Near, Mid, Good0, Good) ).

%! try_at(+Look, +Off, -Result) is det.
%  Result = wins(Award), cheaper than today's | loses, proven | unknown.
try_at(l(q(S,P,Goal,Opts,Lo,_,_), Look, DL), Off, R) :-
    until(Look, DL, Soon),
    Below is Goal - 1 rdiv 1000000000,
    snapshot(( patch_facts([[set,price_shift,S,P,Off], [set,at_least,P,S,Lo]]),
               solve_model([deadline(Soon), max_cost(Below), near(Goal)|Opts], R0) )),
    (   R0 = award(_, _, _, A) -> R = wins(A)
    ;   R0 == infeasible -> R = loses
    ;   R = unknown ).
until(Look, DL, Soon) :- get_time(T), Soon is min(DL, T + Look).

%  A lower price changes shares of spend, so an award can keep the rules at
%  one discount and break them at another.
legal_at(l(q(S,P,_,Opts,_,_,_), _, _), Off, A) :-
    (   Opts \== [] -> true
    ;   snapshot(( patch_facts([[set,price_shift,S,P,Off]]), \+ cross_violation(A, _) )) ).

%! needed(+Award, +S, +P, +Goal, -Off) is semidet.
%  The smallest discount at which this award costs no more than Goal. A lower
%  price also lowers the supplier's spend, which can lose a rebate level, so
%  the cost is priced again at each step until it really gets there.
needed(A, S, P, Goal, Off) :-
    memberchk(P-Ls, A), memberchk(S-Os, Ls),
    findall(Q, ( member(O-Q, Os), integer(O) ), Qs), sum_list(Qs, Units), Units > 0,
    reach(20, A, S, P, Units, Goal, 0, Off).

reach(N, A, S, P, Units, Goal, Off0, Off) :-
    snapshot(( patch_facts([[set,price_shift,S,P,Off0]]),
               award_total(single, A, C),
               supplier_units(A, S, Q), supplier_spend(A, S, V),
               ( rebate_level(S,_,_,_), rebate_earned(S, Q, V, Ppm) -> true ; Ppm = 0 ) )),
    (   C =< Goal
    ->  Off = Off0
    ;   N > 0, N1 is N-1,
        Off1 is Off0 + (C - Goal)*1000000 rdiv (Units*(1000000-Ppm)),
        reach(N1, A, S, P, Units, Goal, Off1, Off)
    ).

%% ------------------------------------------------------------------ %%
%%  targets: what every losing quote would have to become              %%
%% ------------------------------------------------------------------ %%

targets(Req, DL, Res) :-
    ( get_dict(limit, Req, Max) -> true ; Max = 25 ),
    solve_checked([deadline(DL)], R),
    (   R = award(_, Cost, _, Award)
    ->  portfolio_free(Cost, DL, Free),
        findall(K-(S-P),
                ( member(P-Ls, Award), ( cost_pair(S, P) ), qualified(P,S),
                  \+ memberchk(S-_, Ls), model:demand(P,D),
                  ( get_dict(part, Req, P1) -> P == P1 ; true ),
                  ( get_dict(supplier, Req, S1) -> S == S1 ; true ),
                  qty_bounds(S,P,D,Lo,Hi), Lo =< Hi,
                  once(unit_price(S,P,Hi,U)), K is -(U*D) ),
                L0),
        keysort(L0, L), pairs_values(L, Pairs),
        maplist(target_quote(Cost, Award, Free, DL), Pairs, Qs0),
        win_prices(DL, Qs0, Qs),
        findall(W, ( member(Q, Qs), target_row(Q, W) ), Rows0),
        findall(x, ( member(quote(_,St), Qs), undecided(St) ), Us), length(Us, Skipped),
        sort(gap_pct, @=<, Rows0, Rows1),
        ( length(Rows1, N), N > Max -> length(Rows, Max), append(Rows, _, Rows1) ; Rows = Rows1 ),
        mnum(Cost, CJ),
        Res = _{status:ok, tco:CJ, targets:Rows, not_priced:Skipped}
    ;   none_status(R, St), Res = _{status:St, targets:[], not_priced:0}
    ).

cost_pair(S, P) :- distinct(S, ( model:cost(S,P,_) ; model:tier(S,P,_,_) ; model:bundle_cost(S,_,P,_) )).

target_quote(Cost, Award, Free, DL, S-P, Q) :- quote(S, P, Cost, Award, Free, DL, Q).
target_row(Q, Row) :-
    Q = quote(q(S,P,_,_,_,_,_), _), quote_json(Q, W), get_dict(winning_quote, W, _), gap_pct(W, G),
    Row = W.put(_{supplier:S, part:P, gap_pct:G}).

gap_pct(W, G) :-
    get_dict(price_gap, W, A0), get_dict(quoted_price, W, B0), unq(A0, A), unq(B0, B),
    ( B =:= 0 -> G = 0 ; G is round(float(A)*10000/float(B))/100.0 ).
unq(J, V) :- ( is_dict(J) -> get_dict('$q', J, [N,D]), V is N rdiv D ; V = J ).

%% ------------------------------------------------------------------ %%
%%  diagnose: why there is no award, and what would fix it             %%
%% ------------------------------------------------------------------ %%

%! diagnose(+DL, -Res)
%  Parts that fail on their own rules are explained part by part, with any
%  rule on the whole event that would free all of them at once. If every
%  part works alone, the conflict is in the rules that span parts. A rule
%  is a fix if removing just that rule makes an award possible; then find
%  how little it has to move, and across parts also what the award then
%  costs. Loosening a rule on one part can free the volume a rule across
%  parts is short of, so those are tried as well.
diagnose(DL, Res) :-
    nb_setval(gave_up, false),
    snapshot(( patch_facts([[add,ignore_portfolio]]),
        blocked(DL, Bad),
        length(Bad, NB),
        ( NB > 5 -> length(Show, 5), append(Show, _, Bad) ; Show = Bad ),
        findall(_{part:P, demand:D, max_supply:Sup, max_share_pct:ShJ, fixes:Fs},
                ( member(P, Show), model:demand(P,D), max_supply(P,Sup),
                  Sh is Sup*100 rdiv max(1,D), num(Sh,ShJ),
                  fixes(P, [parts([P]),deadline(DL)], DL, Fs) ),
                Blocked) )),
    (   Bad \== []
    ->  fixes(null, [deadline(DL)], DL, Whole),
        all_tried(DL, All),
        Res0 = _{status:parts_blocked, blocked_parts:NB, parts:Blocked, fixes_for_all:Whole, complete:All},
        (   across_too(Bad, DL)
        ->  snapshot(( freed(Bad, Es), patch_facts(Es), fixes(null, [deadline(DL)], DL, Ks) )),
            findall(K, ( member(K0, Ks), without_cost(K0, K) ), Then),
            Res = Res0.put(across_parts_too, Then)
        ;   Res = Res0 )
    ;   slice(DL, 4, T1), solvable([deadline(T1)])     % leave time to try the fixes
    ->  Res = _{status:feasible}
    ;   fixes(null, [deadline(DL)], DL, Fs0),
        fixes(any, [deadline(DL)], DL, Fs1),
        append(Fs0, Fs1, Fs),
        all_tried(DL, All),
        Res = _{status:portfolio_blocked, fixes:Fs, complete:All}
    ).

all_tried(DL, All) :-
    get_time(T), nb_getval(gave_up, Short),
    ( T < DL, Short == false -> All = true ; All = false ).

solvable(Opts) :- solve_model([any_award|Opts], award(_,_,_,_)).

%  The same, with a twentieth of the time left. Close to the limit that works
%  the question is hardest, and one such try must not use up all the others'
%  time. Without an answer the change counts as not enough, which is safe,
%  and the list of fixes is reported as incomplete.
probe(Opts, DL) :-
    get_time(T), T1 is T + (DL - T) / 20,
    solve_model([deadline(T1),any_award|Opts], R),
    ( R = unknown(_) -> nb_setval(gave_up, true) ; true ),
    R = award(_,_,_,_).

%  The parts that their own rules make impossible.
blocked(DL, Bad) :-
    parts(Ps),
    findall(P, ( member(P, Ps), \+ solvable([parts([P]),deadline(DL)]) ), Bad).

%  The limits across parts fail as well, even if the blocked parts were
%  excused from every rule of their own. Without this, someone could make
%  every exception those parts need and still have no award.
across_too(Bad, DL) :-
    freed(Bad, Es),
    snapshot(( patch_facts([[add,ignore_portfolio]|Es]), solvable([deadline(DL)]) )),
    snapshot(( patch_facts(Es), solve_model([deadline(DL)], infeasible) )).

freed(Bad, Es) :-
    findall(E, ( member(P, Bad), own_rule(P, E) ), Es).

own_rule(P, [del,capacity,'*',P,'*']).
own_rule(P, [del,moq,'*',P,'*']).
own_rule(P, [del,share_max,P,'*','*']).
own_rule(P, [del,share_min,P,'*','*']).
own_rule(P, [del,min_suppliers,P,'*']).
own_rule(P, [del,dual_source,P]).
own_rule(P, [del,max_suppliers,P,'*']).
own_rule(P, [del,share_increment,P,'*']).
own_rule(P, [del,max_lead_time,P,'*']).
own_rule(P, [del,min_award,P,'*']).
own_rule(P, [del,required_cert,P,'*']).

%  With those parts excused the total is too low to quote.
without_cost(J0, J) :- ( del_dict(tco, J0, _, J) -> true ; J = J0 ).

%  Only the reason, for a what-if that has no award.
why_not(DL, Res) :-
    snapshot(( patch_facts([[add,ignore_portfolio]]), blocked(DL, Bad) )),
    ( Bad \== [], \+ across_too(Bad, DL) -> Across = false ; Across = true ),
    Res = _{parts:Bad, across_parts:Across}.

max_supply(P, Sup) :-
    model:demand(P,D),
    findall(H, ( cost_pair(S,P), qualified(P,S), qty_bounds(S,P,D,L,H), L =< H ), Hs),
    sum_list(Hs, Sup).

fixes(P, Opts, DL, Fs) :-
    findall(J, ( removable(P, Rule, Who, On, Lim, Es, Move),
                 get_time(T), T < DL,
                 snapshot(( patch_facts(Es), probe(Opts, DL) )),
                 least_move(Move, Opts, DL, New),
                 fix_cost(P, Es, Move, New, Opts, Tco),
                 rule_json(Rule, Who, On, J0),
                 ( Lim == null -> LJ = null ; limit_json(Rule, Lim, LJ) ),
                 ( New == null -> NJ = null ; limit_json(Rule, New, NJ) ),
                 J = J0.put(_{limit:LJ, enough:NJ}).put(Tco) ), Fs).

%  Only an award for the whole event has a cost worth quoting.
fix_cost(P, Es0, Move, New, Opts, Tco) :-
    (   memberchk(P, [null,any]),
        ( New == null -> Es = Es0 ; Move = move(_,_,Fact), moved(Fact, New, Es) ),
        memberchk(deadline(DL), Opts), get_time(T), T1 is T + (DL - T) / 5,
        snapshot(( patch_facts(Es), solve_model([deadline(T1)|Opts], award(_,C,_,_)) ))
    ->  mnum(C, CJ), Tco = _{tco:CJ}
    ;   Tco = _{}
    ).

%  The edits that set a rule to a new limit. A lead time on every part is one
%  decision, so it moves as one; parts that allow more already keep it.
moved([max_lead_time], V, Es) :- !,
    findall([set,max_lead_time,P,V], ( model:max_lead_time(P,X), X < V ), Es).
moved([spend_share_cap], V, Es) :- !,
    findall([set,spend_share_cap,S,V], ( model:spend_share_cap(S,X), X < V ), Es).
moved(Fact, V, [E]) :- append([set|Fact], [V], E).

%  removable(Part, Rule, Who, Part, Limit, EditsThatRemoveIt, Move)
%  Move = move(From, To, Fact) with the new value as Fact's last argument.
removable(any, Rule, Who, On, Lim, Es, Move) :-
    !, parts(Ps), member(P, Ps),
    removable(P, Rule, Who, On, Lim, Es, Move), Rule \== min_otif.
removable(P, capacity, S, P, C, [[del,capacity,S,P,'*']], move(C,D,[capacity,S,P])) :-
    P \== null, model:capacity(S,P,C), quoted(S,P), model:demand(P,D), C < D.
removable(P, moq, S, P, M, [[del,moq,S,P,'*']], move(M,0,[moq,S,P])) :-
    P \== null, model:moq(S,P,M), quoted(S,P), M > 1.
removable(P, share_max, S, P, M, [[del,share_max,P,S,'*']], move(M,1000000,[share_max,P,S])) :-
    P \== null, model:share_max(P,S,M), M < 1000000.
removable(P, share_min, S, P, M, [[del,share_min,P,S,'*']], move(M,0,[share_min,P,S])) :-
    P \== null, model:share_min(P,S,M), M > 0.
removable(P, min_suppliers, null, P, N, [[del,min_suppliers,P,'*'],[del,dual_source,P]], none) :-
    P \== null, min_count(P,N), N > 1.
removable(P, max_suppliers, null, P, N, [[del,max_suppliers,P,'*']], none) :-
    P \== null, model:max_suppliers(P,N).
removable(P, share_increment, null, P, X, [[del,share_increment,P,'*'],[del,default_increment,'*']], none) :-
    P \== null, step_of(P,X).
removable(P, max_lead_time, null, P, X, [[del,max_lead_time,P,'*']], Move) :-
    P \== null, model:max_lead_time(P,X), slowest(P, X, Move, [max_lead_time,P]).
removable(P, min_award, null, P, M, [[del,min_award,P,'*']], move(M,0,[min_award,P])) :-
    P \== null, model:min_award(P,M), M > 0.
removable(P, required_cert, null, P, C, [[del,required_cert,P,C]], none) :-
    P \== null, model:required_cert(P,C).
removable(P, min_otif, null, null, X, [[del,min_otif,'*']], none) :-
    P \== null, model:min_otif(X).
removable(null, max_lead_time, null, null, X, [[del,max_lead_time,'*','*']], Move) :-
    findall(D, model:max_lead_time(_,D), Ds), Ds = [_,_|_], min_list(Ds, X),
    slowest(_, X, Move, [max_lead_time]).
removable(null, min_otif, null, null, X, [[del,min_otif,'*']], none) :-
    model:min_otif(X).
removable(null, global_capacity, S, null, C, [[del,global_capacity,S,'*']], move(C,T,[global_capacity,S])) :-
    model:global_capacity(S,C), total_demand(T), C < T.
removable(null, max_global_share, S, null, C, [[del,max_global_share,S,'*']], move(C,1000000,[max_global_share,S])) :-
    model:max_global_share(S,C), C < 1000000.
removable(null, route_capacity, R, null, C, [[del,route_capacity,R,'*']], move(C,T,[route_capacity,R])) :-
    model:route_capacity(R,C), total_demand(T), C < T.
removable(null, max_route_share, R, null, C, [[del,max_route_share,R,'*']], move(C,1000000,[max_route_share,R])) :-
    model:max_route_share(R,C), C < 1000000.

removable(null, spend_share_cap, null, null, X, [[del,spend_share_cap,'*','*']], move(X,1000000,[spend_share_cap])) :-
    findall(C, model:spend_share_cap(_,C), Cs), Cs = [_,_|_], min_list(Cs, X), X < 1000000.
removable(null, spend_share_cap, S, null, C, [[del,spend_share_cap,S,'*']], move(C,1000000,[spend_share_cap,S])) :-
    model:spend_share_cap(S,C), C < 1000000.
removable(null, spend_cap, S, null, C, [[del,spend_cap,S,'*']], move(C,M,[spend_cap,S])) :-
    model:spend_cap(S,C), most_spend(S, M), C < M.
removable(null, min_total_award, S, null, C, [[del,min_total_award,S,'*']], move(C,0,[min_total_award,S])) :-
    model:min_total_award(S,C), C > 0.
removable(null, group_share_max, G, null, C, [[del,group_share_max,G,'*']], move(C,1000000,[group_share_max,G])) :-
    model:group_share_max(G,C), C < 1000000.
removable(null, group_share_min, G, null, C, [[del,group_share_min,G,'*']], move(C,0,[group_share_min,G])) :-
    model:group_share_min(G,C), C > 0.
removable(null, max_total_suppliers, null, null, C, [[del,max_total_suppliers,'*']], move(C,N,[max_total_suppliers])) :-
    model:max_total_suppliers(C), suppliers(Ss), length(Ss, N), C < N.

%  What a supplier would bill for all they quoted, at their highest prices.
most_spend(S, M) :-
    findall(V, ( model:demand(P,D), findall(X, quoted_price(S,P,X), Xs), Xs \== [], max_list(Xs, X1),
                 findall(F, ( model:fixed_cost(S,P,F) ; model:bundle_fixed(S,_,P,F) ), Fs), max_list([0|Fs], F1),
                 V is D*X1 + F1 ), Vs),
    model:sum_rationals(Vs, 0, M).
quoted_price(S, P, X) :- price_tiers(S,P,Ts), member(_-C, Ts), landed(S,P,C,X).
quoted_price(S, P, X) :- model:bundle_cost(S,B,P,_), offer_price(S,P,b(B),1,X).

%  A lead time limit need not go past the slowest quote. A supplier who gave
%  no lead time stays out at any limit, so then the rule itself has to go.
slowest(P, X, Move, Fact) :-
    findall(L, ( model:lead_time(S,P,L), quoted(S,P) ), Ls),
    (   \+ ( ( nonvar(P) -> true ; parts(Ps), member(P,Ps) ), cost_pair(S1,P), \+ model:lead_time(S1,P,_) ),
        Ls = [_|_], max_list(Ls, M), M > X
    ->  Move = move(X,M,Fact)
    ;   Move = none ).

%  Smallest change that works, by bisection. Percentages move in tenths of
%  a point: nobody negotiates finer than that.
least_move(none, _, _, null).
least_move(move(From, To, Fact), Opts, DL, New) :-
    Fact = [N|_],
    ( share_rule(N) -> G = 1000 ; money_rule(N) -> money_step(From, To, G) ; G = 1 ),
    Bad is floor(From / G), Good is ceiling(To / G),
    bisect(40, Bad, Good, G, Fact, Opts, DL, X),
    New is X*G.
%  Money moves in whole currency units, or finer when it is a matter of cents.
money_step(From, To, G) :-
    ( model:money_scale(U) -> true ; U = 1 ), G is min(U, max(1, floor(abs(To - From) / 1000))).
bisect(0, _, Good, _, _, _, _, Good) :- !.
bisect(_, Bad, Good, _, _, _, _, Good) :- abs(Good-Bad) =< 1, !.
bisect(_, _, Good, _, _, _, DL, Good) :- get_time(T), T >= DL, !.
bisect(I, Bad, Good, G, Fact, Opts, DL, X) :-
    Mid is (Bad+Good) // 2, V is Mid*G, I1 is I-1,
    moved(Fact, V, Es),
    get_time(T0),
    (   snapshot(( patch_facts(Es), probe(Opts, DL) ))
    ->  bisect(I1, Bad, Mid, G, Fact, Opts, DL, X)
    ;   get_time(T1), T1 - T0 > 1
    ->  I2 is min(I1, 2), bisect(I2, Mid, Good, G, Fact, Opts, DL, X)   % hard from here on
    ;   bisect(I1, Mid, Good, G, Fact, Opts, DL, X)
    ).

%% ------------------------------------------------------------------ %%
%%  exceptions: the cheapest places to break a rule                    %%
%% ------------------------------------------------------------------ %%

%! exceptions(+Req, +DL, -Res) is det.
%
%  One exception is one supplier's award on one part that breaks at least one
%  of the rules in Req.rules. With Req.per = part, parts with such an award are
%  counted instead. The optimizer counts them like any other limit
%  across parts, so the award for a number of exceptions is the cheapest there
%  is, not the best of some that were tried.
%
%  First without any, then with no limit on them, which shows the most they
%  could save. If none is no award at all, find the fewest that allow one.
%  Then allow more: as many as Req.counts lists, or 1, 2, 4, 8 more.
exceptions(Req, DL, Res) :-
    findall([add,excepted,R], ( member(R, Req.rules), liftable(R) ), Lifted),
    ( get_dict(per, Req, part) -> Per = part ; Per = award ),
    Lift = Per-Lifted,
    slice(DL, 4, D1), solve_checked([deadline(D1)], Strict),
    slice(DL, 3, D2), with_exceptions(Lift, any, [deadline(D2)], Free, Most),
    ( Strict = award(_,_,_,_) -> First = [pt(0,Strict,[])] ; First = [] ),
    (   Free \= award(_,_,_,_)
    ->  none_status(Free, St), Points = First, Fewest = null,
        ( St == infeasible -> All = true ; All = false )
    ;   St = ok, how_many(Per, Most, N),
        fewest(Strict, N, Lift, DL, K, All),
        ( All == true -> Fewest = K ; Fewest = null ),
        ( get_dict(counts, Req, Cs0) -> sort(Cs0, Cs) ; findall(C, ( member(X, [0,1,2,4,8]), C is K + X ), Cs) ),
        findall(C, ( member(C, Cs), C >= K, C > 0, C < N ), Ks),
        next_points(Ks, pt(null,Free,Most), First, Lift, DL, Next),
        append(First, Next, Points)
    ),
    findall(J, ( member(Pt, Points), point_json(Per, Pt, J) ), Js),
    findall(P, ( memberchk([add,excepted,min_suppliers], Lifted), parts(Ps), member(P, Ps), min_count(P, C), C > 2 ), Left),
    Res = _{status:St, fewest:Fewest, options:Js, complete:All, not_covered:Left}.

%  The N-th part of the time that is left.
slice(DL, N, T) :- get_time(Now), T is Now + (DL - Now) / N.

%! with_exceptions(+Lift, +Most, +Options, -Result, -Made) is det.
%  Made = [at(Supplier,Part,Units)-[Rule-Actual-Limit, ...], ...].
with_exceptions(Per-Lift, Most, Opts, R, Made) :-
    (   Most == any -> Es = Lift
    ;   Per == part -> Es = [[add,max_exception_parts,Most]|Lift]
    ;   Es = [[add,max_exceptions,Most]|Lift] ),
    snapshot(( patch_facts(Es), solve_model(Opts, R),
               ( R = award(_,_,_,Award) -> made(Award, Per, Most, Made) ; Made = [] ) )).

%  Checked against the facts, like every other award.
made(Award, Per, Most, Made) :-
    findall(At-B, broken_rule(Award, At, B), Bs),
    keysort(Bs, Bs1), group_pairs_by_key(Bs1, Made),
    how_many(Per, Made, N),
    (   ( award_violation(Award, V), \+ excused(Award, V)
        ; Most \== any, N > Most, V = exceptions(N) )
    ->  throw(error(system_error(illegal_award(V)), _))
    ;   true
    ).

how_many(award, Made, N) :- length(Made, N).
how_many(part, Made, N) :- findall(P, member(at(_,P,_)-_, Made), Ps0), sort(Ps0, Ps), length(Ps, N).

%! fewest(+Strict, +Enough, +Lift, +DL, -K, -Sure) is det.
%  The fewest exceptions that allow an award: 0, or between one for every part
%  that is impossible by itself and Enough, by bisection. Without an answer in
%  time a number counts as too few, and K is not surely the fewest.
fewest(award(_,_,_,_), _, _, _, 0, true) :- !.
fewest(Strict, Enough, Lift, DL, K, Sure) :-
    snapshot(( patch_facts([[add,ignore_portfolio]]), slice(DL, 4, D), blocked(D, Bad) )),
    get_time(T), length(Bad, NB),
    ( T < D -> Low is max(1, min(NB, Enough)) ; Low = 1 ),
    ( Strict == infeasible -> Sure0 = true ; Sure0 = false ),
    fewest_between(Low, Enough, Lift, DL, Sure0, K, Sure).
fewest_between(K, K, _, _, Sure, K, Sure) :- !.
fewest_between(Low, High, Lift, DL, Sure0, K, Sure) :-
    Mid is (Low + High) // 2,
    slice(DL, 6, D),
    with_exceptions(Lift, Mid, [any_award,deadline(D)], R, Made),
    (   R = award(_,_,_,_)
    ->  Lift = Per-_, how_many(Per, Made, High1), fewest_between(Low, High1, Lift, DL, Sure0, K, Sure)
    ;   ( R == infeasible -> Sure1 = Sure0 ; Sure1 = false ),
        Low1 is Mid + 1, fewest_between(Low1, High, Lift, DL, Sure1, K, Sure)
    ).

%! next_points(+Counts, +Free, +Before, +Lift, +DL, -Points) is det.
%  pt(Allowed, Result, Made): the cheapest award with that many exceptions
%  allowed, left out if fewer do as well. Free is the one with no limit.
next_points(Ks, Free, Before, Lift, DL, Points) :-
    Free = pt(_,award(_,Least,_,_),_),
    (   last(Before, pt(_,award(_,Last,_,_),_)), Last =< Least
    ->  Points = []
    ;   ( Ks == [] ; past(DL) )
    ->  Points = [Free]
    ;   Ks = [K|Ks1], slice(DL, 3, D),
        with_exceptions(Lift, K, [deadline(D)], R, Made),
        (   R = award(_,Cost,_,_), \+ ( last(Before, pt(_,award(_,Prev,_,_),_)), Prev =< Cost )
        ->  Points = [pt(K,R,Made)|More], next_points(Ks1, Free, [pt(K,R,Made)], Lift, DL, More)
        ;   next_points(Ks1, Free, Before, Lift, DL, Points)
        )
    ).
past(DL) :- get_time(T), T >= DL.

point_json(Per, pt(Allowed,R,Made), J) :-
    result_json(R, J0),
    findall(_{supplier:S, part:P, qty:Q, breaks:Bs},
            ( member(at(S,P,Q)-Rs, Made), findall(B, ( member(X, Rs), broken_json(X, B) ), Bs) ), Es),
    how_many(Per, Made, N),
    J = J0.put(_{exceptions:N, allowed:Allowed, awards_that_break_a_rule:Es}).
broken_json(Rule-Actual-Limit, _{constraint:Rule, actual:A, limit:L}) :-
    ( Rule == min_otif -> ( Actual == unknown -> A = null ; pct(Actual, A0), num(A0, A) ), pct(Limit, L0), num(L0, L)
    ; Actual == unknown -> A = null, L = Limit
    ; limit_json(Rule, Limit, L), ( share_rule(Rule) -> limit_json(Rule, Actual, A) ; Rule == required_cert -> A = null ; A = Actual )
    ).

%% ------------------------------------------------------------------ %%
%%  validate                                                           %%
%% ------------------------------------------------------------------ %%

validate(_{status:Status, issue_count:N, issues:Js}) :-
    findall(J, ( issue(Kind, Sev, F-A), format(string(M), F, A),
                 J = _{kind:Kind, severity:Sev, message:M} ), Js),
    length(Js, N),
    (   member(J, Js), J.severity == error -> Status = error
    ;   member(J, Js), J.severity == warning -> Status = warning
    ;   Status = ok ).

issue(no_demand, error, 'Nothing to buy: no part has a demand quantity.'-[]) :-
    \+ ( model:demand(_,D), D > 0 ).
issue(missing_demand, error, 'Part ~w has prices but no demand quantity, so it will be ignored.'-[P]) :-
    distinct(P, ( model:cost(_,P,_) ; model:tier(_,P,_,_) ; model:bundle_cost(_,_,P,_) )), \+ model:demand(P,_).
issue(no_quotes, error, 'Nobody quoted a price for ~w, so it cannot be sourced.'-[P]) :-
    model:demand(P,D), D > 0, \+ quoted(_,P).
issue(missing_cost, warning, 'Supplier ~w has rules (capacity, minimum order or share) for ~w but no price, so it cannot be awarded any volume.'-[S,P]) :-
    distinct(S-P, ( model:capacity(S,P,_) ; model:moq(S,P,_) ; model:share_min(P,S,_) ; model:share_max(P,S,_) )),
    \+ quoted(S,P).
issue(tier_gap, warning, 'The first price break for ~w on ~w starts at ~D units, so they cannot be awarded less than that.'-[S,P,F]) :-
    distinct(S-P, model:tier(S,P,_,_)), price_tiers(S,P,[F-_|_]), F > 1.
issue(tier_rising, warning, 'The price ~w quotes on ~w goes up at ~D units. Volume breaks normally go down.'-[S,P,F]) :-
    distinct(S-P, model:tier(S,P,_,_)), price_tiers(S,P,Ts), append(_, [_-A,F-B|_], Ts), B > A.
issue(moq_over_capacity, error, 'Supplier ~w requires a minimum order of ~D on ~w but can only make ~D, so they can never be used.'-[S,M,P,C]) :-
    model:moq(S,P,M), model:capacity(S,P,C), M > C.
issue(moq_over_demand, warning, 'Supplier ~w requires a minimum order of ~D on ~w but you only need ~D, so they can never be used.'-[S,M,P,D]) :-
    model:moq(S,P,M), model:demand(P,D), M > D.
issue(share_out_of_range, error, 'The minimum share for ~w on ~w is ~w%, which is outside 0-100%.'-[S,P,V]) :-
    model:share_min(P,S,X), ( X < 0 ; X > 1000000 ), pct_text(X,V).
issue(share_out_of_range, error, 'The maximum share for ~w on ~w is ~w%, which is outside 0-100%.'-[S,P,V]) :-
    model:share_max(P,S,X), ( X < 0 ; X > 1000000 ), pct_text(X,V).
issue(share_min_over_max, error, 'Supplier ~w on ~w must win at least ~w% but at most ~w%. Those cannot both hold.'-[S,P,A,B]) :-
    model:share_min(P,S,X), model:share_max(P,S,Y), X > Y, pct_text(X,A), pct_text(Y,B).
issue(share_minimums_exceed_demand, error, 'Minimum shares on ~w add up to ~w% of demand, which is more than 100%. No award can satisfy them all.'-[P,V]) :-
    model:demand(P,_), findall(X, ( model:share_min(P,S,X), quoted(S,P) ), Xs), sum_list(Xs,T), T > 1000000, pct_text(T,V).
issue(share_maximums_below_demand, error, 'Maximum shares on ~w add up to only ~w% of demand, so the full quantity cannot be placed.'-[P,V]) :-
    model:demand(P,D), D > 0,
    findall(X, ( cost_pair(S,P), qualified(P,S), ( model:share_max(P,S,X) -> true ; X = 1000000 ) ), Xs),
    Xs \== [], sum_list(Xs,T), T < 1000000, pct_text(T,V).
issue(capacity_below_demand, error, 'Qualified suppliers for ~w can supply ~D units in total but ~D are needed.'-[P,T,D]) :-
    model:demand(P,D), D > 0,
    findall(C, ( cost_pair(S,P), qualified(P,S), ( model:capacity(S,P,C) -> true ; C = inf ) ), Cs),
    Cs \== [], \+ memberchk(inf, Cs), sum_list(Cs,T), T < D.
issue(too_few_suppliers, error, '~w must be split across at least ~D suppliers but only ~D can be used.'-[P,N,K]) :-
    model:demand(P,D), D > 0, min_count(P,N), N > 1,
    findall(S, ( cost_pair(S,P), qualified(P,S), qty_bounds(S,P,D,L,H), L =< H ), Ss),
    Ss \== [], length(Ss,K), K < N.
issue(count_conflict, error, '~w needs at least ~D suppliers but allows at most ~D.'-[P,A,B]) :-
    model:demand(P,_), min_count(P,A), model:max_suppliers(P,B), A > B.
issue(share_increment_not_a_divisor, error, 'Awards are set to ~w% steps, which do not add up to 100%. Use a step that divides 100, such as 5%.'-[V]) :-
    distinct(X, ( model:default_increment(X) ; model:share_increment(_,X) )),
    ( X =< 0 -> true ; 1000000 mod X =\= 0 ), pct_text(X,V).
issue(spend_shares_below_total, error, 'The caps on share of spend add up to only ~w%, so the event cannot be awarded in full.'-[V]) :-
    model:demand(_,D), D > 0, !,
    findall(X, ( suppliers(Ss), member(S,Ss), ( model:spend_share_cap(S,X) -> true ; X = 1000000 ) ), Xs),
    sum_list(Xs, T), T < 1000000, pct_text(T,V).
issue(group_empty, error, 'Group ~w must win at least ~w% of spend, but no supplier who quoted is in it.'-[G,V]) :-
    model:group_share_min(G,X), X > 0, \+ ( model:supplier_group(S,G), quoted(S,_) ), pct_text(X,V).
issue(group_conflict, error, 'Group ~w must win at least ~w% of spend but at most ~w%. Those cannot both hold.'-[G,A,B]) :-
    model:group_share_min(G,X), model:group_share_max(G,Y), X > Y, pct_text(X,A), pct_text(Y,B).
issue(bundle_too_small, warning, '~w cannot win bundle ~w: it needs ~D of ~w, and other rules or their capacity allow ~D. Fill in moq on its row if part of the volume is enough.'-[S,B,Lo,P,Hi]) :-
    model:bundle_cost(S,B,P,_), model:demand(P,D), bundle_bounds(S,B,P,D,Lo,Hi), Lo > Hi.
issue(bundle_whole_part, warning, '~w offers ~w only as all of it in bundle ~w, but ~w needs at least ~D suppliers, so that bundle cannot win. Fill in moq on its row if part of the volume is enough.'-[S,P,B,P,N]) :-
    model:bundle_cost(S,B,P,_), model:demand(P,D), bundle_bounds(S,B,P,D,Lo,_), Lo =:= D, min_count(P,N), N > 1.
issue(bundle_one_part, warning, 'Bundle ~w from ~w has only one part in it, ~w. Give every part of a bundle the same bundle name.'-[B,S,P]) :-
    bundle(S,B,[P]).
issue(bundle_fixed_waived, info, '~w charges a one-off cost for ~w on its own and none in bundle ~w, so the bundle was read as including it.'-[S,P,B]) :-
    model:bundle_cost(S,B,P,_), model:fixed_cost(S,P,F), F > 0, \+ model:bundle_fixed(S,B,P,_).
issue(all_suppliers_disqualified, error, 'Every supplier for ~w fails your qualification rules, so it cannot be sourced at all.'-[P]) :-
    model:demand(P,D), D > 0, once(quoted_any(P)), \+ ( cost_pair(S,P), qualified(P,S) ).
issue(supplier_disqualified, info, 'Supplier ~w is excluded from ~w: ~w.'-[S,P,T]) :-
    excluded(P, S, Ts), atomic_list_concat(Ts, '; ', T).

quoted_any(P) :- quoted(_, P), !.

excluded(P, S, Ts) :-
    parts(Ps), member(P, Ps), cost_pair(S,P),
    findall(R, disqualified(P,S,R), Rs), Rs \== [], maplist(reason_text, Rs, Ts).

reason_text(otif(unknown,N), T) :- !, pct_text(N,V), format(string(T), 'no on-time delivery record, and ~w% is required', [V]).
reason_text(otif(A,N), T) :- pct_text(A,V), pct_text(N,W), format(string(T), 'on-time delivery is ~w%, below the required ~w%', [V,W]).
reason_text(lead_time(unknown,M), T) :- !, format(string(T), 'no quoted lead time, and the limit is ~w days', [M]).
reason_text(lead_time(A,M), T) :- format(string(T), 'lead time is ~w days, over the ~w day limit', [A,M]).
reason_text(certification(C), T) :- format(string(T), 'missing the ~w certification', [C]).

pct_text(Ppm, T) :-
    ( Ppm mod 10000 =:= 0 -> T is Ppm // 10000
    ; X is Ppm / 10000.0, format(atom(T), '~4g', [X]) ).

%% ------------------------------------------------------------------ %%
%%  rules: the model read back                                         %%
%% ------------------------------------------------------------------ %%

rules(_{parts:PJ, suppliers:SJ, portfolio:Port, excluded:Ex}) :-
    parts(Ps), suppliers(Ss),
    findall(J, ( member(P,Ps), part_rules(P,J) ), PJ),
    findall(J, ( member(S,Ss), supplier_rules(S,J) ), SJ),
    findall(K-V, portfolio_rule(K,V), KV), dict_pairs(Port, _, KV),
    findall(_{part:P, supplier:S, reasons:R}, excluded(P,S,R), Ex).

part_rules(P, J) :-
    model:demand(P,D), min_count(P,N),
    findall(Q, ( cost_pair(S,P), quote_rules(S,P,D,Q) ), Qs),
    findall(K-V, part_rule(P,K,V), KV),
    dict_pairs(J, _, [part-P, demand-D, min_suppliers-N, quotes-Qs|KV]).
part_rule(P, max_suppliers, N) :- model:max_suppliers(P,N).
part_rule(P, min_award_pct, V) :- model:min_award(P,X), X > 0, pnum(X,V).
part_rule(P, dual_source, true) :- model:dual_source(P).
part_rule(P, award_step_pct, V) :- step_of(P,X), pnum(X,V).
part_rule(P, max_lead_time_days, N) :- model:max_lead_time(P,N).
part_rule(P, required_certifications, L) :- findall(C, model:required_cert(P,C), L), L \== [].

quote_rules(S, P, D, J) :-
    ( qualified(P,S) -> Ok = true ; Ok = false ),
    findall(K-V, quote_rule(S,P,D,K,V), KV),
    dict_pairs(J, _, [supplier-S, qualified-Ok|KV]).
quote_rule(S, P, _, unit_cost, V) :- \+ model:tier(S,P,_,_), model:cost(S,P,C), mnum(C,V).
quote_rule(S, P, _, price_tiers, L) :-
    once(model:tier(S,P,_,_)), price_tiers(S,P,Ts),
    findall(_{from:F, unit_cost:CJ, landed:LJ}, ( member(F-C,Ts), mnum(C,CJ), landed(S,P,C,X), mnum(X,LJ) ), L).
quote_rule(S, P, _, landed_unit_cost, V) :-
    price_tiers(S,P,Ts), findall(X, ( member(_-C,Ts), landed(S,P,C,X) ), Xs), min_list(Xs,M), mnum(M,V).
quote_rule(S, P, _, capacity, V) :- model:capacity(S,P,V).
quote_rule(S, P, _, moq, V) :- model:moq(S,P,V), V > 0.
quote_rule(S, P, _, share_min_pct, V) :- model:share_min(P,S,X), X > 0, pnum(X,V).
quote_rule(S, P, _, share_max_pct, V) :- model:share_max(P,S,X), X < 1000000, pnum(X,V).
quote_rule(S, P, _, fixed_cost, V) :- model:fixed_cost(S,P,X), X > 0, mnum(X,V).
quote_rule(S, P, _, lead_time_days, V) :- model:lead_time(S,P,V).
quote_rule(S, P, _, excluded_because, Ts) :-
    findall(R, disqualified(P,S,R), Rs), Rs \== [], maplist(reason_text, Rs, Ts).

supplier_rules(S, J) :- findall(K-V, supplier_rule(S,K,V), KV), dict_pairs(J, _, [supplier-S|KV]).
supplier_rule(S, global_capacity, V) :- model:global_capacity(S,V).
supplier_rule(S, max_share_of_total_pct, V) :- model:max_global_share(S,X), pnum(X,V).
supplier_rule(S, rebate, _{threshold:T, pct:V}) :- model:rebate(S,T,X), pnum(X,V).
supplier_rule(S, rebates, L) :-
    findall(_{basis:B, from:TJ, pct:V},
            ( model:rebate_tier(S,B,T,X), pnum(X,V), ( B == spend -> mnum(T,TJ) ; TJ = T ) ), L), L \== [].
supplier_rule(S, spend_cap, V) :- model:spend_cap(S,X), mnum(X,V).
supplier_rule(S, max_share_of_spend_pct, V) :- model:spend_share_cap(S,X), pnum(X,V).
supplier_rule(S, min_total_award, V) :- model:min_total_award(S,X), mnum(X,V).
supplier_rule(S, group, G) :- model:supplier_group(S,G).
supplier_rule(S, bundles, L) :-
    findall(_{bundle:B, parts:Js},
            ( bundle(S,B,Ps),
              findall(_{part:P, unit_cost:CJ, min_qty:Lo, fixed_cost:FJ},
                      ( member(P,Ps), model:demand(P,D), model:bundle_cost(S,B,P,C), mnum(C,CJ),
                        bundle_bounds(S,B,P,D,Lo,_), ( model:bundle_fixed(S,B,P,F) -> true ; F = 0 ), mnum(F,FJ) ), Js) ), L),
    L \== [].
supplier_rule(S, otif_pct, V) :- model:otif(S,X), pnum(X,V).
supplier_rule(S, region, R) :- model:region(S,R).
supplier_rule(S, fx_rate_pct, V) :- model:region(S,R), model:fx_rate(R,X), pnum(X,V).
supplier_rule(S, logistics_per_unit, V) :- model:region(S,R), model:logistics_cost(R,X), mnum(X,V).
supplier_rule(S, noncost_adjustment, V) :- model:noncost_adjustment(S,X), mnum(X,V).
supplier_rule(S, certifications, L) :- findall(C, model:certification(S,C), L), L \== [].
supplier_rule(S, route, R) :- model:supplier_route(S,R).

portfolio_rule(min_otif_pct, V) :- model:min_otif(X), pnum(X,V).
portfolio_rule(default_award_step_pct, V) :- model:default_increment(X), pnum(X,V).
portfolio_rule(max_total_suppliers, N) :- model:max_total_suppliers(N).
portfolio_rule(groups, L) :-
    findall(G, ( model:group_share_min(G,_) ; model:group_share_max(G,_) ), Gs0), sort(Gs0, Gs), Gs \== [],
    findall(J, ( member(G, Gs), findall(S, model:supplier_group(S,G), Ss),
                 findall(K-V, ( model:group_share_min(G,X), K = min_share_of_spend_pct, pnum(X,V)
                              ; model:group_share_max(G,X), K = max_share_of_spend_pct, pnum(X,V) ), KV),
                 dict_pairs(J, _, [group-G, suppliers-Ss|KV]) ), L).
portfolio_rule(route_capacity, L) :- findall(_{route:R, capacity:C}, model:route_capacity(R,C), L), L \== [].
portfolio_rule(route_share_cap, L) :- findall(_{route:R, max_pct:V}, ( model:max_route_share(R,X), pnum(X,V) ), L), L \== [].

%% ------------------------------------------------------------------ %%
%%  trace: which rule closed which door                                %%
%% ------------------------------------------------------------------ %%

%  The range each supplier could still be given on each part, after each
%  group of rules. v(Part, Supplier, Zero, Lo, Hi): 0 (if Zero) or Lo..Hi.
%  Reported as min..max, where `least` is the smallest award that is not 0.
trace(Req, DL, _{parts:Ps, suppliers:Ss, phases:Phases, status:St, tco:TJ}) :-
    parts(Ps), suppliers(Ss),
    findall(v(P,S,true,1,D), ( member(P,Ps), model:demand(P,D), cost_pair(S,P) ), V0),
    foldl(phase, [demand,gates,capacity,moq,shares,risk,supplier_total,global_share,routes],
          V0-[], _-Rev),
    max_cost(Req, Opts), solve_checked([deadline(DL)|Opts], R),
    (   R = award(St, C, _, Award)
    ->  mnum(C, TJ),
        findall(_{part:P, supplier:S, min:Q, least:Q, max:Q, size:1},
                ( member(P-Ls,Award), member(S-Os,Ls), pairs_values(Os,Qs), sum_list(Qs,Q) ), Fin),
        reverse([_{phase:final, vars:Fin}|Rev], Phases)
    ;   none_status(R, St), TJ = null, reverse(Rev, Phases)
    ).

phase(Name, V0-Acc, V-[_{phase:Name, vars:Js}|Acc]) :-
    maplist(narrow(Name), V0, V1),
    settle(3, Name, V1, V),
    findall(_{part:P, supplier:S, min:Mn, least:Lt, max:Mx, size:N},
            ( member(v(P,S,Z,L,H), V),
              (   L > H -> Mn = 0, Lt = 0, Mx = 0, N = 1
              ;   Z == true -> Mn = 0, Lt = L, Mx = H, N is H-L+2
              ;   Mn = L, Lt = L, Mx = H, N is H-L+1 ) ),
            Js).

narrow(gates, v(P,S,Z,L,H), v(P,S,Z,L,H1)) :- !, ( qualified(P,S) -> H1 = H ; H1 = 0 ).
narrow(capacity, v(P,S,Z,L,H), v(P,S,Z,L,H1)) :- !, ( model:capacity(S,P,C) -> H1 is min(H,C) ; H1 = H ).
narrow(moq, v(P,S,Z,L,H), v(P,S,Z,L1,H)) :- !, ( model:moq(S,P,M) -> L1 is max(L,M) ; L1 = L ).
narrow(shares, v(P,S,Z,L,H), v(P,S,Z1,L1,H1)) :- !,
    model:demand(P,D),
    ( model:min_award(P,W) -> L0 is max(L,-((-W*D) div 1000000)) ; L0 = L ),
    ( model:share_min(P,S,A), A > 0 -> L1 is max(L0,-((-A*D) div 1000000)), Z1 = false ; L1 = L0, Z1 = Z ),
    ( model:share_max(P,S,B) -> H1 is min(H,(B*D)//1000000) ; H1 = H ).
narrow(_, V, V).

%  Whatever the others cannot cover, this supplier must; whatever they are
%  owed, this supplier cannot have.
settle(0, _, V, V) :- !.
settle(N, Name, V0, V) :-
    findall(P-x(Lo,Hi,On,Can), ( member(v(P,_,Z,L,H), V0), live(Z,L,H,Lo,Hi,On,Can) ), Xs0),
    keysort(Xs0, Xs), group_pairs_by_key(Xs, Gs), list_to_assoc_sum(Gs, Sum),
    maplist(settle_one(Name, V0, Sum), V0, V1),
    ( V1 == V0 -> V = V0 ; N1 is N-1, settle(N1, Name, V1, V) ).

live(_, L, H, 0, 0, 0, 0) :- L > H, !.
live(true, _, H, 0, H, 0, 1) :- !.
live(_, L, H, L, H, 1, 1).

list_to_assoc_sum(Gs, A) :-
    findall(P-t(L,H,O,C), ( member(P-Xs, Gs),
        aggregate_x(Xs, 0,0,0,0, L,H,O,C) ), Ps), list_to_assoc(Ps, A).
aggregate_x([], L,H,O,C, L,H,O,C).
aggregate_x([x(A,B,D,E)|Xs], L0,H0,O0,C0, L,H,O,C) :-
    L1 is L0+A, H1 is H0+B, O1 is O0+D, C1 is C0+E, aggregate_x(Xs, L1,H1,O1,C1, L,H,O,C).

settle_one(_, _, _, V, V) :- V = v(_,_,_,L,H), L > H, !.
settle_one(Name, All, Sum, v(P,S,Z,L,H), v(P,S,Z2,L2,H2)) :-
    get_assoc(P, Sum, t(TL,TH,On,Can)),
    live(Z, L, H, ML, MH, _, _),
    model:demand(P,D),
    NeedLo is D - (TH - MH), RoomHi is D - (TL - ML),
    ( NeedLo > 0 -> Z1 = false, L1 is max(L,NeedLo) ; Z1 = Z, L1 = L ),
    H1 is min(H, RoomHi),
    (   memberchk(Name, [risk,supplier_total,global_share,routes])
    ->  min_count(P,NMin), max_count(P,NMax),
        ( Can =< NMin -> Z2 = false ; Z2 = Z1 ),
        ( Z1 == true, On >= NMax -> H1a = 0 ; H1a = H1 ),
        ( NMin > 1, Z2 == false -> H1b is min(H1a, D-(NMin-1)) ; H1b = H1a )
    ;   Z2 = Z1, H1b = H1
    ),
    L2 = L1,
    (   across(Name, S, Cap, Who)
    ->  findall(X, ( member(v(P9,S9,Z9,L9,H9), All), memberchk(S9,Who), \+ ( P9 == P, S9 == S ),
                     live(Z9,L9,H9,X,_,_,_) ), Xs), sum_list(Xs, Owed),
        H2 is min(H1b, Cap-Owed)
    ;   H2 = H1b
    ).

across(supplier_total, S, C, [S]) :- model:global_capacity(S,C).
across(global_share, S, C, [S]) :- model:max_global_share(S,X), share_units(X,C).
across(routes, S, C, Who) :-
    model:supplier_route(S,R),
    findall(X, ( model:route_capacity(R,X) ; model:max_route_share(R,Y), share_units(Y,X) ), Xs),
    Xs \== [], min_list(Xs,C), findall(S1, model:supplier_route(S1,R), Who).

%% ------------------------------------------------------------------ %%
%%  Exact numbers in JSON                                              %%
%% ------------------------------------------------------------------ %%

%  Integers as themselves, other rationals as {"$q": [num, den]}.
num(V, V) :- integer(V), !.
num(V, _{'$q':[N,D]}) :- N is numerator(V), D is denominator(V).
mnum(M, J) :- money(M, V), num(V, J).
pnum(P, J) :- pct(P, V), num(V, J).
