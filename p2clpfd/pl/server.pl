:- module(server, [main/0]).

/** <module> One JSON request per line in, one JSON response per line out. */

:- use_module(library(http/json)).
:- use_module(library(readutil)).
:- use_module(ops).

%  Nothing may be loaded on first use: inside snapshot/1 it would be undone.
main :-
    set_prolog_flag(autoload, false),
    set_stream(user_input, encoding(utf8)),
    set_stream(user_output, encoding(utf8)),
    set_stream(user_output, newline(posix)),
    set_prolog_flag(stack_limit, 4_000_000_000),
    loop.

loop :-
    read_line_to_string(user_input, Line),
    (   Line == end_of_file
    ->  true
    ;   answer(Line, Res),
        json_write_dict(user_output, Res, [width(0)]),
        nl(user_output), flush_output(user_output),
        loop
    ).

answer(Line, Res) :-
    catch(
        (   setup_call_cleanup(open_string(Line, In),
                json_read_dict(In, Req0, []),
                close(In)),
            names(Req0, Req),
            ( handle(Req, R) -> Res = R
            ; Res = _{error:"the engine could not answer that request"} )
        ),
        E, ( format(string(M), '~q', [E]), Res = _{error:M} )).

%  Text arrives as strings; names in the model are atoms. A part called
%  "00123" stays exactly that: never read as a number.
names(X, X) :- number(X), !.
names(X, A) :- string(X), !, string_codes(X, Cs), atom_codes(A, Cs).
names(L, M) :- is_list(L), !, names_list(L, M).
names(D, Q) :- is_dict(D), get_dict('$q', D, [N,M]), !, Q is N rdiv M.
names(D, E) :- is_dict(D), !,
    dict_pairs(D, T, P0), names_pairs(P0, P), dict_pairs(E, T, P).
names(X, X).

names_list([], []).
names_list([X|Xs], [Y|Ys]) :- names(X, Y), names_list(Xs, Ys).
names_pairs([], []).
names_pairs([K-X|Xs], [K-Y|Ys]) :- names(X, Y), names_pairs(Xs, Ys).
