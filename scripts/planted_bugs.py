#!/usr/bin/env python3
"""Planted bugs: prove the tests can fail.

Each entry below is one deliberate bug in the lexer, the parser, the
printer, the lag arithmetic, the type checker's rules, its cause
tracking, its error messages, the code generator or the runtime module.
The script applies it to a temporary copy of the repo, then runs the
expect tests, the three differential tests and the tests of the
generated code. A bug counts as caught when at least one of them fails.
The real source tree is never modified.

A third list holds bugs in the demo, run against scripts/check_demo.py.

A second list holds bugs in the real-data scripts: the exporter and the
hand-written pipeline. Those are run against scripts/diff_itch.py, and
only when the exported day and its tape are on this machine. A bug that
cannot be run here is listed as skipped, with the reason, and never
counted as caught.

Several copies are worked on at once, four by default or as many as the
machine has cores if that is fewer.

Usage, from the repo root after `dune build`:
    python3 scripts/planted_bugs.py
    python3 scripts/planted_bugs.py --jobs 8
Exit code 0 means every planted bug was caught.
"""

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RESIDUE_BUG = "a constant window's spread is left to pandas"
GROUPED_SUM_BUG = "a bar's sum is left to pandas"

# (description, file, text to find exactly once, replacement)
BUGS = [
    (
        "a minute is 6 seconds",
        "lib/lexer.mll",
        '| "min" -> Some 60_000_000_000L',
        '| "min" -> Some 6_000_000_000L',
    ),
    (
        "a microsecond is read as a millisecond",
        "lib/lexer.mll",
        '| "us" -> Some 1_000L',
        '| "us" -> Some 1_000_000L',
    ),
    (
        "a second is read as a millisecond",
        "lib/lexer.mll",
        '| "s" -> Some 1_000_000_000L',
        '| "s" -> Some 1_000_000L',
    ),
    (
        "line numbers never advance",
        "lib/lexer.mll",
        "{ Lexing.new_line lexbuf; token lexbuf }",
        "{ token lexbuf }",
    ),
    (
        "a comment swallows the newline after it",
        "lib/lexer.mll",
        "| '#' [^ '\\n']*           { token lexbuf }",
        "| '#' [^ '\\n']* '\\n'?     { token lexbuf }",
    ),
    (
        "columns start at 0",
        "lib/loc.ml",
        "p.pos_cnum - p.pos_bol + 1",
        "p.pos_cnum - p.pos_bol",
    ),
    (
        "a token's stop equals its start",
        "lib/lexer.mll",
        "Loc.of_lexing (Lexing.lexeme_start_p lexbuf) (Lexing.lexeme_end_p lexbuf)",
        "Loc.of_lexing (Lexing.lexeme_start_p lexbuf) (Lexing.lexeme_start_p lexbuf)",
    ),
    (
        "`label` lexes as FEATURE",
        "lib/lexer.mll",
        '| "label" -> Some LABEL',
        '| "label" -> Some FEATURE',
    ),
    (
        "`bar` is not a keyword",
        "lib/lexer.mll",
        '| "bar" -> Some BAR',
        '| "bar" -> None',
    ),
    (
        "plus lexes as minus",
        "lib/lexer.mll",
        "| '+'                     { PLUS }",
        "| '+'                     { MINUS }",
    ),
    (
        "names cannot start with an underscore",
        "lib/lexer.mll",
        "let ident = (letter | '_') (letter | digit | '_')*",
        "let ident = letter (letter | digit | '_')*",
    ),
    (
        "a fractional duration is silently accepted",
        "lib/lexer.mll",
        '      { fail lexbuf\n          "a duration must be a whole number of its unit; write 1500ms, not 1.5s" }',
        '      { NUMBER "0" }',
    ),
    (
        "an overflowing duration wraps around silently",
        "lib/lexer.mll",
        "if Int64.compare n (Int64.div Int64.max_int per) > 0 then",
        "if false then",
    ),
    (
        "an unknown unit is treated as nanoseconds",
        "lib/lexer.mll",
        "  | _ -> None\n\n(* A duration literal",
        "  | _ -> Some 1L\n\n(* A duration literal",
    ),
    # --- parser, printer and duration spelling ---
    (
        "a bar grid is parsed as event",
        "lib/parser.mly",
        "      { Bar d }",
        "      { ignore d; Event }",
    ),
    (
        "a minus sign on a lag is dropped",
        "lib/parser.mly",
        "      { Int64.neg d }",
        "      { d }",
    ),
    (
        "a plus sign negates the lag",
        "lib/parser.mly",
        "  | PLUS d = DURATION\n      { d }",
        "  | PLUS d = DURATION\n      { Int64.neg d }",
    ),
    (
        "Num is parsed as Duration",
        "lib/parser.mly",
        "  | NUM\n      { TNum }",
        "  | NUM\n      { TDuration }",
    ),
    (
        'the comma before `lag` is optional',
        'lib/parser.mly',
        '  | STREAM LBRACKET g = grid COMMA LAG d',
        '  | STREAM LBRACKET g = grid option(COMMA) LAG d',
    ),
    (
        "an input name's span covers the whole declaration",
        "lib/parser.mly",
        "(Input (located name $loc(name),",
        "(Input (located name $loc,",
    ),
    (
        "an input type's span starts at the name",
        "lib/parser.mly",
        "(Input (located name $loc(name), located t $loc(t)))",
        "(Input (located name $loc(name), located t ($startpos(name), $endpos(t))))",
    ),
    (
        "a syntax error points at the end of the bad token",
        "lib/parse.ml",
        "let l = Loc.of_lexing (Lexing.lexeme_start_p lexbuf) (Lexing.lexeme_end_p lexbuf) in",
        "let l = Loc.of_lexing (Lexing.lexeme_end_p lexbuf) (Lexing.lexeme_end_p lexbuf) in",
    ),
    (
        "end of file is reported as an empty token",
        "lib/parse.ml",
        'if String.equal text "" then',
        "if false then",
    ),
    (
        "six seconds print as one minute",
        "lib/duration.ml",
        '("min", 60_000_000_000L);',
        '("min", 6_000_000_000L);',
    ),
    (
        "zero prints with no unit",
        "lib/duration.ml",
        'if Int64.equal ns 0L then "0s"',
        'if Int64.equal ns 0L then "0"',
    ),
    (
        "the printer forgets the word `lag`",
        "lib/print.ml",
        '"Stream[%s, lag %s]"',
        '"Stream[%s, %s]"',
    ),
    (
        "a bar grid prints as event",
        "lib/print.ml",
        '| Bar d -> "bar " ^ Duration.to_string d',
        '| Bar d -> ignore d; "event"',
    ),
    (
        "a span prints its start twice",
        "lib/loc.ml",
        "l.start.line l.start.col l.stop.line l.stop.col",
        "l.start.line l.start.col l.start.line l.start.col",
    ),
    # --- expressions and the other declarations ---
    (
        "plus and minus bind tighter than times and divide",
        "lib/parser.mly",
        "%left PLUS MINUS\n%left STAR SLASH",
        "%left STAR SLASH\n%left PLUS MINUS",
    ),
    (
        "plus and minus group to the right",
        "lib/parser.mly",
        "%left PLUS MINUS",
        "%right PLUS MINUS",
    ),
    (
        "a leading minus binds as loosely as subtraction",
        "lib/parser.mly",
        "  | MINUS e = expr %prec UMINUS",
        "  | MINUS e = expr",
    ),
    (
        "subtraction builds an addition",
        "lib/parser.mly",
        "{ located (Binop (Sub, e1, e2)) $loc }",
        "{ located (Binop (Add, e1, e2)) $loc }",
    ),
    (
        "division builds a multiplication",
        "lib/parser.mly",
        "{ located (Binop (Div, e1, e2)) $loc }",
        "{ located (Binop (Mul, e1, e2)) $loc }",
    ),
    (
        "a leading minus is dropped",
        "lib/parser.mly",
        "      { located (Neg e) $loc }",
        "      { e }",
    ),
    (
        "call arguments are reversed",
        "lib/parser.mly",
        "{ located (Call (located f $loc(f), args)) $loc }",
        "{ located (Call (located f $loc(f), List.rev args)) $loc }",
    ),
    (
        "a feature is parsed as a label",
        "lib/parser.mly",
        "      { located (Feature (located name $loc(name), e)) $loc }",
        "      { located (Label (located name $loc(name), e)) $loc }",
    ),
    (
        "the type annotation on a let is dropped",
        "lib/parser.mly",
        "Some (located t $loc(t))",
        "(ignore t; None)",
    ),
    (
        "parentheses are left out of an expression's span",
        "lib/parser.mly",
        "      { { e with loc = span $loc } }",
        "      { e }",
    ),
    (
        "a function name's span covers the whole call",
        "lib/parser.mly",
        "located f $loc(f)",
        "located f $loc",
    ),
    (
        "an addition's span is only its right operand",
        "lib/parser.mly",
        "{ located (Binop (Add, e1, e2)) $loc }",
        "{ located (Binop (Add, e1, e2)) $loc(e2) }",
    ),
    (
        "`bar` cannot be called",
        "lib/parser.mly",
        '  | x = IDENT\n      { x }\n  | BAR\n      { "bar" }',
        "  | x = IDENT\n      { x }",
    ),
    (
        "a trailing comma is allowed in a call",
        "lib/parser.mly",
        "args = separated_list(COMMA, expr) RPAREN",
        "args = separated_list(COMMA, expr) option(COMMA) RPAREN",
    ),
    (
        "the printer drops parentheses on a right operand",
        "lib/print.ml",
        "(expr_at (s + 1) b)",
        "(expr_at s b)",
    ),
    (
        "the printer never adds parentheses",
        "lib/print.ml",
        'if s < need then "(" ^ text ^ ")" else text',
        'if s < need && false then "(" ^ text ^ ")" else text',
    ),
    (
        "the printer drops parentheses after a leading minus",
        "lib/print.ml",
        '| Neg a -> "-" ^ expr_at neg_strength a',
        '| Neg a -> "-" ^ expr_at 0 a',
    ),
    (
        "a feature prints as a label",
        "lib/print.ml",
        '"feature %s = %s"',
        '"label %s = %s"',
    ),
    (
        "the printer forgets a let's type annotation",
        "lib/print.ml",
        'Printf.sprintf "let %s : %s = %s" name.v (ty_to_string t.v) (expr_to_string e)',
        '(ignore t; Printf.sprintf "let %s = %s" name.v (expr_to_string e))',
    ),
    (
        "call arguments print without commas",
        "lib/print.ml",
        '(String.concat ", " (List.map (expr_at 0) args))',
        '(String.concat " " (List.map (expr_at 0) args))',
    ),
    # --- lag arithmetic and the type checker ---
    (
        "combining takes the earlier lag",
        "lib/types.ml",
        "let lag_max a b = if lag_le a b then b else a",
        "let lag_max a b = if lag_le a b then a else b",
    ),
    (
        "Future sorts below every finite lag",
        "lib/types.ml",
        "  | Future, Finite _ -> 1\n  | Finite _, Future -> -1",
        "  | Future, Finite _ -> -1\n  | Finite _, Future -> 1",
    ),
    (
        "a feature may be one millisecond late",
        "lib/types.ml",
        "let lag_is_safe l = lag_le l zero",
        "let lag_is_safe l = lag_le l (Finite 1_000_000L)",
    ),
    (
        "adding past the largest lag wraps around",
        "lib/types.ml",
        "if Int64.compare d 0L >= 0 then if Int64.compare s x < 0 then Future else Finite s",
        "if Int64.compare d 0L >= 0 then Finite s",
    ),
    (
        "subtracting past the smallest lag wraps around",
        "lib/types.ml",
        "      if Int64.compare d 0L >= 0 then\n"
        "        if Int64.compare s x > 0 then Finite Int64.min_int else Finite s",
        "      if Int64.compare d 0L >= 0 then Finite s",
    ),
    (
        "a positive lag prints without its plus sign",
        "lib/types.ml",
        '| Finite ns when Int64.compare ns 0L > 0 -> "+" ^ Duration.to_string ns',
        "| Finite ns when Int64.compare ns 0L > 0 -> Duration.to_string ns",
    ),
    (
        "all bar grids count as the same grid",
        "lib/types.ml",
        "| Bar x, Bar y -> Int64.equal x y",
        "| Bar x, Bar y -> ignore (x, y); true",
    ),
    (
        "a declared bar grid is read as event",
        "lib/types.ml",
        "function Event -> Event | Bar d -> Bar d",
        "function Event -> Event | Bar d -> ignore d; Event",
    ),
    (
        "shift raises the lag instead of lowering it",
        "lib/check.ml",
        '| "shift" -> moved env e f args Types.lag_sub ~raises:false',
        '| "shift" -> moved env e f args Types.lag_add ~raises:false',
    ),
    (
        'shift and lead ignore their amount',
        'lib/check.ml',
        '{ ty = shaped shape grid (apply lag amount); known = None; causes }',
        '{ ty = shaped shape grid (ignore apply; lag); known = None; causes }',
    ),
    (
        "an annotation can lower a lag",
        "lib/check.ml",
        "else if not (Types.lag_le lag declared_lag) then",
        "else if false && not (Types.lag_le lag declared_lag) then",
    ),
    (
        "an annotated let keeps its computed lag",
        "lib/check.ml",
        "        { ty = declared; known = None; causes }",
        "        { value with causes }",
    ),
    (
        "an annotation's grid is not compared",
        "lib/check.ml",
        "if not (Types.grid_equal declared_grid grid) then",
        "if false && not (Types.grid_equal declared_grid grid) then",
    ),
    (
        "a name can be defined twice",
        "lib/check.ml",
        "  | None -> ()\n  | Some entry ->",
        "  | None -> ()\n  | Some _ when true -> ()\n  | Some entry ->",
    ),
    (
        "an unknown name is treated as a number",
        "lib/check.ml",
        "| None -> fail e.loc \"unknown name `%s`\" x)",
        "| None -> { ty = Num; known = None; causes = [] })",
    ),
    (
        "a label is checked like a feature",
        "lib/check.ml",
        'output "label" ~must_be_safe:false name body value;',
        'output "label" ~must_be_safe:true name body value;',
    ),
    (
        "a feature's lag is never checked",
        "lib/check.ml",
        'output "feature" ~must_be_safe:true name body value;',
        'output "feature" ~must_be_safe:false name body value;',
    ),
    (
        'a feature may be a number',
        'lib/check.ml',
        '  | Num | Duration | Universe _ ->\n      fail body.loc "a %s must be a stream or a panel, but this is a %s" what\n        (Types.kind_name value.ty)',
        '  | Num | Duration | Universe _ -> ignore what',
    ),
    (
        "an amount unknown at compile time counts as zero",
        "lib/check.ml",
        "  | Duration, None ->\n"
        '      fail a.loc "the %s in `%s` must be known when the program is compiled, '
        'such as `5s`" what\n'
        "        fname",
        "  | Duration, None -> ignore (what, fname); 0L",
    ),
    (
        "an annotated duration forgets its value",
        "lib/check.ml",
        "  | Num, Num | Duration, Duration -> value",
        "  | Num, Num | Duration, Duration -> { value with known = None }",
    ),
    (
        'arguments are checked right to left',
        'lib/check.ml',
        '      let s_info = expr env s in\n      let d_info = expr env d in\n      let shape, grid, lag = movable_arg ~fname ~position:"first" s s_info in\n      let amount',
        '      let d_info = expr env d in\n      let s_info = expr env s in\n      let shape, grid, lag = movable_arg ~fname ~position:"first" s s_info in\n      let amount',
    ),
    (
        "an unknown function is reported at the call, not at its name",
        "lib/check.ml",
        "      | name ->\n          fail f.loc\n",
        "      | name ->\n          fail e.loc\n",
    ),
    # --- the lag rules: arithmetic, lead, rolling and bar ---
    (
        "lead lowers the lag instead of raising it",
        "lib/check.ml",
        '| "lead" -> moved env e f args Types.lag_add ~raises:true',
        '| "lead" -> moved env e f args Types.lag_sub ~raises:true',
    ),
    (
        "a centred window adds nothing",
        "lib/check.ml",
        "Types.lag_add lag reach else lag",
        "Types.lag_add lag (ignore reach; 0L) else lag",
    ),
    (
        "a centred window adds its whole length",
        "lib/check.ml",
        "Types.lag_add lag reach else lag",
        "Types.lag_add lag (ignore reach; window) else lag",
    ),
    (
        "half a window rounds down",
        "lib/check.ml",
        "Int64.add (Int64.div w 2L) (Int64.rem w 2L)",
        "Int64.div w 2L",
    ),
    (
        "trailing and centred are swapped",
        "lib/check.ml",
        'String.equal mode "centred"',
        'String.equal mode "trailing"',
    ),
    (
        "a window may have zero length",
        "lib/check.ml",
        '      positive ~fname ~what:"window" w window;\n',
        "",
    ),
    (
        'rolling moves its result to the event grid',
        'lib/check.ml',
        'Types.lag_add lag reach else lag in\n      { ty = shaped shape grid lag; known = None; causes }',
        'Types.lag_add lag reach else lag in\n      { ty = shaped shape (ignore grid; Types.Event) lag; known = None; causes }',
    ),
    (
        "a bar stamped at its start adds nothing",
        "lib/check.ml",
        "let lag = if at_start then Types.lag_add lag width else lag in",
        "let lag = if false && at_start then Types.lag_add lag width else lag in",
    ),
    (
        "a bar stamped at its start lowers the lag",
        "lib/check.ml",
        "let lag = if at_start then Types.lag_add lag width else lag in",
        "let lag = if at_start then Types.lag_sub lag width else lag in",
    ),
    (
        "bars are stamped at their start by default",
        "lib/check.ml",
        "        | [] -> false\n        | st :: _ ->",
        "        | [] -> true\n        | st :: _ ->",
    ),
    (
        "at_end is read as at_start",
        "lib/check.ml",
        'bar_stamps st)\n              "at_start"',
        'bar_stamps st)\n              "at_end"',
    ),
    (
        'bar keeps the grid it was given',
        'lib/check.ml',
        '{ ty = shaped shape (Bar width) lag; known = None; causes }',
        '{ ty = shaped shape grid lag; known = None; causes }',
    ),
    (
        "a bar may have zero width",
        "lib/check.ml",
        '      positive ~fname ~what:"width" d width;\n',
        "",
    ),
    (
        "bars can be regrouped into any width",
        "lib/check.ml",
        "if not (Int64.equal (Int64.rem width old) 0L) then",
        "if false && not (Int64.equal (Int64.rem width old) 0L) then",
    ),
    (
        "the regrouping rule divides the wrong way round",
        "lib/check.ml",
        "Int64.rem width old",
        "Int64.rem old width",
    ),
    (
        "bar accepts a fifth argument",
        "lib/check.ml",
        "List.compare_length_with stamp 1 <= 0",
        "List.compare_length_with stamp 2 <= 0",
    ),
    (
        'a declared bar grid may have zero width',
        'lib/check.ml',
        '    when Int64.compare width 0L <= 0 ->',
        '    when Int64.compare width 0L < 0 ->',
    ),
    (
        'two streams keep only the left lag',
        'lib/check.ml',
        '( shaped (wider l_shape r_shape) l_grid (Types.lag_max l_lag r_lag),',
        '( shaped (wider l_shape r_shape) l_grid l_lag,',
    ),
    (
        'two streams keep only the right lag',
        'lib/check.ml',
        '( shaped (wider l_shape r_shape) l_grid (Types.lag_max l_lag r_lag),',
        '( shaped (wider l_shape r_shape) l_grid r_lag,',
    ),
    (
        "streams on different grids can be combined",
        "lib/check.ml",
        "if not (Types.grid_equal l_grid r_grid) then",
        "if false && not (Types.grid_equal l_grid r_grid) then",
    ),
    (
        'a stream combined with a number becomes a number',
        'lib/check.ml',
        '| (Stream _ | Panel _), Num -> (l_info.ty, l_info.causes)',
        '| (Stream _ | Panel _), Num -> (Types.Num, [])',
    ),
    (
        "a duration on the left of an operator counts as a number",
        "lib/check.ml",
        '| Duration, _ -> fail l.loc "a Duration cannot be used in arithmetic"',
        "| Duration, _ -> (Types.Num, [])",
    ),
    (
        "a duration on the right is reported at the left operand",
        "lib/check.ml",
        '| _, Duration -> fail r.loc "a Duration cannot be used in arithmetic"',
        '| _, Duration -> fail l.loc "a Duration cannot be used in arithmetic"',
    ),
    (
        'a duration can be negated',
        'lib/check.ml',
        '      | Duration -> fail a.loc "a Duration cannot be used in arithmetic"\n      | Universe _ ->',
        '      | Duration -> a_info\n      | Universe _ ->',
    ),
    (
        "the two sides of an operator are checked right to left",
        "lib/check.ml",
        "  let l_info = expr env l in\n  let r_info = expr env r in",
        "  let r_info = expr env r in\n  let l_info = expr env l in",
    ),
    (
        "a grid error names the wrong operator",
        "lib/check.ml",
        'Sub -> "-" | Mul -> "*"',
        'Sub -> "+" | Mul -> "/"',
    ),
    (
        "any word is accepted as a mode",
        "lib/check.ml",
        "| Var w when List.mem w allowed -> w",
        "| Var w when List.mem w allowed || true -> w",
    ),
    (
        "std is missing from the aggregations",
        "lib/check.ml",
        '[ "sum"; "mean"; "std"; "min"',
        '[ "sum"; "mean"; "min"',
    ),
    (
        "the choices in a message are joined with `and`",
        "lib/check.ml",
        '(List.rev rest) ^ " or " ^ last',
        '(List.rev rest) ^ " and " ^ last',
    ),
    # --- asof and whole bars ---
    (
        "asof keeps only the first stream's lag",
        "lib/check.ml",
        "let lag = if forward then Types.Future else Types.lag_max a_lag b_lag in",
        "let lag = if forward then Types.Future else (ignore b_lag; a_lag) in",
    ),
    (
        "asof keeps only the second stream's lag",
        "lib/check.ml",
        "let lag = if forward then Types.Future else Types.lag_max a_lag b_lag in",
        "let lag = if forward then Types.Future else (ignore a_lag; b_lag) in",
    ),
    (
        "a forward asof gets a finite lag",
        "lib/check.ml",
        "let lag = if forward then Types.Future else Types.lag_max a_lag b_lag in",
        "let lag = if false && forward then Types.Future else Types.lag_max a_lag b_lag in",
    ),
    (
        "asof looks forward by default",
        "lib/check.ml",
        "        | [] -> false\n        | word :: _ ->",
        "        | [] -> true\n        | word :: _ ->",
    ),
    (
        "backward is read as forward",
        "lib/check.ml",
        'asof_directions word)\n              "forward"',
        'asof_directions word)\n              "backward"',
    ),
    (
        'asof takes the grid of its second stream',
        'lib/check.ml',
        '      let a_shape, grid, a_lag = series_arg ~fname ~position:"first" a a_info in\n      let b_shape, _, b_lag = series_arg ~fname ~position:"second" b b_info in',
        '      let a_shape, _, a_lag = series_arg ~fname ~position:"first" a a_info in\n      let b_shape, grid, b_lag = series_arg ~fname ~position:"second" b b_info in',
    ),
    (
        "asof accepts a fourth argument",
        "lib/check.ml",
        "List.compare_length_with direction 1 <= 0",
        "List.compare_length_with direction 2 <= 0",
    ),
    (
        "asof checks its streams right to left",
        "lib/check.ml",
        "      let a_info = expr env a in\n      let b_info = expr env b in",
        "      let b_info = expr env b in\n      let a_info = expr env a in",
    ),
    (
        "a shift on a bar grid may move by part of a bar",
        "lib/check.ml",
        '      whole_bars ~fname ~what:"amount" d grid amount;\n',
        "",
    ),
    (
        "a window on a bar grid may be part of a bar",
        "lib/check.ml",
        '      whole_bars ~fname ~what:"window" w grid window;\n',
        "",
    ),
    (
        "the whole-bar rule divides the wrong way round",
        "lib/check.ml",
        "Int64.rem d width",
        "Int64.rem width d",
    ),
    (
        "a centred window on a bar grid uses the rule for events",
        "lib/check.ml",
        "| Bar width -> Int64.mul (Int64.div (Int64.div window width) 2L) width",
        "| Bar width -> ignore width; half_up window",
    ),
    (
        "a centred window on a bar grid reaches one bar too far",
        "lib/check.ml",
        "(Int64.div (Int64.div window width) 2L)",
        "(Int64.div (Int64.add (Int64.div window width) 1L) 2L)",
    ),
    # --- zscore and causes ---
    (
        "a full-sample zscore keeps the lag",
        "lib/check.ml",
        'if String.equal mode "full_sample" then',
        'if false && String.equal mode "full_sample" then',
    ),
    (
        "expanding and full_sample are swapped",
        "lib/check.ml",
        'if String.equal mode "full_sample" then',
        'if String.equal mode "expanding" then',
    ),
    (
        'an expanding zscore moves its result to the event grid',
        'lib/check.ml',
        'else { ty = shaped shape grid lag; known = None; causes = s_info.causes }',
        'else { ty = shaped shape Types.Event lag; known = None; causes = s_info.causes }',
    ),
    (
        'a full-sample zscore moves its result to the event grid',
        'lib/check.ml',
        'ty = shaped shape grid Types.Future;',
        'ty = shaped shape Types.Event Types.Future;',
    ),
    (
        "a full-sample zscore forgets the earlier causes",
        "lib/check.ml",
        "            s_info.causes\n            @ [\n                {\n"
        '                  line = cause_line f.loc (fname ^ "(..., full_sample)")',
        "            [\n                {\n"
        '                  line = cause_line f.loc (fname ^ "(..., full_sample)")',
    ),
    (
        "lead is not recorded as a cause",
        "lib/check.ml",
        '| "lead" -> moved env e f args Types.lag_add ~raises:true',
        '| "lead" -> moved env e f args Types.lag_add ~raises:false',
    ),
    (
        "shift is recorded as a cause",
        "lib/check.ml",
        '| "shift" -> moved env e f args Types.lag_sub ~raises:false',
        '| "shift" -> moved env e f args Types.lag_sub ~raises:true',
    ),
    (
        "a step that adds nothing is listed as a cause",
        "lib/check.ml",
        "if Int64.compare amount 0L > 0 then",
        "if Int64.compare amount 0L >= 0 then",
    ),
    (
        "finite steps are listed after a lag is future",
        "lib/check.ml",
        "  | Future -> causes\n  | Finite _ ->\n      if Int64.compare amount",
        "  | Future | Finite _ ->\n      if Int64.compare amount",
    ),
    (
        "combining keeps the causes of the earlier side",
        "lib/check.ml",
        "  if order > 0 then a\n  else if order < 0 then b",
        "  if order > 0 then b\n  else if order < 0 then a",
    ),
    (
        "equally late sides keep only the left causes",
        "lib/check.ml",
        "  else a @ List.filter (fun cause -> not (List.mem cause a)) b",
        "  else a",
    ),
    (
        "equally late sides list a shared cause twice",
        "lib/check.ml",
        "  else a @ List.filter (fun cause -> not (List.mem cause a)) b",
        "  else a @ b",
    ),
    (
        "causes are listed latest first",
        "lib/check.ml",
        "        causes @ [ { line; hint } ]",
        "        { line; hint } :: causes",
    ),
    (
        "a cause from lead points at the call, not at its name",
        "lib/check.ml",
        "raised s_info.causes ~before:lag ~amount f.loc",
        "raised s_info.causes ~before:lag ~amount e.loc",
    ),
    (
        "a cause from a window points at the call, not at its name",
        "lib/check.ml",
        "raised s_info.causes ~before:lag ~amount:reach f.loc",
        "raised s_info.causes ~before:lag ~amount:reach (ignore f; e.loc)",
    ),
    (
        "a cause gives its column before its line",
        "lib/check.ml",
        'Printf.sprintf "%s at %d:%d %s" what at.start.line at.start.col did',
        'Printf.sprintf "%s at %d:%d %s" what at.start.col at.start.line did',
    ),
    (
        'an input declared late is not a cause',
        'lib/check.ml',
        '          when not (Types.lag_is_safe lag) ->',
        '          when false && not (Types.lag_is_safe lag) ->',
    ),
    (
        "an annotation that raises a lag is not a cause",
        "lib/check.ml",
        "if Types.lag_equal lag declared_lag then value.causes",
        "if true || Types.lag_equal lag declared_lag then value.causes",
    ),
    (
        "a rejected feature is not told its causes",
        "lib/check.ml",
        "(cause_lines ~hints:true value.causes)",
        "(cause_lines ~hints:true [])",
    ),
    (
        "a rejected annotation is not told its causes",
        "lib/check.ml",
        "(cause_lines ~hints:false value.causes)",
        "(cause_lines ~hints:false [])",
    ),
    (
        "asof keeps only the causes of its first stream",
        "lib/check.ml",
        "let causes = later_causes a_lag a_info.causes b_lag b_info.causes in",
        "let causes = a_info.causes in",
    ),
    (
        "a number on the left drops the stream's causes",
        'lib/check.ml',
        '| Num, (Stream _ | Panel _) -> (r_info.ty, r_info.causes)',
        '| Num, (Stream _ | Panel _) -> (r_info.ty, [])',
    ),
    (
        'negation drops the causes',
        'lib/check.ml',
        '| Num | Stream _ | Panel _ -> { a_info with known = None }',
        '| Num | Stream _ | Panel _ -> { a_info with known = None; causes = [] }',
    ),
    # --- the error format and its hints ---
    (
        "a rejected feature gets its causes without their hints",
        "lib/check.ml",
        "(cause_lines ~hints:true value.causes)",
        "(cause_lines ~hints:false value.causes)",
    ),
    (
        "a rejected annotation gets a hint under every cause",
        "lib/check.ml",
        "(cause_lines ~hints:false value.causes)",
        "(cause_lines ~hints:true value.causes)",
    ),
    (
        "the hint label loses its alignment",
        "lib/check.ml",
        'if hints then "\\n  hint  : " ^ cause.hint',
        'if hints then "\\n  hint : " ^ cause.hint',
    ),
    (
        "future is not quoted in a message",
        "lib/types.ml",
        '| Future -> "`future`"',
        '| Future -> "future"',
    ),
    (
        "a centred window's hint gives the whole window, not its reach",
        "lib/check.ml",
        '"use `trailing`, or shift the input back by %s"\n'
        "                 (Duration.to_string reach))",
        '"use `trailing`, or shift the input back by %s"\n'
        "                 (Duration.to_string window))",
    ),
    (
        "a late input on a bar grid is not told about whole bars",
        "lib/check.ml",
        "              | Bar width ->\n"
        '                  Printf.sprintf "shift `%s` back by %s or more, in whole bars of %s" name.v\n'
        "                    amount (Duration.to_string width)",
        '              | Bar _ -> Printf.sprintf "shift `%s` back by %s or more" name.v amount',
    ),
    (
        "a rejected annotation is told to declare the lag it already declared",
        "lib/check.ml",
        "                name.v (Types.lag_to_string lag)\n          | Future ->",
        "                name.v (Types.lag_to_string declared_lag)\n          | Future ->",
    ),
    (
        "an annotation's cause hint names the declared lag, not the value's",
        "lib/check.ml",
        "                       (Types.lag_to_string lag));\n              ]",
        "                       (Types.lag_to_string declared_lag));\n              ]",
    ),
    # --- the code generator ---
    (
        'lead is generated as a shift',
        'lib/emit.ml',
        'let sign = if String.equal f.v "shift" then "" else "-" in',
        'let sign = if String.equal f.v "shift" then "" else "" in',
    ),
    (
        "shift is generated as a lead",
        "lib/emit.ml",
        'Printf.sprintf "%s.shift(freq=%s)"',
        'Printf.sprintf "%s.shift(freq=-%s)"',
    ),
    (
        "a centred window is generated as a trailing one",
        "lib/emit.ml",
        'then "center=True, " else ""',
        'then "" else ""',
    ),
    (
        "a trailing window is generated as a centred one",
        "lib/emit.ml",
        'if String.equal (word mode) "centred"',
        'if String.equal (word mode) "trailing"',
    ),
    (
        "a window is closed on both sides",
        "lib/emit.ml",
        '"%s.rolling(%s, %sclosed=\\"right\\"%s)"',
        '"%s.rolling(%s, %sclosed=\\"both\\"%s)"',
    ),
    (
        "a window is closed on the left, so it leaves out its own row",
        "lib/emit.ml",
        '"%s.rolling(%s, %sclosed=\\"right\\"%s)"',
        '"%s.rolling(%s, %sclosed=\\"left\\"%s)"',
    ),
    (
        "the stream a method is called on is never bracketed",
        "lib/emit.ml",
        "let receiver_strength = 4",
        "let receiver_strength = 0",
    ),
    (
        'generated arithmetic drops brackets on a right operand',
        'lib/emit.ml',
        '(x s) (binop_text op) (y (s + 1))',
        '(x s) (binop_text op) (y s)',
    ),
    (
        "a generated minus sign binds as loosely as subtraction",
        "lib/emit.ml",
        "let neg_strength = 3",
        "let neg_strength = 1",
    ),
    (
        "a whole number keeps its leading zeros in Python",
        "lib/emit.ml",
        "if i < n - 1 && Char.equal text.[i] '0' then first (i + 1) else i",
        "if false && i < n - 1 && Char.equal text.[i] '0' then first (i + 1) else i",
    ),
    (
        "first is generated as last",
        "lib/emit.ml",
        '| "first" -> ".apply(hto_rt.first_valid, raw=True)"',
        '| "first" -> ".apply(hto_rt.last_valid, raw=True)"',
    ),
    (
        "every aggregation is generated as a sum",
        "lib/emit.ml",
        '| "sum" | "mean" | "min" | "max" | "count" -> "." ^ how ^ "()"',
        '| "sum" | "mean" | "min" | "max" | "count" -> ignore how; ".sum()"',
    ),
    (
        "a Python keyword is used as a name unchanged",
        "lib/emit.ml",
        "if List.mem x python_words || List.mem x generated_words || ends_in_underscore then",
        "if List.mem x generated_words || ends_in_underscore then",
    ),
    (
        "a name the generated code uses is not renamed",
        "lib/emit.ml",
        "if List.mem x python_words || List.mem x generated_words || ends_in_underscore then",
        "if List.mem x python_words || ends_in_underscore then",
    ),
    (
        "two source names can become the same Python name",
        "lib/emit.ml",
        "if List.mem x python_words || List.mem x generated_words || ends_in_underscore then",
        "if List.mem x python_words || List.mem x generated_words || (ends_in_underscore && false) then",
    ),
    (
        'a duration bound to another name is forgotten',
        'lib/emit.ml',
        'match Env.find_opt x known with Some ns -> Env.add name.v ns known | None -> known)',
        'match Env.find_opt x known with Some _ -> known | None -> known)',
    ),
    (
        "a bar input is not checked against its grid",
        "lib/emit.ml",
        'let bar = match grid with Event -> "None" | Bar width -> timedelta width in',
        'let bar = match grid with Event -> "None" | Bar _ -> "None" in',
    ),
    (
        "labels are returned as features",
        "lib/emit.ml",
        'Printf.sprintf "        \\"features\\": %s," (outputs parts.features);',
        'Printf.sprintf "        \\"features\\": %s," (outputs parts.labels);',
    ),
    (
        "outputs are returned in reverse order",
        "lib/emit.ml",
        '(List.rev_map (fun n -> Printf.sprintf "\\"%s\\": %s" n (py_name n)) names)',
        '(List.map (fun n -> Printf.sprintf "\\"%s\\": %s" n (py_name n)) names)',
    ),
    (
        "a feature is computed and not returned",
        "lib/emit.ml",
        "        features = name.v :: parts.features;",
        "        features = parts.features;",
    ),
    # --- the runtime module ---
    (
        "first_valid returns a missing first value",
        "runtime/hto_rt.py",
        "    for v in values:\n        if v == v:\n            return v",
        "    for v in values:\n        return v",
    ),
    (
        "last_valid reads the window forwards",
        "runtime/hto_rt.py",
        "    for v in values[::-1]:",
        "    for v in values:",
    ),
    (
        'the runtime skips the grid check',
        'runtime/hto_rt.py',
        '        series = series.set_axis(index)\n    if bar is not None:',
        '        series = series.set_axis(index)\n    if False and bar is not None:',
    ),
    (
        'the runtime accepts a repeated timestamp',
        'runtime/hto_rt.py',
        '(a DatetimeIndex)" % name)\n    if not (index.is_monotonic_increasing and index.is_unique):',
        '(a DatetimeIndex)" % name)\n    if not index.is_monotonic_increasing:',
    ),
    (
        'the runtime accepts timestamps that go backwards',
        'runtime/hto_rt.py',
        '(a DatetimeIndex)" % name)\n    if not (index.is_monotonic_increasing and index.is_unique):',
        '(a DatetimeIndex)" % name)\n    if not index.is_unique:',
    ),
    (
        'the runtime leaves a coarse index as it is',
        'runtime/hto_rt.py',
        '        index = index.as_unit("ns")\n        series = series.set_axis(index)',
        '        index = index\n        series = series.set_axis(index)',
    ),
    # --- bar, asof and zscore: generated ---
    (
        "a start stamp is dropped when generating a bar",
        "lib/emit.ml",
        '| [ st ] when String.equal (word st) "at_start" ->',
        '| [ st ] when false && String.equal (word st) "at_start" ->',
    ),
    (
        "an explicit end stamp is generated as a start stamp",
        "lib/emit.ml",
        '| [ st ] when String.equal (word st) "at_start" ->',
        '| [ st ] when String.equal (word st) "at_end" ->',
    ),
    (
        "a forward asof is generated as a backward one",
        "lib/emit.ml",
        '| [ dir ] when String.equal (word dir) "forward" ->',
        '| [ dir ] when false && String.equal (word dir) "forward" ->',
    ),
    (
        "an explicit backward asof is generated as a forward one",
        "lib/emit.ml",
        '| [ dir ] when String.equal (word dir) "forward" ->',
        '| [ dir ] when String.equal (word dir) "backward" ->',
    ),
    (
        'the two streams of an asof are generated in the wrong order',
        'lib/emit.ml',
        '(a 0) (b 0) direction)',
        '(b 0) (a 0) direction)',
    ),
    (
        'every zscore is generated as expanding',
        'lib/emit.ml',
        '(s 0) (word mode))',
        '(s 0) (ignore mode; "expanding"))',
    ),
    (
        'every zscore is generated as full_sample',
        'lib/emit.ml',
        '(s 0) (word mode))',
        '(s 0) (ignore mode; "full_sample"))',
    ),
    (
        'every bar is generated with the aggregation last',
        'lib/emit.ml',
        '(expr_at env 0 s) width (word how) until',
        '(expr_at env 0 s) width (ignore how; "last") until',
    ),
    # --- bar, asof and zscore: the runtime ---
    (
        "bars are closed on the left",
        "runtime/hto_rt.py",
        'width, closed="right", label=',
        'width, closed="left", label=',
    ),
    (
        "a bar is stamped with its start when the end was asked for",
        "runtime/hto_rt.py",
        'label="right" if stamp == "at_end" else "left"',
        'label="left" if stamp == "at_end" else "right"',
    ),
    (
        "bars are counted from the first row, not from the epoch",
        "runtime/hto_rt.py",
        'origin="epoch"',
        'origin="start"',
    ),
    (
        "a backward asof reads the next row",
        "runtime/hto_rt.py",
        'method="ffill" if direction == "backward" else "bfill"',
        'method="bfill" if direction == "backward" else "ffill"',
    ),
    (
        "asof returns the rows of its second stream",
        "runtime/hto_rt.py",
        "    return b.reindex(a.index, method=",
        "    return a.reindex(b.index, method=",
    ),
    (
        "an expanding zscore uses the whole sample",
        "runtime/hto_rt.py",
        '    if mode == "expanding":\n        so_far = series.expanding(min_periods=1)\n        return',
        '    if mode == "expanding" and False:\n        so_far = series.expanding(min_periods=1)\n        return',
    ),
    (
        "a constant series gets a z-score made of rounding noise",
        "runtime/hto_rt.py",
        "    if len(present) < 2 or min(present) == max(present):",
        "    if len(present) < 2:",
    ),
    (
        "the full-sample spread divides by the number of values",
        "runtime/hto_rt.py",
        "/ (len(present) - 1))",
        "/ len(present))",
    ),
    (
        'any number of bars is attempted',
        'runtime/hto_rt.py',
        '// step + 2\n        if rows > MAX_BARS:',
        '// step + 2\n        if False and rows > MAX_BARS:',
    ),
    (
        "a standard deviation is generated straight from pandas",
        "lib/emit.ml",
        '| "std", _ -> Printf.sprintf "hto_rt.rolling_std(%s)" (window ~counted:true)',
        '| "std", _ -> window ~counted:true ^ ".std()"',
    ),
    (
        "the runtime's standard deviation is used for a mean",
        "lib/emit.ml",
        '| "std", _ -> Printf.sprintf "hto_rt.rolling_std(%s)" (window ~counted:true)\n'
        '          | "count", Some n ->\n'
        '              Printf.sprintf "hto_rt.rolling_count(%s, %s)" (window ~counted:false) n\n'
        '          | (("sum" | "mean") as how), _ ->',
        '| ("std" | "mean"), _ -> Printf.sprintf "hto_rt.rolling_std(%s)" (window ~counted:true)\n'
        '          | "count", Some n ->\n'
        '              Printf.sprintf "hto_rt.rolling_count(%s, %s)" (window ~counted:false) n\n'
        '          | ("sum" as how), _ ->',
    ),
    (
        "a constant window's spread is left to pandas",  # the same text as RESIDUE_BUG
        "runtime/hto_rt.py",
        "    return spread.mask(constant, 0.0)",
        "    return spread",
    ),
    (
        "a window holding one value gets a spread of zero",
        "runtime/hto_rt.py",
        "    constant = (windows.max() == windows.min()) & (windows.count() >= 2)",
        "    constant = windows.max() == windows.min()",
    ),
    (
        "a constant bar's mean is left to rounding",
        "runtime/hto_rt.py",
        "        return result.mask(highest == bars.min(), highest)",
        "        return result",
    ),
    (
        'fill makes a late stream available at once',
        'lib/check.ml',
        '      | Num -> { ty = shaped shape grid lag; known = None; causes = s_info.causes }',
        '      | Num -> { ty = shaped shape grid (ignore lag; Types.Finite 0L); known = None; causes = s_info.causes }',
    ),
    (
        'fill adds a nanosecond to the lag',
        'lib/check.ml',
        '      | Num -> { ty = shaped shape grid lag; known = None; causes = s_info.causes }',
        '      | Num -> { ty = shaped shape grid (Types.lag_add lag 1L); known = None; causes = s_info.causes }',
    ),
    (
        'fill puts its result on the event grid',
        'lib/check.ml',
        '      | Num -> { ty = shaped shape grid lag; known = None; causes = s_info.causes }',
        '      | Num -> { ty = shaped shape (ignore grid; Types.Event) lag; known = None; causes = s_info.causes }',
    ),
    (
        'fill forgets the causes of its stream',
        'lib/check.ml',
        '      | Num -> { ty = shaped shape grid lag; known = None; causes = s_info.causes }',
        '      | Num -> { ty = shaped shape grid lag; known = None; causes = [] }',
    ),
    (
        'fill accepts a duration where its number or stream goes',
        'lib/check.ml',
        '      | Duration | Universe _ ->\n          fail x.loc\n            "the second argument of `fill` must be a number, a stream or a panel, but this is a %s"\n            (Types.kind_name x_info.ty))',
        '      | Duration | Universe _ -> { ty = shaped shape grid lag; known = None; causes = s_info.causes })',
    ),
    (
        'fill accepts extra arguments',
        'lib/check.ml',
        '  let fname = "fill" in\n  match args with\n  | [ s; x ] ->',
        '  let fname = "fill" in\n  match args with\n  | s :: x :: _ ->',
    ),
    (
        'fill reports its second argument as its first',
        'lib/check.ml',
        '      let shape, grid, lag = series_arg ~fname ~position:"first" s s_info in\n      let x_info = expr env x in',
        '      let shape, grid, lag = series_arg ~fname ~position:"second" s s_info in\n      let x_info = expr env x in',
    ),
    (
        'fill always fills with zero',
        'lib/emit.ml',
        'Printf.sprintf "%s.fillna(%s)" (s receiver_strength) (x 0))',
        'Printf.sprintf "%s.fillna(%s)" (s receiver_strength) (ignore x; "0"))',
    ),
    (
        'the stream in a fill is not bracketed',
        'lib/emit.ml',
        'Printf.sprintf "%s.fillna(%s)" (s receiver_strength) (x 0))',
        'Printf.sprintf "%s.fillna(%s)" (s 0) (x 0))',
    ),
    (
        'fill carries the last value forward before it fills',
        'lib/emit.ml',
        'Printf.sprintf "%s.fillna(%s)" (s receiver_strength) (x 0))',
        'Printf.sprintf "%s.ffill().fillna(%s)" (s receiver_strength) (x 0))',
    ),
    (
        'fill reads the next value where one is missing',
        'lib/emit.ml',
        'Printf.sprintf "%s.fillna(%s)" (s receiver_strength) (x 0))',
        'Printf.sprintf "%s.bfill().fillna(%s)" (s receiver_strength) (x 0))',
    ),
    (
        'a minimum count makes a centred window available at once',
        'lib/check.ml',
        'let lag = if centred then Types.lag_add lag reach else lag in',
        'let lag = if centred && least = [] then Types.lag_add lag reach else lag in',
    ),
    (
        'a minimum count of zero is accepted',
        'lib/check.ml',
        "(not (String.contains text '.')) && digits >= 1 && digits <= 9",
        "(not (String.contains text '.')) && digits >= 0 && digits <= 9",
    ),
    (
        'a minimum count may have a decimal point',
        'lib/check.ml',
        "(not (String.contains text '.')) && digits >= 1 && digits <= 9",
        'digits >= 1 && digits <= 9',
    ),
    (
        'a minimum count may be ten digits long',
        'lib/check.ml',
        "(not (String.contains text '.')) && digits >= 1 && digits <= 9",
        "(not (String.contains text '.')) && digits >= 1 && digits <= 10",
    ),
    (
        'a minimum count may be a name',
        'lib/check.ml',
        '    | Number text -> whole_and_in_range text\n    | Var _ | Duration _ | Neg _ | Binop _ | Call _ -> false',
        '    | Number text -> whole_and_in_range text\n    | Var _ -> true\n    | Duration _ | Neg _ | Binop _ | Call _ -> false',
    ),
    (
        'a minimum count is not checked at all',
        'lib/check.ml',
        '      List.iter (min_count_arg ~fname) least;',
        '      ignore (min_count_arg ~fname, least);',
    ),
    (
        'rolling takes a sixth argument',
        'lib/check.ml',
        'least when List.compare_length_with least 1 <= 0',
        'least when List.compare_length_with least 2 <= 0',
    ),
    (
        'a fill from a stream keeps the lag of its first stream',
        'lib/check.ml',
        '              ty = shaped (wider shape x_shape) grid (Types.lag_max lag x_lag);',
        '              ty = shaped (wider shape x_shape) grid (ignore x_lag; lag);',
    ),
    (
        'a fill from a stream takes the earlier of the two lags',
        'lib/check.ml',
        '              ty = shaped (wider shape x_shape) grid (Types.lag_max lag x_lag);',
        '              ty = shaped (wider shape x_shape) grid (if Types.lag_le lag x_lag then lag else x_lag);',
    ),
    (
        'a fill from a stream keeps the causes of its first stream only',
        'lib/check.ml',
        '              causes = later_causes lag s_info.causes x_lag x_info.causes;',
        '              causes = s_info.causes;',
    ),
    (
        'a fill from a stream on another grid is accepted',
        'lib/check.ml',
        '          if not (Types.grid_equal grid x_grid) then',
        '          if false && not (Types.grid_equal grid x_grid) then',
    ),
    (
        'a minimum count is left out of the generated window',
        'lib/emit.ml',
        '(match least with Some n when counted -> ", min_periods=" ^ n | _ -> "")',
        '(match least with Some n when counted -> ignore n; "" | _ -> "")',
    ),
    (
        'a minimum count is generated one too high',
        'lib/emit.ml',
        '(match least with Some n when counted -> ", min_periods=" ^ n | _ -> "")',
        '(match least with Some n when counted -> ", min_periods=" ^ n ^ " + 1" | _ -> "")',
    ),
    (
        'a count is held to a minimum number of rows, as pandas does it',
        'lib/emit.ml',
        '          | "count", Some n ->\n              Printf.sprintf "hto_rt.rolling_count(%s, %s)" (window ~counted:false) n',
        '          | "count", Some _ -> window ~counted:true ^ aggregate "count"',
    ),
    (
        'a standard deviation ignores its minimum count',
        'lib/emit.ml',
        '| "std", _ -> Printf.sprintf "hto_rt.rolling_std(%s)" (window ~counted:true)',
        '| "std", _ -> Printf.sprintf "hto_rt.rolling_std(%s)" (window ~counted:false)',
    ),
    (
        'a count needs more than its minimum',
        'runtime/hto_rt.py',
        '    return present.where(present >= at_least)',
        '    return present.where(present > at_least)',
    ),
    (
        'a count below its minimum is zero and not missing',
        'runtime/hto_rt.py',
        '    return present.where(present >= at_least)',
        '    return present.where(present >= at_least, 0.0)',
    ),
    (
        'Panel is not a keyword',
        'lib/lexer.mll',
        '  | "Panel" -> Some PANEL\n',
        '',
    ),
    (
        'the Universe keyword is spelled without its capital',
        'lib/lexer.mll',
        '  | "Universe" -> Some UNIVERSE',
        '  | "universe" -> Some UNIVERSE',
    ),
    (
        'a panel type is read as a stream type',
        'lib/parser.mly',
        '      { TPanel (g, d) }',
        '      { TStream (g, d) }',
    ),
    (
        'a universe type is read as a panel type',
        'lib/parser.mly',
        '      { TUniverse (g, d) }',
        '      { TPanel (g, d) }',
    ),
    (
        'a panel type is printed back as a stream type',
        'lib/print.ml',
        'Printf.sprintf "Panel[%s, lag %s]" (grid_to_string g) (Duration.to_string lag)',
        'Printf.sprintf "Stream[%s, lag %s]" (grid_to_string g) (Duration.to_string lag)',
    ),
    (
        'a declared panel is checked as a stream',
        'lib/types.ml',
        '  | TPanel (g, lag) -> Panel (grid_of_ast g, Finite lag)',
        '  | TPanel (g, lag) -> Stream (grid_of_ast g, Finite lag)',
    ),
    (
        'a panel is reported with the word Stream',
        'lib/types.ml',
        '  | Panel (g, l) -> Printf.sprintf "Panel[%s, lag %s]"',
        '  | Panel (g, l) -> Printf.sprintf "Stream[%s, lag %s]"',
    ),
    (
        'a panel is called a stream in messages',
        'lib/types.ml',
        '  | Panel _ -> "panel"',
        '  | Panel _ -> "stream"',
    ),
    (
        'a stream beside a panel stays a stream',
        'lib/check.ml',
        '  match (a, b) with One, One -> One | (One | Each | Members), _ -> Each',
        '  match (a, b) with One, _ -> One | (Each | Members), _ -> Each',
    ),
    (
        'two panels combined give a stream',
        'lib/check.ml',
        '  match (a, b) with One, One -> One | (One | Each | Members), _ -> Each',
        '  match (a, b) with One, One | Each, Each -> One | (One | Each | Members), _ -> Each',
    ),
    (
        'a function of a panel gives a stream',
        'lib/check.ml',
        '  | Each -> Panel (grid, lag)',
        '  | Each -> Stream (grid, lag)',
    ),
    (
        'a moved universe becomes a panel',
        'lib/check.ml',
        '  | Members -> Universe (grid, lag)',
        '  | Members -> Panel (grid, lag)',
    ),
    (
        'a universe is accepted wherever a series is',
        'lib/check.ml',
        '  | Num | Duration | Universe _ ->\n      fail a.loc "the %s argument of `%s` must be a stream or a panel, but this is a %s" position',
        '  | Universe (grid, lag) -> (Each, grid, lag)\n  | Num | Duration ->\n      fail a.loc "the %s argument of `%s` must be a stream or a panel, but this is a %s" position',
    ),
    (
        'a universe on the left of an operator is reported at the right',
        'lib/check.ml',
        '    | Universe _, _ -> fail l.loc "a universe cannot be used in arithmetic"',
        '    | Universe _, _ -> fail r.loc "a universe cannot be used in arithmetic"',
    ),
    (
        'a universe is reported ahead of a duration in arithmetic',
        'lib/check.ml',
        '    | Duration, _ -> fail l.loc "a Duration cannot be used in arithmetic"\n    | _, Duration -> fail r.loc "a Duration cannot be used in arithmetic"\n    | Universe _, _ -> fail l.loc "a universe cannot be used in arithmetic"\n    | _, Universe _ -> fail r.loc "a universe cannot be used in arithmetic"',
        '    | Universe _, _ -> fail l.loc "a universe cannot be used in arithmetic"\n    | _, Universe _ -> fail r.loc "a universe cannot be used in arithmetic"\n    | Duration, _ -> fail l.loc "a Duration cannot be used in arithmetic"\n    | _, Duration -> fail r.loc "a Duration cannot be used in arithmetic"',
    ),
    (
        'a universe can be negated',
        'lib/check.ml',
        '      | Universe _ -> fail a.loc "a universe cannot be used in arithmetic")',
        '      | Universe _ -> a_info)',
    ),
    (
        'a universe may be a feature or a label',
        'lib/check.ml',
        '  | Num | Duration | Universe _ ->\n      fail body.loc',
        '  | Universe _ -> ignore what\n  | Num | Duration ->\n      fail body.loc',
    ),
    (
        'a universe may sit on the event grid',
        'lib/check.ml',
        '  | TUniverse (Event, _) -> fail t.loc "a universe needs a bar grid, such as `bar 1min`"\n',
        '',
    ),
    (
        'shift and lead refuse a universe',
        'lib/check.ml',
        '  | Universe (grid, lag) -> (Members, grid, lag)\n  | Num | Duration ->',
        '  | Num | Duration | Universe _ ->',
    ),
    (
        'a panel annotation accepts a stream',
        'lib/check.ml',
        '  | Panel (declared_grid, declared_lag), Panel (grid, lag)\n',
        '  | Panel (declared_grid, declared_lag), (Panel (grid, lag) | Stream (grid, lag))\n',
    ),
    (
        'a panel input declared late is not a cause',
        'lib/check.ml',
        '        | (Stream (grid, lag) | Panel (grid, lag) | Universe (grid, lag))\n',
        '        | (Stream (grid, lag) | Universe (grid, lag))\n',
    ),
    (
        'fill takes a universe where its number goes',
        'lib/check.ml',
        '      | Duration | Universe _ ->\n          fail x.loc',
        '      | Universe _ -> { ty = shaped shape grid lag; known = None; causes = s_info.causes }\n      | Duration ->\n          fail x.loc',
    ),
    (
        'across forgets the lag of its universe',
        'lib/check.ml',
        'ty = shaped shape grid (Types.lag_max p_lag u_lag);',
        'ty = shaped shape grid p_lag;',
    ),
    (
        'across forgets the lag of its panel',
        'lib/check.ml',
        'ty = shaped shape grid (Types.lag_max p_lag u_lag);',
        'ty = shaped shape grid u_lag;',
    ),
    (
        'across forgets the causes of its universe',
        'lib/check.ml',
        'causes = later_causes p_lag p_info.causes u_lag u_info.causes;',
        'causes = p_info.causes;',
    ),
    (
        'across forgets the causes of its panel',
        'lib/check.ml',
        'causes = later_causes p_lag p_info.causes u_lag u_info.causes;',
        'causes = u_info.causes;',
    ),
    (
        'across lists the causes of both sides whichever is later',
        'lib/check.ml',
        'causes = later_causes p_lag p_info.causes u_lag u_info.causes;',
        'causes = p_info.causes @ u_info.causes;',
    ),
    (
        'every across gives a panel',
        'lib/check.ml',
        'let shape = if List.mem how collapsing then One else Each in',
        'let shape = if List.mem how [] then One else Each in',
    ),
    (
        'every across gives a stream',
        'lib/check.ml',
        'let shape = if List.mem how collapsing then One else Each in',
        'let shape = if List.mem how across_modes then One else Each in',
    ),
    (
        'an across count gives a panel',
        'lib/check.ml',
        'let collapsing = [ "mean"; "sum"; "count" ]',
        'let collapsing = [ "mean"; "sum" ]',
    ),
    (
        'an across demean gives a stream',
        'lib/check.ml',
        'let collapsing = [ "mean"; "sum"; "count" ]',
        'let collapsing = [ "mean"; "sum"; "count"; "demean" ]',
    ),
    (
        'across does not compare the two grids',
        'lib/check.ml',
        '      if not (Types.grid_equal grid u_grid) then\n        fail e.loc\n          "the panel and the universe',
        '      if false then\n        fail e.loc\n          "the panel and the universe',
    ),
    (
        'across names the two grids the wrong way round',
        'lib/check.ml',
        '          (Types.grid_to_string grid) (Types.grid_to_string u_grid);',
        '          (Types.grid_to_string u_grid) (Types.grid_to_string grid);',
    ),
    (
        'across reports mismatched grids at the panel',
        'lib/check.ml',
        '        fail e.loc\n          "the panel and the universe',
        '        fail p.loc\n          "the panel and the universe',
    ),
    (
        'across checks its universe before its panel',
        'lib/check.ml',
        '      let grid, p_lag = panel_arg ~fname ~position:"first" p p_info in\n      let u_grid, u_lag = universe_arg ~fname ~position:"second" u u_info in',
        '      let u_grid, u_lag = universe_arg ~fname ~position:"second" u u_info in\n      let grid, p_lag = panel_arg ~fname ~position:"first" p p_info in',
    ),
    (
        'across reads its universe before its panel',
        'lib/check.ml',
        '      let p_info = expr env p in\n      let u_info = expr env u in\n      let grid, p_lag',
        '      let u_info = expr env u in\n      let p_info = expr env p in\n      let grid, p_lag',
    ),
    (
        'across checks its mode before its grids',
        'lib/check.ml',
        '      if not (Types.grid_equal grid u_grid) then\n        fail e.loc\n          "the panel and the universe in `across` are on different grids, `%s` and `%s`: bring \\\n           the panel to the universe\'s grid with `bar` first"\n          (Types.grid_to_string grid) (Types.grid_to_string u_grid);\n      let how = word_arg ~fname ~position:"third" ~what:"an across mode" across_modes how in',
        '      let how = word_arg ~fname ~position:"third" ~what:"an across mode" across_modes how in\n      if not (Types.grid_equal grid u_grid) then\n        fail e.loc\n          "the panel and the universe in `across` are on different grids, `%s` and `%s`: bring \\\n           the panel to the universe\'s grid with `bar` first"\n          (Types.grid_to_string grid) (Types.grid_to_string u_grid);',
    ),
    (
        'across miscounts its arguments in the message',
        'lib/check.ml',
        '(a panel, a universe and an across mode), but got %d"\n        (List.length args)',
        '(a panel, a universe and an across mode), but got %d"\n        (List.length args - 1)',
    ),
    (
        'median is an across mode',
        'lib/check.ml',
        'let across_modes = [ "rank"; "demean"; "zscore"; "mean"; "sum"; "count" ]',
        'let across_modes = [ "rank"; "demean"; "zscore"; "mean"; "sum"; "count"; "median" ]',
    ),
    (
        'zscore is not an across mode',
        'lib/check.ml',
        'let across_modes = [ "rank"; "demean"; "zscore"; "mean"; "sum"; "count" ]',
        'let across_modes = [ "rank"; "demean"; "mean"; "sum"; "count" ]',
    ),
    (
        'a stream may stand where a panel is needed',
        'lib/check.ml',
        '  | Panel (grid, lag) -> (grid, lag)\n  | Num | Duration | Stream _ | Universe _ ->\n      fail a.loc "the %s argument of `%s` must be a panel',
        '  | Panel (grid, lag) | Stream (grid, lag) -> (grid, lag)\n  | Num | Duration | Universe _ ->\n      fail a.loc "the %s argument of `%s` must be a panel',
    ),
    (
        'a panel may stand where a universe is needed',
        'lib/check.ml',
        '  | Universe (grid, lag) -> (grid, lag)\n  | Num | Duration | Stream _ | Panel _ ->\n      fail a.loc "the %s argument of `%s` must be a universe',
        '  | Universe (grid, lag) | Panel (grid, lag) -> (grid, lag)\n  | Num | Duration | Stream _ ->\n      fail a.loc "the %s argument of `%s` must be a universe',
    ),
    (
        'a universe may be built from an event panel',
        'lib/check.ml',
        '  | Bar _ -> (grid, lag)\n  | Event ->\n      fail a.loc "`%s` needs a panel on a bar grid, and this one is on the event grid: use `bar` first"\n        fname',
        '  | Bar _ -> (grid, lag)\n  | Event -> (grid, lag)',
    ),
    (
        'present gives a universe that is known at once',
        'lib/check.ml',
        '      { ty = Universe (grid, lag); known = None; causes = p_info.causes }\n  | _ -> fail e.loc "`present` takes',
        '      { ty = Universe (grid, (ignore lag; Types.zero)); known = None; causes = p_info.causes }\n  | _ -> fail e.loc "`present` takes',
    ),
    (
        'present forgets the causes of its panel',
        'lib/check.ml',
        '      { ty = Universe (grid, lag); known = None; causes = p_info.causes }\n  | _ -> fail e.loc "`present` takes',
        '      { ty = Universe (grid, lag); known = None; causes = [] }\n  | _ -> fail e.loc "`present` takes',
    ),
    (
        'present miscounts its arguments in the message',
        'lib/check.ml',
        '"`present` takes 1 argument (a panel), but got %d" (List.length args)',
        '"`present` takes 1 argument (a panel), but got %d" (List.length args + 1)',
    ),
    (
        'top gives a universe that is known at once',
        'lib/check.ml',
        '      { ty = Universe (grid, lag); known = None; causes = p_info.causes }\n  | _ ->\n      fail e.loc "`top` takes',
        '      { ty = Universe (grid, (ignore lag; Types.zero)); known = None; causes = p_info.causes }\n  | _ ->\n      fail e.loc "`top` takes',
    ),
    (
        'top forgets the causes of its panel',
        'lib/check.ml',
        '      { ty = Universe (grid, lag); known = None; causes = p_info.causes }\n  | _ ->\n      fail e.loc "`top` takes',
        '      { ty = Universe (grid, lag); known = None; causes = [] }\n  | _ ->\n      fail e.loc "`top` takes',
    ),
    (
        'top does not check its count',
        'lib/check.ml',
        '      whole_count ~fname ~position:"second" ~what:"a count of symbols" ~example:"100" n;',
        '      ignore n;',
    ),
    (
        'top checks its count before its panel',
        'lib/check.ml',
        '      let grid, lag = bar_panel_arg ~fname p p_info in\n      whole_count ~fname ~position:"second" ~what:"a count of symbols" ~example:"100" n;',
        '      whole_count ~fname ~position:"second" ~what:"a count of symbols" ~example:"100" n;\n      let grid, lag = bar_panel_arg ~fname p p_info in',
    ),
    (
        'top calls its count the third argument',
        'lib/check.ml',
        'whole_count ~fname ~position:"second" ~what:"a count of symbols"',
        'whole_count ~fname ~position:"third" ~what:"a count of symbols"',
    ),
    (
        'ever gives a universe as late as its panel, like present',
        'lib/check.ml',
        '      let grid, _ = bar_panel_arg ~fname p p_info in\n      {\n        ty = Universe (grid, Types.Future);',
        '      let grid, lag = bar_panel_arg ~fname p p_info in\n      {\n        ty = Universe (grid, lag);',
    ),
    (
        'ever is treated as present',
        'lib/check.ml',
        '| "ever" -> ever env e f args',
        '| "ever" -> ignore ever; present env e args',
    ),
    (
        'ever forgets the causes of its panel',
        'lib/check.ml',
        '        causes =\n          p_info.causes\n          @ [\n              {\n                line = cause_line f.loc "ever(...)"',
        '        causes =\n          []\n          @ [\n              {\n                line = cause_line f.loc "ever(...)"',
    ),
    (
        'ever is not listed as a cause',
        'lib/check.ml',
        '          p_info.causes\n          @ [\n              {\n                line = cause_line f.loc "ever(...)" "uses the whole sample";\n                hint = "use `present`, which lists the symbols that have a value at each bar";\n              };\n            ];',
        '          p_info.causes\n          @ (ignore f; []);',
    ),
    (
        'the cause for ever points at its argument',
        'lib/check.ml',
        'line = cause_line f.loc "ever(...)" "uses the whole sample";',
        'line = cause_line (ignore f; p.loc) "ever(...)" "uses the whole sample";',
    ),
    (
        'the hint for ever suggests top',
        'lib/check.ml',
        'hint = "use `present`, which lists the symbols that have a value at each bar";',
        'hint = "use `top`, which lists the symbols that have a value at each bar";',
    ),
    (
        'ever may read an event panel',
        'lib/check.ml',
        '      let grid, _ = bar_panel_arg ~fname p p_info in',
        '      let grid, _ = panel_arg ~fname ~position:"first" p p_info in',
    ),
    (
        'across is missing from the list of functions in the hint',
        'lib/check.ml',
        '             `zscore`, `minmax`, `ewm`, `fill`, `across`, `present`, `top` and `ever`"',
        '             `zscore`, `minmax`, `ewm`, `fill`, `present`, `top` and `ever`"',
    ),
    (
        'a number on the left of a panel is put on its right',
        'lib/emit.ml',
        '(body (plain a) (fun _ -> one_))',
        '(body (fun _ -> one_) (plain a))',
    ),
    (
        'the two sides of a pairing are generated in the wrong order',
        'lib/emit.ml',
        'Printf.sprintf "hto_rt.pair(%s, %s, lambda %s, %s: %s)" (expr_at env 0 a) (expr_at env 0 b)',
        'Printf.sprintf "hto_rt.pair(%s, %s, lambda %s, %s: %s)" (expr_at env 0 b) (expr_at env 0 a)',
    ),
    (
        'a leading minus on a panel is dropped',
        'lib/emit.ml',
        '| KPanel -> over env a (fun s -> "-" ^ s neg_strength)',
        '| KPanel -> over env a (fun s -> s neg_strength)',
    ),
    (
        'a universe is moved the wrong way',
        'lib/emit.ml',
        'Printf.sprintf "hto_rt.move(%s, %s)" (expr_at env 0 s) by',
        'Printf.sprintf "hto_rt.move(%s, -%s)" (expr_at env 0 s) by',
    ),
    (
        'a universe is not moved at all',
        'lib/emit.ml',
        'Printf.sprintf "hto_rt.move(%s, %s)" (expr_at env 0 s) by',
        'Printf.sprintf "hto_rt.move(%s, 0 * %s)" (expr_at env 0 s) by',
    ),
    (
        'every across is generated as a rank',
        'lib/emit.ml',
        '(expr_at env 0 p) (expr_at env 0 u) (word how)',
        '(expr_at env 0 p) (expr_at env 0 u) (ignore how; "rank")',
    ),
    (
        'present is generated as ever',
        'lib/emit.ml',
        '| ("present" | "ever"), [ p ] -> Printf.sprintf "hto_rt.%s(%s)" f.v (expr_at env 0 p)',
        '| ("present" | "ever"), [ p ] -> Printf.sprintf "hto_rt.%s(%s)" "ever" (expr_at env 0 p)',
    ),
    (
        'ever is generated as present',
        'lib/emit.ml',
        '| ("present" | "ever"), [ p ] -> Printf.sprintf "hto_rt.%s(%s)" f.v (expr_at env 0 p)',
        '| ("present" | "ever"), [ p ] -> Printf.sprintf "hto_rt.%s(%s)" "present" (expr_at env 0 p)',
    ),
    (
        'top is generated with a count of one',
        'lib/emit.ml',
        '(expr_at env 0 p) (number n)',
        '(expr_at env 0 p) (ignore n; "1")',
    ),
    (
        'the generator takes an across count for a panel',
        'lib/emit.ml',
        'let collapsing = [ "mean"; "sum"; "count" ]',
        'let collapsing = [ "mean"; "sum" ]',
    ),
    (
        'the generator takes the kind of two series from the first',
        'lib/emit.ml',
        '| ("asof" | "fill"), a :: b :: _ -> wider (kind_of env a) (kind_of env b)',
        '| ("asof" | "fill"), a :: _ :: _ -> kind_of env a',
    ),
    (
        'a panel input is not checked on the way in',
        'lib/emit.ml',
        '| Panel (grid, _) -> check "panel" grid :: parts.checks',
        '| Panel _ -> parts.checks',
    ),
    (
        'a universe input is not checked on the way in',
        'lib/emit.ml',
        '| Universe (grid, _) -> check "universe" grid :: parts.checks',
        '| Universe _ -> parts.checks',
    ),
    (
        "a lambda's name can capture a name from the program",
        'lib/emit.ml',
        'let one_ = "s_"',
        'let one_ = "s"',
    ),
    (
        "a panel's bars stop at each symbol's own last row",
        'runtime/hto_rt.py',
        '    ahead = (last_end - first_end) // step - (len(bars) - 1)\n    if ahead > 0:',
        '    ahead = 0\n    if ahead > 0:',
    ),
    (
        "a panel's bars run one bar past the end of the panel",
        'runtime/hto_rt.py',
        '    ahead = (last_end - first_end) // step - (len(bars) - 1)\n    if ahead > 0:',
        '    ahead = (last_end - first_end) // step - (len(bars) - 2)\n    if ahead > 0:',
    ),
    (
        'a bar added to reach the end of the panel has no count',
        'runtime/hto_rt.py',
        '    empty = 0.0 if how == "count" else np.nan',
        '    empty = np.nan',
    ),
    (
        'a bar added to reach the end of the panel is zero whatever the aggregation',
        'runtime/hto_rt.py',
        '    empty = 0.0 if how == "count" else np.nan',
        '    empty = 0.0',
    ),
    (
        'a stream beside a panel is read from its start',
        'runtime/hto_rt.py',
        '    return stream[stream.index >= other.index[0]]',
        '    return stream',
    ),
    (
        "a stream beside a panel loses the row at the symbol's first row",
        'runtime/hto_rt.py',
        '    return stream[stream.index >= other.index[0]]',
        '    return stream[stream.index > other.index[0]]',
    ),
    (
        'two panels keep only the symbols both have',
        'runtime/hto_rt.py',
        '        for k in sorted(set(a) | set(b)):',
        '        for k in sorted(set(a) & set(b)):',
    ),
    (
        'present lists a symbol wherever it has a row',
        'runtime/hto_rt.py',
        '    return {k: stream.index[stream.notna().to_numpy()] for k, stream in panel.items()}',
        '    return {k: stream.index for k, stream in panel.items()}',
    ),
    (
        'ever lists a symbol that never has a value',
        'runtime/hto_rt.py',
        '    return {k: bars if stream.notna().any() else bars[:0] for k, stream in panel.items()}',
        '    return {k: bars for k, stream in panel.items()}',
    ),
    (
        'top takes every symbol level with the last place',
        'runtime/hto_rt.py',
        '                chosen = valid[order]',
        '                chosen = valid[row[valid] >= row[valid][order[-1]]]',
    ),
    (
        'top takes the smallest values',
        'runtime/hto_rt.py',
        'order = np.argsort(-row[valid], kind="stable")[:n]',
        'order = np.argsort(row[valid], kind="stable")[:n]',
    ),
    (
        'top takes one symbol too few',
        'runtime/hto_rt.py',
        'order = np.argsort(-row[valid], kind="stable")[:n]',
        'order = np.argsort(-row[valid], kind="stable")[:n - 1]',
    ),
    (
        'a universe is moved earlier where it should be later',
        'runtime/hto_rt.py',
        '    return {k: bars + by for k, bars in universe.items()}',
        '    return {k: bars - by for k, bars in universe.items()}',
    ),
    (
        'across compares every symbol, member or not',
        'runtime/hto_rt.py',
        '                    m = mem_list[j][lo:hi]',
        '                    m = np.ones(hi - lo, dtype=bool)',
    ),
    (
        'across drops the rows of a symbol outside the group',
        'runtime/hto_rt.py',
        'by_col = {cols[j]: pd.Series(out_arrays[j], index=panel[cols[j]].index, dtype="float64") for j in range(ncols)}',
        'by_col = {cols[j]: pd.Series(out_arrays[j], index=panel[cols[j]].index, dtype="float64")[mem_list[j]] for j in range(ncols)}',
    ),
    (
        'an across rank runs from 1/n to 1',
        'runtime/hto_rt.py',
        '        result = place.sub(1).div(size - 1, axis=0)',
        '        result = place.div(size, axis=0)',
    ),
    (
        'an across rank of one symbol is zero',
        'runtime/hto_rt.py',
        '        result = result.mask(group.notna().mul(size == 1, axis=0), 0.5)',
        '        result = result.mask(group.notna().mul(size == 1, axis=0), 0.0)',
    ),
    (
        'the mean of a level group is left to rounding',
        'runtime/hto_rt.py',
        '    mean = group.mean(axis=1).mask(highest == lowest, highest)',
        '    mean = group.mean(axis=1)',
    ),
    (
        'the spread of a level group is left to rounding',
        'runtime/hto_rt.py',
        '            spread = group.std(axis=1).mask((highest == lowest) & (size >= 2), 0.0)',
        '            spread = group.std(axis=1)',
    ),
    (
        'an across sum over nobody is zero',
        'runtime/hto_rt.py',
        'group.sum(axis=1, min_count=1)',
        'group.sum(axis=1)',
    ),
    (
        'an across count counts members, with a value or not',
        'runtime/hto_rt.py',
        '    size = group.count(axis=1)',
        '    size = member.sum(axis=1)',
    ),
    (
        'a panel may have a symbol that is not a string',
        'runtime/hto_rt.py',
        '    for symbol in panel:\n        if not isinstance(symbol, str):',
        '    for symbol in panel:\n        if False:',
    ),
    (
        'a universe off its grid is accepted',
        'runtime/hto_rt.py',
        '        off_grid = index.asi8 % width != 0\n        if off_grid.any():\n            raise ValueError(\n                "input `%s[%r]` is declared',
        '        off_grid = index.asi8 % width != 0\n        if False:\n            raise ValueError(\n                "input `%s[%r]` is declared',
    ),
    (
        'a universe with bars out of order is accepted',
        'runtime/hto_rt.py',
        '        if not (index.is_monotonic_increasing and index.is_unique):\n            raise ValueError("input `%s[%r]` must',
        '        if False:\n            raise ValueError("input `%s[%r]` must',
    ),
    (
        "a panel's bars are generated with the aggregation last",
        'lib/emit.ml',
        '            (word how)\n            (bound_text (bound_of env s))',
        '            (ignore how; "last")\n            (bound_text (bound_of env s))',
    ),
    (
        'a shift is left out of how far a panel reaches',
        'lib/emit.ml',
        '| "shift", [ s; d ] -> moved (duration_value env.known d) (bound_of env s)',
        '| "shift", [ s; _ ] -> bound_of env s',
    ),
    (
        'a lead is left out of how far a panel reaches',
        'lib/emit.ml',
        '| "lead", [ s; d ] -> moved (Int64.neg (duration_value env.known d)) (bound_of env s)',
        '| "lead", [ s; _ ] -> bound_of env s',
    ),
    (
        'a bar is left out of how far a panel reaches',
        'lib/emit.ml',
        '          List.map (fun r -> Barred (r, width, at_start)) (bound_of env s)',
        '          ignore (width, at_start);\n          bound_of env s',
    ),
    (
        'two series reach only as far as the first',
        'lib/emit.ml',
        '| Binop (_, a, b) -> latest (bound_of env a) (bound_of env b)\n  | Call (f, args) -> (\n      match (f.v, args) with\n      | "shift", [ s; d ] -> moved',
        '| Binop (_, a, b) -> ignore b; bound_of env a\n  | Call (f, args) -> (\n      match (f.v, args) with\n      | "shift", [ s; d ] -> moved',
    ),
    (
        'the end of the sample is read from the streams alone',
        'lib/emit.ml',
        '        | Stream _ | Panel _ -> param :: parts.series_params\n        | Num | Duration | Universe _ -> parts.series_params',
        '        | Stream _ -> param :: parts.series_params\n        | Num | Duration | Universe _ | Panel _ -> parts.series_params',
    ),
    (
        'the end of the sample is the earliest last row, not the latest',
        'runtime/hto_rt.py',
        '                if latest is None or index[-1] > latest:',
        '                if latest is None or index[-1] < latest:',
    ),
    (
        'the end of the sample passes over panels',
        'runtime/hto_rt.py',
        '        streams = value.values() if isinstance(value, dict) else [value]\n        for stream in streams:\n            index = getattr',
        '        streams = [value]\n        for stream in streams:\n            index = getattr',
    ),
    (
        'how far a bar reaches is rounded down to a bar',
        'runtime/hto_rt.py',
        '    ahead = -(-moment.value // step) * step - moment.value',
        '    ahead = (moment.value // step) * step - moment.value',
    ),
    (
        'a bar stamped at its start reaches as far as one stamped at its end',
        'runtime/hto_rt.py',
        '    if stamp == "at_start":\n        ahead -= step\n    return moment',
        '    return moment',
    ),
    (
        'a panel with no symbols is accepted',
        'runtime/hto_rt.py',
        '    if not panel:\n        # With no symbol',
        '    if False:\n        # With no symbol',
    ),
    (
        'a panel cuts a stream it only reads',
        'lib/emit.ml',
        '  | KPanel, KStream when reads ->',
        '  | KPanel, KStream when reads && false ->',
    ),
    (
        "a stream that a panel only reads is cut at the symbol's first row",
        'runtime/hto_rt.py',
        '    return {k: f(one, stream) for k, one in panel.items()}',
        '    return {k: f(one, _since(stream, one)) for k, one in panel.items()}',
    ),
    (
        "bars run to the earliest of several moments, not the latest",
        "runtime/hto_rt.py",
        "    return max(known) if known else None",
        "    return min(known) if known else None",
    ),
    (
        "the count in `top` keeps its leading zeros",
        "lib/emit.ml",
        'Printf.sprintf "hto_rt.top(%s, %s)" (expr_at env 0 p) (number n)',
        'Printf.sprintf "hto_rt.top(%s, %s)" (expr_at env 0 p) n',
    ),
    # --- minmax ---
    (
        "minmax is checked under the name zscore",
        "lib/check.ml",
        '| "minmax" -> scaled "minmax" env e f args',
        '| "minmax" -> scaled "zscore" env e f args',
    ),
    (
        "zscore is checked under the name minmax",
        "lib/check.ml",
        '| "zscore" -> scaled "zscore" env e f args',
        '| "zscore" -> scaled "minmax" env e f args',
    ),
    (
        "the cause of a full-sample minmax names zscore",
        "lib/check.ml",
        'cause_line f.loc (fname ^ "(..., full_sample)")',
        'cause_line f.loc ("zscore" ^ "(..., full_sample)")',
    ),
    (
        "minmax is missing from the list of functions in the hint",
        "lib/check.ml",
        "`asof`, \\\n             `zscore`, `minmax`, `ewm`, `fill`,",
        "`asof`, \\\n             `zscore`, `ewm`, `fill`,",
    ),
    (
        "a minmax of a panel is generated as if it were of a stream",
        "lib/emit.ml",
        '| ("shift" | "lead" | "rolling" | "bar" | "zscore" | "minmax" | "ewm"), s :: _ -> kind_of env s',
        '| ("shift" | "lead" | "rolling" | "bar" | "zscore" | "ewm"), s :: _ -> kind_of env s',
    ),
    (
        "a minmax forgets where the bars under it end",
        "lib/emit.ml",
        '| ("rolling" | "zscore" | "minmax" | "ewm"), s :: _ -> bound_of env s',
        '| ("rolling" | "zscore" | "ewm"), s :: _ -> bound_of env s',
    ),
    (
        "every minmax is generated as a zscore",
        "lib/emit.ml",
        'Printf.sprintf "hto_rt.%s(%s, \\"%s\\")" f (s 0) (word mode))',
        'Printf.sprintf "hto_rt.%s(%s, \\"%s\\")" (ignore f; "zscore") (s 0) (word mode))',
    ),
    (
        "every zscore is generated as a minmax",
        "lib/emit.ml",
        'Printf.sprintf "hto_rt.%s(%s, \\"%s\\")" f (s 0) (word mode))',
        'Printf.sprintf "hto_rt.%s(%s, \\"%s\\")" (ignore f; "minmax") (s 0) (word mode))',
    ),
    (
        "an expanding minmax uses the whole sample",
        "runtime/hto_rt.py",
        '    if mode == "expanding":\n        so_far = series.expanding(min_periods=1)\n        low, high',
        '    if mode == "expanding" and False:\n        so_far = series.expanding(min_periods=1)\n        low, high',
    ),
    (
        "a full-sample minmax uses the rows so far",
        "runtime/hto_rt.py",
        '    if mode == "expanding":\n        so_far = series.expanding(min_periods=1)\n        low, high',
        '    if True:\n        so_far = series.expanding(min_periods=1)\n        low, high',
    ),
    (
        "an expanding minmax takes its smallest value from the whole sample",
        "runtime/hto_rt.py",
        "low, high = so_far.min(), so_far.max()",
        "low, high = series.min(), so_far.max()",
    ),
    (
        "an expanding minmax takes its largest value from the whole sample",
        "runtime/hto_rt.py",
        "low, high = so_far.min(), so_far.max()",
        "low, high = so_far.min(), series.max()",
    ),
    (
        "a minmax is not divided by its range",
        "runtime/hto_rt.py",
        "    return (series - low) / (high - low)",
        "    return series - low",
    ),
    (
        "a minmax measures down from the largest value",
        "runtime/hto_rt.py",
        "    return (series - low) / (high - low)",
        "    return (high - series) / (high - low)",
    ),
    (
        "a minmax with no range is zero and not missing",
        "runtime/hto_rt.py",
        "    return (series - low) / (high - low)",
        "    return ((series - low) / (high - low)).where(high - low != 0, series * 0)",
    ),
    # --- bars added up by the runtime ---
    (
        "a bar's sum is left to pandas",  # the same text as GROUPED_SUM_BUG
        "runtime/hto_rt.py",
        '    if how in ("sum", "mean", "std") and len(series):',
        '    if how in ("mean", "std") and len(series):',
    ),
    (
        "a bar's mean is left to pandas",
        "runtime/hto_rt.py",
        '    if how in ("sum", "mean", "std") and len(series):',
        '    if how in ("sum", "std") and len(series):',
    ),
    (
        "the quick sum adds on what rounding lost, where it should take it off",
        "runtime/hto_rt.py",
        "        y = values[starts[:m] + k] - lost[:m]",
        "        y = values[starts[:m] + k] + lost[:m]",
    ),
    (
        "the plain sum forgets what rounding lost",
        "runtime/hto_rt.py",
        "                y = x - gone\n",
        "                y = x\n",
    ),
    (
        "the plain sum starts a bar again from nothing",
        "runtime/hto_rt.py",
        "            so_far, gone = float(total[b]), float(lost[b])",
        "            so_far, gone = 0.0, 0.0",
    ),
    (
        "after an infinite total every later sum in the quick way is missing",
        "runtime/hto_rt.py",
        "        gone[gone != gone] = 0.0  # an infinite total loses nothing more\n",
        "",
    ),
    (
        "after an infinite total every later sum in the plain way is missing",
        "runtime/hto_rt.py",
        "                if gone != gone:\n                    gone = 0.0\n",
        "",
    ),
    (
        "the bars are not put in order of how full they are",
        "runtime/hto_rt.py",
        '    order = np.argsort(-counts, kind="stable")  # the fullest bars first',
        "    order = np.arange(len(counts))",
    ),
    (
        "the sums are handed back to the wrong bars",
        "runtime/hto_rt.py",
        "            result = np.empty(len(counts))\n            result[order] = totals",
        "            result = totals[order]",
    ),
    (
        "a bar's mean is its sum",
        "runtime/hto_rt.py",
        '            if how == "mean":\n                result = result / counts\n',
        "",
    ),
    (
        "an empty bar has a sum of zero",
        "runtime/hto_rt.py",
        "            result = np.where(counts > 0, result, np.nan)\n",
        "",
    ),
    (
        "a bar's spread divides by the number of values, not one less",
        "runtime/hto_rt.py",
        "np.sqrt(result / (counts - 1))",
        "np.sqrt(result / counts)",
    ),
    (
        "the quick spread squares the distance from the mean before the move",
        "runtime/hto_rt.py",
        "        squares[:m] += (x - after) * (x - before)",
        "        squares[:m] += (x - before) * (x - before)",
    ),
    (
        "the plain spread squares the distance from the mean before the move",
        "runtime/hto_rt.py",
        "                so_far += (x - mu) * (x - before)",
        "                so_far += (x - before) * (x - before)",
    ),
    (
        "the plain spread counts a bar's values again from nothing",
        "runtime/hto_rt.py",
        "            mu, so_far, n = float(mean[b]), float(squares[b]), k",
        "            mu, so_far, n = float(mean[b]), float(squares[b]), 0",
    ),
    (
        "the quick spread moves the mean by one value too few",
        "runtime/hto_rt.py",
        "        after = before + (x - before) / (k + 1)",
        "        after = before + (x - before) / (k + 2)",
    ),
    (
        "a bar with exactly k values is still being added to at step k",
        "runtime/hto_rt.py",
        '    return int(np.searchsorted(-counts, -k, side="left"))',
        '    return int(np.searchsorted(-counts, -k, side="right"))',
    ),
    (
        "a row on a bar's edge is added to the next bar",
        "runtime/hto_rt.py",
        '    ends = -(-series.index.as_unit("ns").asi8 // step)  # which bar each row is in',
        '    ends = series.index.as_unit("ns").asi8 // step',
    ),
    (
        "a missing value is added up with the rest",
        "runtime/hto_rt.py",
        "    there = values == values\n",
        "    there = np.ones(len(values), dtype=bool)\n",
    ),
    # paired: two series over a window.
    (
        "a centred paired adds nothing to the lag",
        "lib/check.ml",
        "        { ty = shaped shape grid (Types.lag_add lag reach); known = None; causes }",
        "        { ty = shaped shape grid lag; known = None; causes }",
    ),
    (
        "paired takes the lag of its first series only",
        "lib/check.ml",
        "      let lag = Types.lag_max l_lag r_lag in",
        "      let lag = l_lag in",
    ),
    (
        "paired accepts two series on different grids",
        "lib/check.ml",
        "      if not (Types.grid_equal grid r_grid) then",
        "      if false then",
    ),
    (
        "the Python checker takes paired's lag from its first series",
        "hitherto/checker.py",
        "    lag = right[2] if lag_at_most(left[2], right[2]) else left[2]\n    both = (",
        "    lag = left[2]\n    both = (",
    ),
    (
        "the Python checker calls paired's minimum count its fifth argument",
        "hitherto/checker.py",
        'need_count(fname, "sixth", "a minimum count", "10", least_node)',
        'need_count(fname, "fifth", "a minimum count", "10", least_node)',
    ),
    (
        "paired drops its minimum count in the generated code",
        "lib/emit.ml",
        '        | [ { v = Number text; _ } ] -> ", at_least=" ^ number text',
        '        | [ { v = Number _; _ } ] -> ""',
    ),
    (
        "the rows of paired reach only as far as its first series",
        "lib/emit.ml",
        '      | "paired", a :: b :: _ -> latest (bound_of env a) (bound_of env b)',
        '      | "paired", a :: _ :: _ -> bound_of env a',
    ),
    (
        "a beta divides by the spread of the first series",
        "runtime/hto_rt.py",
        "            result = np.where(cyy > 0, cxy / cyy, np.nan)",
        "            result = np.where(cyy > 0, cxy / cxx, np.nan)",
    ),
    (
        "paired joins the two parts of a window without the gap between their means",
        "runtime/hto_rt.py",
        "    return m_1 + m_2 + np.where((n1 > 0) & (n2 > 0), du * dv * n1 * n2 / n, 0.0)",
        "    return m_1 + m_2",
    ),
    (
        "paired keeps only the rows of its first series",
        "runtime/hto_rt.py",
        '    a, b = a.astype("float64").align(b.astype("float64"), join="outer")',
        '    a, b = a.astype("float64").align(b.astype("float64"), join="left")',
    ),
    (
        "paired ignores its minimum count",
        "runtime/hto_rt.py",
        "    least = 2 if at_least is None else max(2, at_least)",
        "    least = 2",
    ),
    (
        "a centred paired is worked out as a trailing one",
        "runtime/hto_rt.py",
        "    parts = _paired_centred if centred else _paired_trailing",
        "    parts = _paired_trailing",
    ),
    (
        "one infinite value leaves the rest of its block missing again",
        "runtime/hto_rt.py",
        "    there = np.isfinite(values)\n    label, first, window_from = _blocks(series.index, width)",
        "    there = values == values\n    label, first, window_from = _blocks(series.index, width)",
    ),
    # paired in Polars and OCaml Incremental.
    (
        "Polars paired beta divides by the spread of the first series",
        "runtime/hto_rt_polars.py",
        "        elif how == \"beta\":\n            result = np.where(cyy > 0.0, cxy / cyy, np.nan)",
        "        elif how == \"beta\":\n            result = np.where(cyy > 0.0, cxy / cxx, np.nan)",
    ),
    (
        "Polars paired joins the two parts of a window without the gap between their means",
        "runtime/hto_rt_polars.py",
        "        cxy = (\n"
        "            np.where(n1 > 0, qxy1 - sx1 * sy1 / n1, 0.0)\n"
        "            + np.where(n2 > 0, qxy2 - sx2 * sy2 / n2, 0.0)\n"
        "            + np.where(both_parts, du * dv * n1 * n2 / n, 0.0)\n"
        "        )",
        "        cxy = (\n"
        "            np.where(n1 > 0, qxy1 - sx1 * sy1 / n1, 0.0)\n"
        "            + np.where(n2 > 0, qxy2 - sx2 * sy2 / n2, 0.0)\n"
        "        )",
    ),
    (
        "Polars paired keeps only the rows of its first series",
        "runtime/hto_rt_polars.py",
        '    joined = a.join(b, on="ts", how="full", coalesce=True).sort("ts")\n    if len(joined) == 0:',
        '    joined = a.join(b, on="ts", how="left").sort("ts")\n    if len(joined) == 0:',
    ),
    (
        "Polars paired ignores its minimum count",
        "runtime/hto_rt_polars.py",
        "    least_n = 2 if least is None else max(2, int(least))",
        "    least_n = 2",
    ),
    (
        "OCaml Incremental paired beta divides by the spread of the first series",
        "runtime/hto_rt_incr.ml",
        '      | "beta" -> if Float.(cyy > 0.0) then cxy /. cyy else Float.nan',
        '      | "beta" -> if Float.(cyy > 0.0) then cxy /. cxx else Float.nan',
    ),
    (
        "OCaml Incremental paired ignores its minimum count",
        "runtime/hto_rt_incr.ml",
        "  let least =\n    match min_count with\n    | Some mc -> Int.max 2 mc\n    | None -> 2\n  in",
        "  let least = ignore min_count; 2 in",
    ),
    (
        "OCaml Incremental paired keeps only the rows of its first series",
        "runtime/hto_rt_incr.ml",
        "           else (\n             ignore (Queue.dequeue_exn qb);\n             push_aligned out y.ts Float.nan y.value)",
        "           else ignore (Queue.dequeue_exn qb)",
    ),
    (
        "OCaml Incremental paired drops the two-pair exact correlation sign rule",
        "runtime/hto_rt_incr.ml",
        "          if cnt = 2\n          then if Float.(cxy > 0.0) then 1.0 else if Float.(cxy < 0.0) then -1.0 else 0.0",
        "          if false && cnt = 2\n          then if Float.(cxy > 0.0) then 1.0 else if Float.(cxy < 0.0) then -1.0 else 0.0",
    ),
    (
        "Polars centred paired opens its window on the wrong side for an even width",
        "runtime/hto_rt_polars.py",
        '    lo_side = "right" if w % 2 == 0 else "left"',
        '    lo_side = "left" if w % 2 == 0 else "right"',
    ),
    (
        "Polars centred paired misses an infinity in the first row of its window",
        "runtime/hto_rt_polars.py",
        "        if infinite[lo:hi].any():",
        "        if infinite[lo + 1:hi].any():",
    ),
    (
        "Polars paired takes a minimum count of one as one pair",
        "runtime/hto_rt_polars.py",
        "    least_n = 2 if least is None else max(2, int(least))",
        "    least_n = 2 if least is None else int(least)",
    ),
    (
        "OCaml Incremental paired keeps a row exactly one width old",
        "runtime/hto_rt_incr.ml",
        "      | Some (front_ts, _, _) -> Int64.(front_ts <= cutoff)",
        "      | Some (front_ts, _, _) -> Int64.(front_ts < cutoff)",
    ),
    (
        "OCaml Incremental paired only looks for an infinity in the first series",
        "runtime/hto_rt_incr.ml",
        "    if Float.is_inf x || Float.is_inf y",
        "    if Float.is_inf x",
    ),
    (
        "OCaml Incremental paired takes a minimum count of one as one pair",
        "runtime/hto_rt_incr.ml",
        "    | Some mc -> Int.max 2 mc",
        "    | Some mc -> mc",
    ),
    (
        "OCaml Incremental paired does not clip a correlation to [-1, 1]",
        "runtime/hto_rt_incr.ml",
        "          else Float.min 1.0 (Float.max (-1.0) (cxy /. Float.sqrt (cxx *. cyy)))",
        "          else cxy /. Float.sqrt (cxx *. cyy) *. 1.0000001",
    ),
    # Live watermarks in OCaml Incremental.
    (
        "OCaml Incremental bar watermark drops the at_start offset",
        "runtime/hto_rt_incr.ml",
        "              Some Int64.(wm_ns + offset))",
        "              Some wm_ns)",
    ),
    (
        "OCaml Incremental top releases bars strictly before the watermark",
        "runtime/hto_rt_incr.ml",
        "               (List.filter (Hashtbl.keys by_ts) ~f:(fun t -> Int64.(t <= wm_ns)))",
        "               (List.filter (Hashtbl.keys by_ts) ~f:(fun t -> Int64.(t < wm_ns)))",
    ),
    (
        "OCaml Incremental across takes the max rather than the min of its inputs' watermarks",
        "runtime/hto_rt_incr.ml",
        "       let limit_opt =\n         match !pwm, !uwm with\n         | Some pw, Some uw -> Some (Int64.min pw uw)\n         | _ -> None\n       in",
        "       let limit_opt =\n         match !pwm, !uwm with\n         | Some pw, Some uw -> Some (Int64.max pw uw)\n         | _ -> None\n       in",
    ),
    (
        "OCaml Incremental shift moves the watermark the wrong way",
        "runtime/hto_rt_incr.ml",
        "        let wm = advance (Option.map wm_in ~f:(fun w -> Int64.(w + by_ns))) in",
        "        let wm = advance (Option.map wm_in ~f:(fun w -> Int64.(w - by_ns))) in",
    ),
    (
        "OCaml Incremental extend_to_end releases empty bars one bar past the watermark",
        "runtime/hto_rt_incr.ml",
        "                 while Int64.(!b <= wm_ns) do\n                   emit_bar out !b empty_val;",
        "                 while Int64.(!b <= Int64.(wm_ns + width_ns)) do\n                   emit_bar out !b empty_val;",
    ),
    (
        "OCaml Incremental live push does not advance the watermark",
        "hitherto/emit_ocaml.py",
        '        lines.append("         Incr.Var.set t.wm_var (Some prev);")',
        '        lines.append("         ignore prev;")',
    ),
    (
        "OCaml Incremental move_universe drops its shift on the watermark",
        "runtime/hto_rt_incr.ml",
        "       let wm = advance_wm (Option.map su.wm ~f:(fun w -> Int64.(w + by_ns))) in",
        "       let wm = advance_wm su.wm in",
    ),
    (
        'OCaml Incremental live push moves the watermark to the new row, not the previous one',
        'hitherto/emit_ocaml.py',
        'lines.append("         Incr.Var.set t.wm_var (Some prev);")',
        'lines.append("         Incr.Var.set t.wm_var (Some ts);")',
    ),
    (
        "OCaml Incremental live push at the clock's own time moves the watermark",
        'hitherto/emit_ocaml.py',
        'lines.append("       if Int64.(ts > prev)")',
        'lines.append("       if Int64.(ts >= prev)")',
    ),
    (
        'OCaml Incremental across releases a bar only once the watermark is past it',
        'runtime/hto_rt_incr.ml',
        '(List.filter (Hashtbl.keys pbuf) ~f:(fun t -> Int64.(t <= limit)))',
        '(List.filter (Hashtbl.keys pbuf) ~f:(fun t -> Int64.(t < limit)))',
    ),
    (
        'OCaml Incremental bar closes only once the watermark is past its end',
        'runtime/hto_rt_incr.ml',
        '| Some ce when Int64.(wm_ns >= ce) ->',
        '| Some ce when Int64.(wm_ns > ce) ->',
    ),
    (
        "OCaml Incremental stream arithmetic releases a lone row on its own side's watermark",
        'runtime/hto_rt_incr.ml',
        'out := { ts = x.ts; value = apply_binop x.value y.value op } :: !out)\n            else if c < 0\n            then (\n              ignore (Queue.dequeue_exn qa);\n              out := { ts = x.ts; value = Float.nan } :: !out)\n            else (\n              ignore (Queue.dequeue_exn qb);\n              out := { ts = y.ts; value = Float.nan } :: !out)\n          | Some x, None when fl || rwm_ge x.ts ->',
        'out := { ts = x.ts; value = apply_binop x.value y.value op } :: !out)\n            else if c < 0\n            then (\n              ignore (Queue.dequeue_exn qa);\n              out := { ts = x.ts; value = Float.nan } :: !out)\n            else (\n              ignore (Queue.dequeue_exn qb);\n              out := { ts = y.ts; value = Float.nan } :: !out)\n          | Some x, None when fl || lwm_ge x.ts ->',
    ),
    (
        "Python streaming live push at the clock's own time moves the watermark",
        'runtime/hto_rt_stream.py',
        '            if ts_ns > self._clock:',
        '            if ts_ns >= self._clock:',
    ),
    # --- C++20 live panels and watermarks ---
    (
        "C++20 live bar drops the at_start offset on its output watermark",
        "runtime/hto_rt.hpp",
        "        wm_candidate = wm_ns + offset_;\n      } else if (acc_.has_last) {\n        wm_candidate = acc_.last_end + offset_;\n      }",
        "        wm_candidate = wm_ns;\n      } else if (acc_.has_last) {\n        wm_candidate = acc_.last_end;\n      }",
    ),
    (
        "C++20 live PanelBar extends empty bars one bar past the watermark",
        "runtime/hto_rt.hpp",
        "            for (std::int64_t b = ent.acc.last_end + width_ns_; b <= wm_ns; b += width_ns_) {\n              emit_bar(ent, b, empty_val_);",
        "            for (std::int64_t b = ent.acc.last_end + width_ns_; b <= wm_ns + width_ns_; b += width_ns_) {\n              emit_bar(ent, b, empty_val_);",
    ),
    (
        "C++20 live top releases bars only once the watermark is strictly past them",
        "runtime/hto_rt.hpp",
        "      while (!by_ts_.empty() && by_ts_.begin()->first <= wm_ns) {",
        "      while (!by_ts_.empty() && by_ts_.begin()->first < wm_ns) {",
    ),
    (
        "C++20 live across_panel releases bars only once the watermark is strictly past them",
        "runtime/hto_rt.hpp",
        "      const std::int64_t limit = std::min(*pwm_, *uwm_);\n      while (!pbuf_.empty() && pbuf_.begin()->first <= limit) {\n        auto it = pbuf_.begin();\n        auto uit = ubuf_.find(it->first);\n        if (uit != ubuf_.end()) {\n          eval_bar(it->first, it->second, &uit->second);\n          recycle_mem(uit->second);\n          ubuf_.erase(uit);\n        } else {\n          eval_bar(it->first, it->second, nullptr);\n        }\n        pbuf_.erase(it);\n      }\n      drop_stale_ubuf(limit);\n    }\n\n    if (wm_moved && pwm_.has_value() && uwm_.has_value()) {\n      out.wm = advance_wm(cur_wm_, std::min(*pwm_, *uwm_));\n    }\n  }\n\n private:\n  struct GroupEntry",
        "      const std::int64_t limit = std::min(*pwm_, *uwm_);\n      while (!pbuf_.empty() && pbuf_.begin()->first < limit) {\n        auto it = pbuf_.begin();\n        auto uit = ubuf_.find(it->first);\n        if (uit != ubuf_.end()) {\n          eval_bar(it->first, it->second, &uit->second);\n          recycle_mem(uit->second);\n          ubuf_.erase(uit);\n        } else {\n          eval_bar(it->first, it->second, nullptr);\n        }\n        pbuf_.erase(it);\n      }\n      drop_stale_ubuf(limit);\n    }\n\n    if (wm_moved && pwm_.has_value() && uwm_.has_value()) {\n      out.wm = advance_wm(cur_wm_, std::min(*pwm_, *uwm_));\n    }\n  }\n\n private:\n  struct GroupEntry",
    ),
    (
        "C++20 live across_panel takes the max instead of min of its inputs' watermarks",
        "runtime/hto_rt.hpp",
        "      const std::int64_t limit = std::min(*pwm_, *uwm_);\n      while (!pbuf_.empty() && pbuf_.begin()->first <= limit) {\n        auto it = pbuf_.begin();\n        auto uit = ubuf_.find(it->first);\n        if (uit != ubuf_.end()) {\n          eval_bar(it->first, it->second, &uit->second);\n          recycle_mem(uit->second);\n          ubuf_.erase(uit);\n        } else {\n          eval_bar(it->first, it->second, nullptr);\n        }\n        pbuf_.erase(it);\n      }\n      drop_stale_ubuf(limit);\n    }\n\n    if (wm_moved && pwm_.has_value() && uwm_.has_value()) {\n      out.wm = advance_wm(cur_wm_, std::min(*pwm_, *uwm_));\n    }\n  }\n\n private:\n  struct GroupEntry",
        "      const std::int64_t limit = std::max(*pwm_, *uwm_);\n      while (!pbuf_.empty() && pbuf_.begin()->first <= limit) {\n        auto it = pbuf_.begin();\n        auto uit = ubuf_.find(it->first);\n        if (uit != ubuf_.end()) {\n          eval_bar(it->first, it->second, &uit->second);\n          recycle_mem(uit->second);\n          ubuf_.erase(uit);\n        } else {\n          eval_bar(it->first, it->second, nullptr);\n        }\n        pbuf_.erase(it);\n      }\n      drop_stale_ubuf(limit);\n    }\n\n    if (wm_moved && pwm_.has_value() && uwm_.has_value()) {\n      out.wm = advance_wm(cur_wm_, std::max(*pwm_, *uwm_));\n    }\n  }\n\n private:\n  struct GroupEntry",
    ),
    (
        "C++20 live push at the clock's own time moves the watermark",
        "hitherto/emit_cpp.py",
        '    lines.append("      if (ts > clock_) {")',
        '    lines.append("      if (ts >= clock_) {")',
    ),
    (
        "C++20 live push moves the watermark to the new row instead of the previous clock",
        "hitherto/emit_cpp.py",
        '    lines.append("        step_dag(clock_, false);")',
        '    lines.append("        step_dag(ts, false);")',
    ),
    (
        "C++20 live map_panel_shift moves the watermark the wrong way",
        "runtime/hto_rt.hpp",
        "inline void map_panel_shift(const PanelSignal& in, std::int64_t by_ns, PanelSignal& out,\n                            std::optional<std::int64_t>& cur_wm) {\n  out.rows.clear();\n  out.rows.reserve(in.rows.size());\n  for (const PanelEvent& e : in.rows) out.rows.push_back({e.sym, e.ts + by_ns, e.value});\n  out.wm = in.wm.has_value() ? advance_wm(cur_wm, *in.wm + by_ns) : std::nullopt;\n}",
        "inline void map_panel_shift(const PanelSignal& in, std::int64_t by_ns, PanelSignal& out,\n                            std::optional<std::int64_t>& cur_wm) {\n  out.rows.clear();\n  out.rows.reserve(in.rows.size());\n  for (const PanelEvent& e : in.rows) out.rows.push_back({e.sym, e.ts + by_ns, e.value});\n  out.wm = in.wm.has_value() ? advance_wm(cur_wm, *in.wm - by_ns) : std::nullopt;\n}",
    ),
    (
        "C++20 live map_move_universe drops its shift on the watermark",
        "runtime/hto_rt.hpp",
        "inline void map_move_universe(const UniverseSignal& in, std::int64_t by_ns, UniverseSignal& out,\n                              std::optional<std::int64_t>& cur_wm) {\n  out.rows.clear();\n  out.rows.reserve(in.rows.size());\n  for (const UniverseEvent& e : in.rows) out.rows.push_back({e.sym, e.ts + by_ns});\n  out.wm = in.wm.has_value() ? advance_wm(cur_wm, *in.wm + by_ns) : std::nullopt;\n}",
        "inline void map_move_universe(const UniverseSignal& in, std::int64_t by_ns, UniverseSignal& out,\n                              std::optional<std::int64_t>& cur_wm) {\n  out.rows.clear();\n  out.rows.reserve(in.rows.size());\n  for (const UniverseEvent& e : in.rows) out.rows.push_back({e.sym, e.ts + by_ns});\n  out.wm = advance_wm(cur_wm, in.wm);\n}",
    ),
    (
        "C++20 live PanelUnary shares one operator state across all symbols",
        "runtime/hto_rt.hpp",
        "  Op& get_or_create(SymId sym) {\n    if (sym >= sym_to_slot_.size()) sym_to_slot_.resize(sym + 1, -1);\n    std::int32_t& slot = sym_to_slot_[sym];\n    if (slot < 0) {\n      slot = static_cast<std::int32_t>(ops_.size());\n      ops_.push_back(make_op_());\n    }\n    return ops_[static_cast<std::size_t>(slot)];\n  }",
        "  Op& get_or_create(SymId sym) {\n    (void)sym;\n    if (ops_.empty()) ops_.push_back(make_op_());\n    return ops_[0];\n  }",
    ),
    (
        "C++20 live SymTable mixes up interned symbol IDs on repeat lookup",
        "runtime/hto_rt.hpp",
        "  SymId intern(std::string_view sv) {\n    auto it = to_id_.find(sv);\n    if (it != to_id_.end()) return it->second;",
        "  SymId intern(std::string_view sv) {\n    auto it = to_id_.find(sv);\n    if (it != to_id_.end()) return 0;",
    ),
    (
        'C++20 live stream bar closes only once the watermark is past its end',
        'runtime/hto_rt.hpp',
        'if (acc_.has_cur && wm_ns >= acc_.cur_end) {',
        'if (acc_.has_cur && wm_ns > acc_.cur_end) {',
    ),
    (
        "C++20 live stream arithmetic releases a lone row on its own side's watermark",
        'runtime/hto_rt.hpp',
        '          out.push_back({x.ts, apply_binop(x.value, y.value, op_)});\n          update_wm(cur_wm_, x.ts);\n          qa_.pop_front();\n          qb_.pop_front();\n        } else if (x.ts < y.ts) {\n          out.push_back({x.ts, kNaN});\n          update_wm(cur_wm_, x.ts);\n          qa_.pop_front();\n        } else {\n          out.push_back({y.ts, kNaN});\n          update_wm(cur_wm_, y.ts);\n          qb_.pop_front();\n        }\n      } else if (!qa_.empty() && (flush || (rwm_.has_value() && qa_.front().ts <= *rwm_))',
        '          out.push_back({x.ts, apply_binop(x.value, y.value, op_)});\n          update_wm(cur_wm_, x.ts);\n          qa_.pop_front();\n          qb_.pop_front();\n        } else if (x.ts < y.ts) {\n          out.push_back({x.ts, kNaN});\n          update_wm(cur_wm_, x.ts);\n          qa_.pop_front();\n        } else {\n          out.push_back({y.ts, kNaN});\n          update_wm(cur_wm_, y.ts);\n          qb_.pop_front();\n        }\n      } else if (!qa_.empty() && (flush || (lwm_.has_value() && qa_.front().ts <= *lwm_))',
    ),
    (
        "C++20 live asof passes on the larger of its inputs' watermarks",
        'runtime/hto_rt.hpp',
        '      update_wm(cur_wm_, ta);\n    }\n  }\n\n  std::optional<std::int64_t> finalize_wm() noexcept {\n    if (lwm_.has_value() && rwm_.has_value()) {\n      return advance_wm(cur_wm_, std::min(*lwm_, *rwm_));',
        '      update_wm(cur_wm_, ta);\n    }\n  }\n\n  std::optional<std::int64_t> finalize_wm() noexcept {\n    if (lwm_.has_value() && rwm_.has_value()) {\n      return advance_wm(cur_wm_, std::max(*lwm_, *rwm_));',
    ),
    (
        'C++20 live across_stream releases bars only once the watermark is strictly past them',
        'runtime/hto_rt.hpp',
        '      out.rows.push_back({t, res});\n      recycle_row(row);\n    };\n\n    if (flush) {\n      for (auto it = pbuf_.begin(); it != pbuf_.end(); ++it) {\n        auto uit = ubuf_.find(it->first);\n        if (uit != ubuf_.end()) {\n          eval_bar(it->first, it->second, &uit->second);\n          recycle_mem(uit->second);\n          ubuf_.erase(uit);\n        } else {\n          eval_bar(it->first, it->second, nullptr);\n        }\n      }\n      pbuf_.clear();\n      for (auto it = ubuf_.begin(); it != ubuf_.end(); ++it) recycle_mem(it->second);\n      ubuf_.clear();\n    } else if (wm_moved && pwm_.has_value() && uwm_.has_value()) {\n      const std::int64_t limit = std::min(*pwm_, *uwm_);\n      while (!pbuf_.empty() && pbuf_.begin()->first <= limit) {',
        '      out.rows.push_back({t, res});\n      recycle_row(row);\n    };\n\n    if (flush) {\n      for (auto it = pbuf_.begin(); it != pbuf_.end(); ++it) {\n        auto uit = ubuf_.find(it->first);\n        if (uit != ubuf_.end()) {\n          eval_bar(it->first, it->second, &uit->second);\n          recycle_mem(uit->second);\n          ubuf_.erase(uit);\n        } else {\n          eval_bar(it->first, it->second, nullptr);\n        }\n      }\n      pbuf_.clear();\n      for (auto it = ubuf_.begin(); it != ubuf_.end(); ++it) recycle_mem(it->second);\n      ubuf_.clear();\n    } else if (wm_moved && pwm_.has_value() && uwm_.has_value()) {\n      const std::int64_t limit = std::min(*pwm_, *uwm_);\n      while (!pbuf_.empty() && pbuf_.begin()->first < limit) {',
    ),
    (
        'C++20 live panel asof skips a stream row at the same time as the panel row',
        'runtime/hto_rt.hpp',
        'history_[ent.b_pos].ts <= ta',
        'history_[ent.b_pos].ts < ta',
    ),
    (
        'as_of keeps the lag of a clock that was moved later',
        'hitherto/checker.py',
        '    if lag_at_most(0, clock[2]):\n        return clock\n',
        '    if True:\n        return clock\n',
    ),
    # --- inputs out of order, off their grid or of unequal lengths ---
    (
        'Rust takes a timestamp twice in an input',
        'runtime/hto_rt.rs',
        'ts[i] <= ts[i - 1]) {\n        panic!',
        'ts[i] < ts[i - 1]) {\n        panic!',
    ),
    (
        "Rust checks the order of an input's first two rows only",
        'runtime/hto_rt.rs',
        '(1..ts.len()).find(|&i| ts[i] <= ts[i - 1])',
        '(1..ts.len().min(2)).find(|&i| ts[i] <= ts[i - 1])',
    ),
    (
        'Rust takes an input off its bar grid',
        'runtime/hto_rt.rs',
        '    if width > 0 {\n        if let Some(t) = ts.iter()',
        '    if width < 0 {\n        if let Some(t) = ts.iter()',
    ),
    (
        'Rust programs do not check their inputs',
        'hitherto/emit_rust.py',
        '        if node.kind in ("stream", "panel", "universe", "bitemporal"):\n            lines.append(\n                \'    hto_rt::check',
        "        if node.kind in ():\n            lines.append(\n                '    hto_rt::check",
    ),
    (
        'Rust programs do not check a universe',
        'hitherto/emit_rust.py',
        '        if node.kind in ("stream", "panel", "universe", "bitemporal"):\n            lines.append(\n                \'    hto_rt::check',
        '        if node.kind in ("stream", "panel", "bitemporal"):\n            lines.append(\n                \'    hto_rt::check',
    ),
    (
        'C++20 takes a timestamp twice in an input',
        'runtime/hto_rt.hpp',
        '    if (ts[i] <= ts[i - 1]) {\n      throw',
        '    if (ts[i] < ts[i - 1]) {\n      throw',
    ),
    (
        'C++20 takes an input off its bar grid',
        'runtime/hto_rt.hpp',
        '    for (const std::int64_t t : ts) {\n      if (t % width != 0) {\n        throw',
        '    for (const std::int64_t t : ts) {\n      if (t % width > width) {\n        throw',
    ),
    (
        'C++20 takes a stream with fewer values than timestamps',
        'runtime/hto_rt.hpp',
        '  if (s.ts.size() != s.val.size()) {\n    throw',
        '  if (s.ts.size() < s.val.size()) {\n    throw',
    ),
    (
        'C++20 programs do not check a panel',
        'hitherto/emit_cpp.py',
        '        if node.kind in ("stream", "panel", "universe", "bitemporal"):\n            lines.append(\'  hto_rt::check',
        '        if node.kind in ("stream", "universe", "bitemporal"):\n            lines.append(\'  hto_rt::check',
    ),
    (
        'C++20 takes a Bitemporal with fewer values than event times',
        'runtime/hto_rt.hpp',
        '  if (b.known_ts.size() != n || b.val.size() != n) {',
        '  if (b.known_ts.size() != n || b.val.size() > n) {',
    ),
    (
        'Rust takes a Bitemporal off its bar grid',
        'runtime/hto_rt.rs',
        'b.event_ts.iter().find(|&&t| t.rem_euclid(width) != 0)',
        'b.event_ts.iter().find(|&&t| t.rem_euclid(width) > width)',
    ),
    # --- a stock that lists later, beside a stream in where and clip (docs/57) ---
    (
        'pandas `where` and `clip` give a symbol rows from before it lists',
        'runtime/hto_rt.py',
        '(s[s.index >= min(firsts)] if firsts else s.iloc[0:0]) if isinstance(a, pd.Series) else s',
        's',
    ),
    (
        'Polars `where` and `clip` give a symbol rows from before it lists',
        'runtime/hto_rt_polars.py',
        '(s.filter(pl.col("ts") >= min(firsts)) if firsts else _empty_stream()) if isinstance(a, pl.DataFrame) else s',
        's',
    ),
    (
        'Rust `where` and `clip` give a symbol rows from before it lists',
        'runtime/hto_rt.rs',
        'if let PArg::Ser(s) = a { since(s, first) } else',
        'if let PArg::Ser(s) = a { let _ = first; (*s).clone() } else',
    ),
    (
        'C++20 `where` and `clip` give a symbol rows from before it lists',
        'runtime/hto_rt.hpp',
        'cut[i] = since(*args[i].s, *first);',
        'cut[i] = *args[i].s;',
    ),
    (
        'C++20 cuts a stream at the latest first row of the panels, not the earliest',
        'runtime/hto_rt.hpp',
        'it->second.ts.front() < first->ts.front()) first',
        'it->second.ts.front() > first->ts.front()) first',
    ),
    (
        'pandas bars over latest_revision stop at the end of the sample',
        'hitherto/emit.py',
        'BITEMPORAL: ("revised", name)}',
        'BITEMPORAL: ("sample",)}',
    ),
    (
        'ewm divides by a weight that has gone to zero',
        'runtime/hto_rt.py',
        'denom = w - (w2 / w) if w > 0.0 else 0.0',
        'denom = w - (w2 / w)',
    ),
    (
        'generated C++20 warns of an input the program never uses',
        'hitherto/emit_cpp.py',
        '"  [[maybe_unused]] const auto& %s = %s;"',
        '"  const auto& %s = %s;"',
    ),
    # --- random features in the live engine (docs/57) ---
    (
        'the streaming backend leaves out a label a feature is built on',
        'hitherto/emit_stream.py',
        '        if name not in needed:',
        '        if decl["word"] == "label" or name not in needed:',
    ),
    (
        'live, a stream filled from a panel has rows from before the symbol lists',
        'hitherto/emit_stream.py',
        '% (out, sv, xv, sk, xk, sk == emit.PANEL)',
        '% (out, sv, xv, sk, xk, True)',
    ),
    (
        'C++20 live, a stream filled from a panel is not cut',
        'hitherto/emit_cpp.py',
        'op_%d_{%s, false, true, syms_};',
        'op_%d_{%s, true, true, syms_};',
    ),
    (
        'Rust live, a stream filled from a panel is not cut',
        'hitherto/emit_rust.py',
        '"true" if reads and l.kind == "panel" else "false"',
        '"true" if reads else "false"',
    ),
    (
        'live, a centred window holds the row at its left edge',
        'runtime/hto_rt_stream.py',
        '            while self._win and -w >= 2 * (self._win[0][0] - t):\n                self._win.popleft()\n            valid',
        '            while self._win and -w > 2 * (self._win[0][0] - t):\n                self._win.popleft()\n            valid',
    ),
    # --- every operator in Rust and C++20, where/clip mixes, names, same-source nodes ---
    (
        'Rust centred window closed on the left',
        'runtime/hto_rt.rs',
        '        while left < n_rows && s.ts[left] <= lo_t {',
        '        while left < n_rows && s.ts[left] < lo_t {',
    ),
    (
        'Rust clip applies the lower bound before the upper',
        'runtime/hto_rt.rs',
        '    } else if !hi.is_nan() && v > hi {\n        hi\n    } else if !lo.is_nan() && v < lo {\n        lo\n',
        '    } else if !lo.is_nan() && v < lo {\n        lo\n    } else if !hi.is_nan() && v > hi {\n        hi\n',
    ),
    (
        'Rust clip gives a missing value for a missing bound',
        'runtime/hto_rt.rs',
        '    } else if !hi.is_nan() && v > hi {',
        '    } else if hi.is_nan() || v > hi {',
    ),
    (
        "Rust where/clip spread a number over every time, not the first stream's",
        'runtime/hto_rt.rs',
        '                if reference.ts.binary_search(&t).is_ok() { *v } else { f64::NAN }',
        '                *v',
    ),
    (
        'Rust where with mixed arguments swaps its branches',
        'runtime/hto_rt.rs',
        '    ternary_any(args, |c, a, b| if c.is_nan() { f64::NAN } else if c != 0.0 { a } else { b })',
        '    ternary_any(args, |c, a, b| if c.is_nan() { f64::NAN } else if c != 0.0 { b } else { a })',
    ),
    (
        'Rust where/clip take a symbol a panel lacks as a missing number',
        'runtime/hto_rt.rs',
        '                PArg::Pan(p) => Arg::Ser(p.get(k).unwrap_or(&empty)),',
        '                PArg::Pan(p) => p.get(k).map(Arg::Ser).unwrap_or(Arg::Num(f64::NAN)),',
    ),
    (
        'Rust forward asof takes the row before an exact match',
        'runtime/hto_rt.rs',
        '            while j < b.len() && b.ts[j] < t {\n                j += 1;\n            }\n            val.push(if j < b.len() { b.val[j] } else { f64::NAN });',
        '            while j < b.len() && b.ts[j] <= t {\n                j += 1;\n            }\n            val.push(if j < b.len() { b.val[j] } else { f64::NAN });',
    ),
    (
        "Rust fill from a stream takes the other stream's next row",
        'runtime/hto_rt.rs',
        '        if j < b.len() && b.ts[j] == t {\n            val.push(b.val[j]);',
        '        if j < b.len() && b.ts[j] >= t {\n            val.push(b.val[j]);',
    ),
    (
        'Rust bar first gives the last value',
        'runtime/hto_rt.rs',
        '            "first" => first,\n            "last" => last,\n            _ => f64::NAN,\n        };',
        '            "first" => last,\n            "last" => last,\n            _ => f64::NAN,\n        };',
    ),
    (
        'Rust rolling first counts missing values towards its minimum',
        'runtime/hto_rt.rs',
        '            if !v.is_nan() {\n                if n == 0 { first = v; }\n                n += 1;\n            }',
        '            if !v.is_nan() && n == 0 { first = v; }\n            n += 1;',
    ),
    (
        "Rust full-sample minmax scales by the whole sample's mean",
        'runtime/hto_rt.rs',
        '        if lo < hi {\n            for (i, &v) in s.val.iter().enumerate() {\n                if !v.is_nan() { out[i] = (v - lo) / (hi - lo); }',
        '        if lo < hi {\n            for (i, &v) in s.val.iter().enumerate() {\n                if !v.is_nan() { out[i] = (v - (lo + hi) / 2.0) / (hi - lo); }',
    ),
    (
        'Rust full-sample zscore divides by n, not n - 1',
        'runtime/hto_rt.rs',
        '                let sd = (ss / ((valid.len() - 1) as f64)).sqrt();',
        '                let sd = (ss / (valid.len() as f64)).sqrt();',
    ),
    (
        "Rust ewm std decays the weights' squares once, not twice",
        'runtime/hto_rt.rs',
        '            w2 *= d * d;',
        '            w2 *= d;',
    ),
    (
        'Rust ever keeps a symbol that never had a value',
        'runtime/hto_rt.rs',
        '            let has = s.val.iter().any(|v| !v.is_nan());',
        '            let has = !s.val.is_empty();',
    ),
    (
        'Rust top breaks ties towards the later symbol',
        'runtime/hto_rt.rs',
        '            row.select_nth_unstable_by(n, |a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));',
        '            row.select_nth_unstable_by(n, |a, b| b.1.total_cmp(&a.1).then_with(|| b.0.cmp(&a.0)));',
    ),
    (
        'Rust across mean of identical values is not exactly that value',
        'runtime/hto_rt.rs',
        '            "mean" => if n == 0 { f64::NAN } else if lo == hi { lo } else { sum / (n as f64) },\n            _ => f64::NAN,\n        });',
        '            "mean" => if n == 0 { f64::NAN } else { sum / (n as f64) },\n            _ => f64::NAN,\n        });',
    ),
    (
        'Rust latest_revision keeps the first of two revisions known at the same moment',
        'runtime/hto_rt.rs',
        '        let replace = match by_event.get(&et) {\n            None => true,\n            Some(&(prev_k, _)) => kt >= prev_k,',
        '        let replace = match by_event.get(&et) {\n            None => true,\n            Some(&(prev_k, _)) => kt > prev_k,',
    ),
    (
        'Rust as_of keeps the first of two revisions known at the same moment',
        'runtime/hto_rt.rs',
        '            let replace = match known_by_event.get(&et) {\n                None => true,\n                Some(&(prev_k, _)) => kt >= prev_k,',
        '            let replace = match known_by_event.get(&et) {\n                None => true,\n                Some(&(prev_k, _)) => kt > prev_k,',
    ),
    (
        'Rust sign of zero is one',
        'runtime/hto_rt.rs',
        '        "sign" => if v > 0.0 { 1.0 } else if v < 0.0 { -1.0 } else { 0.0 },',
        '        "sign" => if v >= 0.0 { 1.0 } else { -1.0 },',
    ),
    (
        'Rust ge is gt',
        'runtime/hto_rt.rs',
        '        "ge" => a >= b,',
        '        "ge" => a > b,',
    ),
    (
        'Rust generator writes a feature called `final` as is',
        'hitherto/emit_rust.py',
        '"abstract", "become", "box", "do", "final", "macro", "override", "priv",',
        '"abstract", "become", "box", "do", "macro", "override", "priv",',
    ),
    (
        'Rust generator writes an input called `None` as is',
        'hitherto/emit_rust.py',
        '        "Some", "None", "Ok", "Err", "end_ts",',
        '        "Ok", "Err", "end_ts",',
    ),
    (
        'Rust generator lowers clip of mixed arguments to where',
        'hitherto/emit_rust.py',
        '        return _emit_ternary_any(dst, "clip_any", (x, lo, hi))',
        '        return _emit_ternary_any(dst, "where_any", (x, lo, hi))',
    ),
    (
        'Rust generator swaps the branches of where on a panel with number branches',
        'hitherto/emit_rust.py',
        '            return "    let %s = hto_rt::each(&%s, |s| hto_rt::where_scalar(s, %s, %s));" % (\n                dst, _var(c.id), _var(a.id), _var(b.id)',
        '            return "    let %s = hto_rt::each(&%s, |s| hto_rt::where_scalar(s, %s, %s));" % (\n                dst, _var(c.id), _var(b.id), _var(a.id)',
    ),
    (
        'C++20 centred window closed on the left',
        'runtime/hto_rt.hpp',
        '    while (left < n_rows && s.ts[left] <= lo_t) ++left;',
        '    while (left < n_rows && s.ts[left] < lo_t) ++left;',
    ),
    (
        'C++20 clip applies the lower bound before the upper',
        'runtime/hto_rt.hpp',
        '  if (!is_nan(hi) && v > hi) return hi;\n  if (!is_nan(lo) && v < lo) return lo;',
        '  if (!is_nan(lo) && v < lo) return lo;\n  if (!is_nan(hi) && v > hi) return hi;',
    ),
    (
        "C++20 where/clip spread a number over every time, not the first stream's",
        'runtime/hto_rt.hpp',
        '    if (!a.s) return has(*reference, t) >= 0 ? a.num : kNaN;',
        '    if (!a.s) return a.num;',
    ),
    (
        "C++20 where/clip take the first panel's symbols only",
        'runtime/hto_rt.hpp',
        '  for (const Arg& a : args) if (a.p) for (const auto& kv : *a.p) keys.insert(kv.first);',
        '  for (const Arg& a : args) if (a.p) { for (const auto& kv : *a.p) keys.insert(kv.first); break; }',
    ),
    (
        'C++20 generator writes an input called `Output` as is',
        'hitherto/emit_cpp.py',
        '_CPP_GENERATED = frozenset({"Output", "StreamEngine", "end_ts", "end_ns"})',
        '_CPP_GENERATED = frozenset({"StreamEngine", "end_ts", "end_ns"})',
    ),
    (
        'C++20 generator lowers where on a stream with stream branches to number branches',
        'hitherto/emit_cpp.py',
        '        return _emit_ternary_any(dst, "where_any", (c, a, b))',
        '        return "  auto %s = hto_rt::where_scalar(%s, %s, %s);" % (dst, _var(c.id), _var(a.id), _var(b.id))',
    ),
    (
        'Python streaming node connected twice to one source hears each event twice',
        'runtime/hto_rt_stream.py',
        '        self.wm = None  # latest finalized timestamp (int ns) or None\n\n    def connect(self, child):\n        # A node with the same source on both sides, as in `x * x`, connects\n        # to it twice. It is told of each event once, and handles it for\n        # every side that source is on.\n        if not any(c is child for c in self.downstream):\n            self.downstream.append(child)',
        '        self.wm = None  # latest finalized timestamp (int ns) or None\n\n    def connect(self, child):\n        self.downstream.append(child)',
    ),
    (
        "Python streaming where pops a shared source's buffer once per argument",
        'runtime/hto_rt_stream.py',
        '            vals = {s: buf.pop(t, NAN) for s, buf in self._bufs.items()}\n            vc = vals[self.c_src]\n            va = vals[self.a_src] if self.a_src is not None else self.a_scalar\n            vb = vals[self.b_src] if self.b_src is not None else self.b_scalar',
        '            vc = self._bufs[self.c_src].pop(t, NAN)\n            va = self._bufs[self.a_src].pop(t, NAN) if self.a_src is not None else self.a_scalar\n            vb = self._bufs[self.b_src].pop(t, NAN) if self.b_src is not None else self.b_scalar',
    ),
    (
        'Python streaming clip applies the lower bound before the upper',
        'runtime/hto_rt_stream.py',
        '    if not _is_nan(hi) and v > hi:\n        return hi\n    if not _is_nan(lo) and v < lo:\n        return lo',
        '    if not _is_nan(lo) and v < lo:\n        return lo\n    if not _is_nan(hi) and v > hi:\n        return hi',
    ),
    (
        'Python streaming generator leaves an input called `engine` as is',
        'hitherto/emit_stream.py',
        'GENERATED_WORDS = ("hto_rt_stream", "StreamEngine", "run", "self", "engine", "features")',
        'GENERATED_WORDS = ("hto_rt_stream", "StreamEngine", "run", "self", "features")',
    ),
    (
        'Python streaming engine calls super(), which a feature called `super` hides',
        'hitherto/emit_stream.py',
        '    lines.append("        hto_rt_stream.BaseStreamEngine.__init__(self)")',
        '    lines.append("        super().__init__()")',
    ),
    (
        "Polars where/clip spread a number over every time, not the first stream's",
        'runtime/hto_rt_polars.py',
        '            return np.where(there, float(a), np.nan)',
        '            return np.full(len(ts), float(a), dtype=np.float64)',
    ),
    (
        'Polars clip with a missing lower bound clips to it',
        'runtime/hto_rt_polars.py',
        '    out = np.where(~np.isnan(lo) & (x < lo), lo, x)',
        '    out = np.where(np.isnan(lo) | (x < lo), lo, x)',
    ),
    (
        'Polars clip compares the upper bound with the value already clipped below',
        'runtime/hto_rt_polars.py',
        '    out = np.where(~np.isnan(hi) & (x > hi), hi, out)',
        '    out = np.where(~np.isnan(hi) & (out > hi), hi, out)',
    ),
    (
        'OCaml clip applies the lower bound before the upper',
        'runtime/hto_rt_incr.ml',
        '  else if (not (is_nan hi)) && Float.( > ) v hi\n  then hi\n  else if (not (is_nan lo)) && Float.( < ) v lo\n  then lo',
        '  else if (not (is_nan lo)) && Float.( < ) v lo\n  then lo\n  else if (not (is_nan hi)) && Float.( > ) v hi\n  then hi',
    ),
    (
        'Program.run takes `self` by name, so an input called `self` clashes',
        'hitherto/api.py',
        '    def run(self, /, *positional, **named):',
        '    def run(self, *positional, **named):',
    ),
    # --- the Rust live engine ---
    (
        'Rust live: a stream bar closes only once the watermark is past its end',
        'runtime/hto_rt.rs',
        '                if self.acc.has_cur && wm_ns >= self.acc.cur_end {',
        '                if self.acc.has_cur && wm_ns > self.acc.cur_end {',
    ),
    (
        'Rust live: a panel bar fills empty bars one bar past the watermark',
        'runtime/hto_rt.rs',
        '                            let mut b = ent.acc.last_end + w;\n                            while b <= wm_ns {\n                                panel_bar_emit(ent, off, &mut out.rows, b, empty);',
        '                            let mut b = ent.acc.last_end + w;\n                            while b <= wm_ns + w {\n                                panel_bar_emit(ent, off, &mut out.rows, b, empty);',
    ),
    (
        'Rust live: top releases a bar only once the watermark is past it',
        'runtime/hto_rt.rs',
        '                        Some(&t) if t <= wm_ns => t,',
        '                        Some(&t) if t < wm_ns => t,',
    ),
    (
        'Rust live: across releases a bar only once the watermark is past it',
        'runtime/hto_rt.rs',
        '                    let t = match self.pbuf.keys().next() {\n                        Some(&t) if t <= limit => t,',
        '                    let t = match self.pbuf.keys().next() {\n                        Some(&t) if t < limit => t,',
    ),
    (
        'Rust live: across waits for the larger of its two watermarks',
        'runtime/hto_rt.rs',
        '                let limit = min_of(self.pwm, self.uwm).unwrap();',
        '                let limit = ::std::cmp::max(self.pwm, self.uwm).unwrap();',
    ),
    (
        'Rust live: a shifted panel moves its watermark the wrong way',
        'runtime/hto_rt.rs',
        '            out.rows.push(PanelEvent { sym: e.sym, ts: e.ts + by_ns, value: e.value });\n        }\n        out.wm = match input.wm {\n            Some(w) => advance_wm(cur_wm, Some(w + by_ns)),',
        '            out.rows.push(PanelEvent { sym: e.sym, ts: e.ts + by_ns, value: e.value });\n        }\n        out.wm = match input.wm {\n            Some(w) => advance_wm(cur_wm, Some(w - by_ns)),',
    ),
    (
        'Rust live: a moved universe keeps its old watermark',
        'runtime/hto_rt.rs',
        '            out.rows.push(UniverseEvent { sym: e.sym, ts: e.ts + by_ns });\n        }\n        out.wm = match input.wm {\n            Some(w) => advance_wm(cur_wm, Some(w + by_ns)),',
        '            out.rows.push(UniverseEvent { sym: e.sym, ts: e.ts + by_ns });\n        }\n        out.wm = match input.wm {\n            Some(w) => advance_wm(cur_wm, Some(w)),',
    ),
    (
        'Rust live: interning a known symbol again gives id 0',
        'runtime/hto_rt.rs',
        '            if let Some(&id) = self.to_id.get(sv) {\n                return id;',
        '            if let Some(&_id) = self.to_id.get(sv) {\n                return 0;',
    ),
    (
        "Rust live: every symbol of a panel shares the first symbol's rolling state",
        'runtime/hto_rt.rs',
        '                    self.ops[slot].step_rows(&self.in1, &mut self.out1);',
        '                    self.ops[0].step_rows(&self.in1, &mut self.out1);',
    ),
    (
        "Rust live: a lone left row is held against its own side's watermark",
        'runtime/hto_rt.rs',
        '                    if flush || self.rwm.map_or(false, |r| x.ts <= r) {\n                        f(x.ts, x.value, NAN, false, out);',
        '                    if flush || self.lwm.map_or(false, |r| x.ts <= r) {\n                        f(x.ts, x.value, NAN, false, out);',
    ),
    (
        'Rust live: a panel row reads only stream rows strictly before it',
        'runtime/hto_rt.rs',
        '            while ent.b_pos < history.len() && history[ent.b_pos].ts <= ta {',
        '            while ent.b_pos < history.len() && history[ent.b_pos].ts < ta {',
    ),
    (
        "Rust live engine: a push at the clock's own time moves the watermark",
        'hitherto/emit_rust.py',
        '"            if ts > clock { self.step_dag(Some(clock), false); }",',
        '"            if ts >= clock { self.step_dag(Some(clock), false); }",',
    ),
    (
        'Rust live engine: a push moves the watermark to its own time',
        'hitherto/emit_rust.py',
        '"            if ts > clock { self.step_dag(Some(clock), false); }",',
        '"            if ts > clock { self.step_dag(Some(ts), false); }",',
    ),
    (
        'Rust live engine: flush does not extend panel bars to the end of the sample',
        'hitherto/emit_rust.py',
        '"        let end_ns: Option<i64> = if flush_flag { self.max_seen } else { None };"',
        '"        let end_ns: Option<i64> = None;"',
    ),
    # --- late rows in live mode ---
    (
        'late rows: a held row goes in only once the latest row is more than the lateness past it',
        'runtime/hto_rt_stream.py',
        '        while held and (upto is None or held[0][0] <= upto):',
        '        while held and (upto is None or held[0][0] < upto):',
    ),
    (
        'late rows: a row one nanosecond later than the lateness is taken',
        'runtime/hto_rt_stream.py',
        '        if floor is not None and ts_ns < floor:',
        '        if floor is not None and ts_ns < floor - 1:',
    ),
    (
        'late rows: after advance, a row before one already let in is taken',
        'runtime/hto_rt_stream.py',
        '        if self._clock is not None and (floor is None or self._clock > floor):',
        '        if False and self._clock is not None and (floor is None or self._clock > floor):',
    ),
    (
        'late rows: flush drops the rows still held',
        'runtime/hto_rt_stream.py',
        '        if self._held:\n            self._release(None)\n        self._flushed = True',
        '        self._flushed = True',
    ),
    (
        'late rows: advance does not let held rows in',
        'runtime/hto_rt_stream.py',
        '        if self._held:\n            self._release(wm_ns)',
        '        if False:\n            self._release(wm_ns)',
    ),
    (
        'late rows: the latest row seen is the first one, forever',
        'runtime/hto_rt_stream.py',
        '        if self._late_max is None or ts_ns > self._late_max:\n            self._late_max = ts_ns',
        '        if self._late_max is None:\n            self._late_max = ts_ns',
    ),
    (
        'late rows: the lateness can change after rows are held',
        'runtime/hto_rt_stream.py',
        '        if self._pushed:\n            raise RuntimeError("set the lateness before the first push")\n',
        '',
    ),
    (
        'late rows: rows are held outside live mode too',
        'runtime/hto_rt_stream.py',
        '        return self.live and self.lateness > 0',
        '        return self.lateness > 0',
    ),
    (
        'C++ late rows: a held row goes in only once the latest row is more than the lateness past it',
        'runtime/hto_rt.hpp',
        '    return !heap_.empty() && heap_.front().ts <= upto;',
        '    return !heap_.empty() && heap_.front().ts < upto;',
    ),
    (
        'C++ late rows: the floor is a nanosecond low, so a row that late is taken',
        'runtime/hto_rt.hpp',
        '    return max_ - lateness_;\n  }',
        '    return max_ - lateness_ - 1;\n  }',
    ),
    (
        'C++ late rows: after advance, a row before one already let in is taken',
        'runtime/hto_rt.hpp',
        '    if (clock.has_value() && *clock > floor) floor = *clock;',
        '    (void)clock;',
    ),
    (
        'C++ late rows: flush drops the rows still held',
        'hitherto/emit_cpp.py',
        '    lines.append("    release(std::numeric_limits<std::int64_t>::max());")',
        '    lines.append("    release(std::numeric_limits<std::int64_t>::min());")',
    ),
    (
        'C++ late rows: each held row let in clears the rows of the ones before it in the same push',
        'hitherto/emit_cpp.py',
        '        lines.append("  void feed_%s(%s) {" % (name, sig))\n        lines.append("    tick(ts);")',
        '        lines.append("  void feed_%s(%s) {" % (name, sig))\n        lines.append("    clear_outputs();")\n        lines.append("    tick(ts);")',
    ),
    (
        'C++ late rows: advance does not let held rows in',
        'hitherto/emit_cpp.py',
        '    lines.append("    release(wm);")',
        '    lines.append("    release(std::numeric_limits<std::int64_t>::min());")',
    ),
    (
        'Rust late rows: a held row goes in only once the latest row is more than the lateness past it',
        'runtime/hto_rt.rs',
        '            if self.heap.peek().map_or(false, |r| r.ts <= upto) {',
        '            if self.heap.peek().map_or(false, |r| r.ts < upto) {',
    ),
    (
        'Rust late rows: the latest row seen is the first one, forever',
        'runtime/hto_rt.rs',
        '            if self.max.map_or(true, |m| ts > m) {\n                self.max = Some(ts);',
        '            if self.max.is_none() {\n                self.max = Some(ts);',
    ),
    (
        'Rust late rows: flush drops the rows still held',
        'hitherto/emit_rust.py',
        '        "        let _ = self.release(i64::MAX);",',
        '        "        let _ = self.release(i64::MIN);",',
    ),
    (
        'Rust late rows: advance does not let held rows in',
        'hitherto/emit_rust.py',
        '        "        self.release(wm)?;",',
        '        "        self.release(i64::MIN)?;",',
    ),
    (
        'Rust late rows: each held row let in clears the rows of the ones before it in the same push',
        'hitherto/emit_rust.py',
        '        feeds.append("        self.tick(ts)?;")',
        '        feeds.append("        self.clear_outputs();")\n        feeds.append("        self.tick(ts)?;")',
    ),
    (
        'OCaml late rows: a held row goes in only once the latest row is more than the lateness past it',
        'runtime/hto_rt_incr.ml',
        '    if t.size = 0 || Int64.(t.heap.(0).ts > upto)',
        '    if t.size = 0 || Int64.(t.heap.(0).ts >= upto)',
    ),
    (
        'OCaml late rows: the heap forgets its right child when it sifts down',
        'runtime/hto_rt_incr.ml',
        '        if r < t.size && earlier t.heap.(r) t.heap.(!m) then m := r;',
        '        ignore r;',
    ),
    (
        "OCaml late rows: a fed row's output is not kept for the getters",
        'hitherto/emit_ocaml.py',
        '        lines.append("  Incr.stabilize ();")\n        lines.append("  collect t")',
        '        lines.append("  Incr.stabilize ();")\n        lines.append("  ignore t")',
    ),
    (
        "OCaml late rows: the getters keep only the last held row's output in a push",
        'hitherto/emit_ocaml.py',
        '            lines.append("   then t.%s_out := (match !(t.%s_out) with [] -> cur | o -> o @ cur));" % (fname, fname))',
        '            lines.append("   then t.%s_out := (match !(t.%s_out) with [] -> cur | _ -> cur));" % (fname, fname))',
    ),
    (
        'OCaml late rows: advance does not let held rows in',
        'hitherto/emit_ocaml.py',
        '        lines.append("  release t wm;")',
        '        lines.append("  release t Int64.min_value;")',
    ),
    # --- every stream's bars run to their reach (docs/53) ---
    (
        "a stream's bars stop at its own last row again, in htoc",
        "lib/emit.ml",
        "            match bound_of env s with\n            | [] -> \"\"",
        "            match (if false then bound_of env s else []) with\n            | [] -> \"\"",
    ),
    (
        "the reference stops every stream's bars at its own last row",
        "scripts/eval_ref.py",
        "            if until is not None and value:",
        "            if until is not None and value and False:",
    ),
    (
        "the IR forgets that a shift moves a reach",
        "hitherto/ir.py",
        '        return emit.moved(_attr_dict(node)["by_ns"], reach_of(nodes_by_id, node.args[0]))',
        "        return reach_of(nodes_by_id, node.args[0])",
    ),
    (
        "Rust does not move a reach",
        "runtime/hto_rt.rs",
        "    m.map(|e| e.wrapping_add(by))",
        "    m.map(|e| e.wrapping_add(0 * by))",
    ),
    (
        "C++ does not move a reach",
        "runtime/hto_rt.hpp",
        "static_cast<std::uint64_t>(*m) + static_cast<std::uint64_t>(by)",
        "static_cast<std::uint64_t>(*m) + 0 * static_cast<std::uint64_t>(by)",
    ),
    (
        "the C++ stream engine stops a stream's bars at its last row at the flush",
        "runtime/hto_rt.hpp",
        "      if (until) {\n        const std::int64_t last_end = ceil_div_mul(*until, width_ns_);",
        "      if (false && until) {\n        const std::int64_t last_end = ceil_div_mul(*until, width_ns_);",
    ),
    (
        "the C++ stream engine is not told how far its bars reach",
        "hitherto/emit_cpp.py",
        '            until = _reach(nodes_by_id, args[0], "end_ns") or "std::nullopt"',
        '            until = "std::nullopt"',
    ),
    (
        "OCaml does not move a reach",
        "runtime/hto_rt_incr.ml",
        "then m else Int64.(m + by)",
        "then m else Int64.(m + (by * 0L))",
    ),
    (
        "OCaml stops a stream's bars at its own last row",
        "hitherto/emit_ocaml.py",
        "        until = _reach(nodes_by_id, a.id)\n        if until is not None:\n",
        "        until = _reach(nodes_by_id, a.id)\n        if until is not None and a.kind == \"panel\":\n",
    ),
    (
        "Rust's live bars of a stream do not run on through quiet time",
        "hitherto/emit_rust.py",
        '                      % (L, w, how, stamp, "true" if until is not None else "false"))',
        '                      % (L, w, how, stamp, "false"))',
    ),
    (
        "the live Python engine runs every bar to the end of the sample, unmoved",
        "runtime/hto_rt_stream.py",
        "            until = end_ns if self.reach is None else self.reach(end_ns)",
        "            until = end_ns",
    ),
    (
        "the live Python engine starts a stock new to a pair with no watermark on its other panel side",
        "runtime/hto_rt_stream.py",
        "            if self.kind_r != \"stream\" and self._rwm is not None:\n                in_r._advance_wm(self._rwm)\n",
        "",
    ),
    (
        "the live Python engine stops a stream's bars at its own last row",
        "hitherto/emit_stream.py",
        "                w_ns, how, stamp, bool(bound), reach)",
        "                w_ns, how, stamp, False, reach)",
    ),
    (
        "Polars stops a stream's bars at its own last row",
        "hitherto/emit_polars.py",
        "        if emit.bound_of(env, args[0]):",
        "        if False:",
    ),
]

# Bugs in the scripts that only the real day can show. They are run when
# the exported day and its tape are both at hand, against the real-data
# check alone, since no other check reads these files.
REAL_DATA_BUGS = [
    (
        "the export keeps rows from outside the regular session",
        "scripts/export_itch.py",
        '    regular = mine[mine["phase"] == REGULAR]',
        "    regular = mine",
    ),
    (
        "the export flips the sign of the flow",
        "scripts/export_itch.py",
        '    amounts = printable["sign"].astype(np.int64) * printable["shares"].astype(np.int64)',
        '    amounts = -printable["sign"].astype(np.int64) * printable["shares"].astype(np.int64)',
    ),
    (
        "the export counts hidden trades in the flow",
        "scripts/export_itch.py",
        '    signed = usable[np.isin(usable["type"], [b"E", b"C"]) & (usable["sign"] != 0)]',
        '    signed = usable[np.isin(usable["type"], [b"E", b"C", b"P"])]',
    ),
    (
        "the export counts non-printable executions in the flow",
        "scripts/export_itch.py",
        '    printable = signed[signed["printable"] != b"N"]',
        "    printable = signed",
    ),
    (
        "the export keeps one record of the flow at a repeated timestamp, not the sum",
        "scripts/export_itch.py",
        '    flow_v = np.add.reduceat(amounts, start).astype("float64") if len(stamps)',
        '    flow_v = amounts[start].astype("float64") if len(stamps)',
    ),
    (
        "the export writes the bid as the mid",
        "scripts/export_itch.py",
        '    both = sane["bid_px"].astype(np.int64) + sane["ask_px"].astype(np.int64)',
        '    both = 2 * sane["bid_px"].astype(np.int64)',
    ),
    (
        "the export leaves prices in ITCH units",
        "scripts/export_itch.py",
        "    mid_v = both[last_at_stamp] / (2.0 * PRICE_UNITS)",
        "    mid_v = both[last_at_stamp] / 2.0",
    ),
    (
        "the export keeps the first mid at a repeated timestamp, not the last",
        "scripts/export_itch.py",
        "    last_at_stamp = np.append(stamps[1:] != stamps[:-1], True)",
        "    last_at_stamp = np.append(True, stamps[1:] != stamps[:-1])",
    ),
    (
        "the export reads the quote before the opening cross as a mid",
        "scripts/export_itch.py",
        '    quoted = usable[np.isin(usable["type"], [b"E", b"C", b"P"])]',
        '    quoted = usable[np.isin(usable["type"], [b"E", b"C", b"P", b"Q"])]',
    ),
    (
        "the export takes Eastern midnight to be UTC midnight",
        "scripts/export_itch.py",
        '    midnight_utc_ns = pd.Timestamp(date, tz="America/New_York").value',
        '    midnight_utc_ns = pd.Timestamp(date, tz="UTC").value',
    ),
    (
        "the export keeps a crossed or locked quote",
        "scripts/export_itch.py",
        '    sane = two_sided[two_sided["bid_px"] < two_sided["ask_px"]]',
        "    sane = two_sided",
    ),
    (
        "the export keeps a quote with one side empty",
        "scripts/export_itch.py",
        '    two_sided = quoted[(quoted["bid_px"] > 0) & (quoted["ask_px"] > 0)]',
        "    two_sided = quoted",
    ),
    (
        "the export keeps records from outside trading state T",
        "scripts/export_itch.py",
        '    usable = regular[((regular["flags"] & BAD_FLAGS) == 0) & (regular["tstate"] == b"T")]',
        '    usable = regular[(regular["flags"] & BAD_FLAGS) == 0]',
    ),
    (
        "the export keeps orphan, over-executed and halted records",
        "scripts/export_itch.py",
        '    usable = regular[((regular["flags"] & BAD_FLAGS) == 0) & (regular["tstate"] == b"T")]',
        '    usable = regular[regular["tstate"] == b"T"]',
    ),
    (
        "the export drops a record for a flag that only says a size was capped",
        "scripts/export_itch.py",
        '    usable = regular[((regular["flags"] & BAD_FLAGS) == 0) & (regular["tstate"] == b"T")]',
        '    usable = regular[(regular["flags"] == 0) & (regular["tstate"] == b"T")]',
    ),
    (
        "by hand, the volatility window is 61 rows",
        "scripts/pipeline_by_hand.py",
        "        vol_60 = spread(ret_1s, 60, 2)",
        "        vol_60 = spread(ret_1s, 61, 2)",
    ),
    (
        "by hand, the label looks four rows ahead",
        "scripts/pipeline_by_hand.py",
        "    fwd_ret = mid_1s.shift(-5) / mid_1s - 1",
        "    fwd_ret = mid_1s.shift(-4) / mid_1s - 1",
    ),
    (
        "by hand, a bar is stamped with the second it starts in",
        "scripts/pipeline_by_hand.py",
        '    mid_1s = seconds(mid.groupby(mid.index.ceil("1s")).last(), end)',
        '    mid_1s = seconds(mid.groupby(mid.index.floor("1s")).last(), end)',
    ),
    (
        "by hand, an empty second of flow is left missing in the filled program",
        "scripts/pipeline_by_hand.py",
        '    flow_1s = seconds(flow_1s, end, 0.0) if fill else seconds(flow_1s, end)',
        '    flow_1s = seconds(flow_1s, end)',
    ),
    (
        "by hand, a missing momentum is filled with one",
        "scripts/pipeline_by_hand.py",
        "        momentum = momentum.where(momentum.notna(), 0.0)",
        "        momentum = momentum.where(momentum.notna(), 1.0)",
    ),
    (
        "by hand, the momentum window is 30 rows with every row required",
        "scripts/pipeline_by_hand.py",
        "    momentum = ret_1s.rolling(30, min_periods=1).mean() / vol_60",
        "    momentum = ret_1s.rolling(30).mean() / vol_60",
    ),
    (
        'by hand, the slow spread is taken over five minutes',
        'scripts/pipeline_by_hand.py',
        '        fast, slow = spread(ret_1s, 60, 10), spread(ret_1s, 600, 10)',
        '        fast, slow = spread(ret_1s, 60, 10), spread(ret_1s, 300, 10)',
    ),
    (
        'by hand, the fast spread needs nine returns',
        'scripts/pipeline_by_hand.py',
        '        fast, slow = spread(ret_1s, 60, 10), spread(ret_1s, 600, 10)',
        '        fast, slow = spread(ret_1s, 60, 9), spread(ret_1s, 600, 10)',
    ),
    (
        'by hand, the slow spread is used ahead of the fast one',
        'scripts/pipeline_by_hand.py',
        '        vol_60 = fast.where(fast.notna(), slow)',
        '        vol_60 = slow.where(slow.notna(), fast)',
    ),
]
REAL_DATA_FILES = {rel for _, rel, _, _ in REAL_DATA_BUGS}

# Bugs in the scripts for many real stocks: the exporter that chooses and
# writes them, and the hand-written version of examples/many_stocks.hto.
# They are run against scripts/diff_panel.py, when the exported panel and
# its tape are both at hand.
PANEL_BUGS = [
    (
        'the panel takes stocks listed on any exchange',
        'scripts/export_panel.py',
        'NASDAQ_LISTED = ("Q", "G", "S")',
        'NASDAQ_LISTED = ("Q", "G", "S", "N")',
    ),
    (
        'the choice of stocks counts non-printable executions',
        'scripts/export_panel.py',
        '        & (records["sign"] != 0)\n        & (records["printable"] != b"N")\n',
        '        & (records["sign"] != 0)\n',
    ),
    (
        'the choice of stocks is in order of symbol, not of executions',
        'scripts/export_panel.py',
        '    ordered = sorted(candidates)',
        '    ordered = sorted(candidates, key=lambda row: row[1])',
    ),
    (
        'the choice of stocks never reaches the most traded',
        'scripts/export_panel.py',
        'places = sorted({(2 * k * (n - 1) + (how_many - 1)) // (2 * (how_many - 1)) for k in range(how_many)})',
        'places = sorted({(2 * k * (n - 2) + (how_many - 1)) // (2 * (how_many - 1)) for k in range(how_many)})',
    ),
    (
        'the choice of stocks rounds every place down',
        'scripts/export_panel.py',
        'places = sorted({(2 * k * (n - 1) + (how_many - 1)) // (2 * (how_many - 1)) for k in range(how_many)})',
        'places = sorted({(2 * k * (n - 1)) // (2 * (how_many - 1)) for k in range(how_many)})',
    ),
    (
        "the index is the fund's flow, not its mid",
        'scripts/export_panel.py',
        '    (index_t, index_v), _, index_detail = export_itch.streams(records, index_locate, midnight_utc_ns)',
        '    _, (index_t, index_v), index_detail = export_itch.streams(records, index_locate, midnight_utc_ns)',
    ),
    (
        "the mid and the flow of the panel are written to each other's files",
        'scripts/export_panel.py',
        '    for name, path in (("mid", mid_path), ("flow", flow_path)):\n        pd.concat',
        '    for name, path in (("flow", mid_path), ("mid", flow_path)):\n        pd.concat',
    ),
    (
        'the panel stamps its rows an hour late',
        'scripts/export_panel.py',
        '    midnight_utc_ns = pd.Timestamp(date, tz="America/New_York").value\n    records = export_itch.read_tape(tape_path)',
        '    midnight_utc_ns = pd.Timestamp(date, tz="America/Chicago").value\n    records = export_itch.read_tape(tape_path)',
    ),
    (
        'by hand, the spread is over 59 seconds',
        'scripts/many_by_hand.py',
        '    vol = spread(ret, 60)',
        '    vol = spread(ret, 59)',
    ),
    (
        'by hand, the busy list holds 99',
        'scripts/many_by_hand.py',
        'def by_hand(mid, flow, index, busiest=100):',
        'def by_hand(mid, flow, index, busiest=99):',
    ),
    (
        'by hand, level stocks are taken in reverse order of name',
        'scripts/many_by_hand.py',
        '            order = np.lexsort((names[there], -values[i][there]))[:busiest]',
        '            order = np.lexsort((-names[there], -values[i][there]))[:busiest]',
    ),
    (
        'by hand, level stocks share the lowest place and not the mean',
        'scripts/many_by_hand.py',
        '        out[there] = (below + (level + 1) / 2 - 1) / (len(group) - 1)',
        '        out[there] = below / (len(group) - 1)',
    ),
    (
        'by hand, the label looks four seconds ahead',
        'scripts/many_by_hand.py',
        '    fwd_ret = (price.shift(-5) / price - 1)',
        '    fwd_ret = (price.shift(-4) / price - 1)',
    ),
    (
        "by hand, a stock's bars stop at the bar of the last trade of all, one second early",
        'scripts/many_by_hand.py',
        '    last_bar = max(ends).ceil("1s")',
        '    last_bar = max(ends).floor("1s")',
    ),
    (
        "by hand, the index is missing at a stock's first second and the second after",
        'scripts/many_by_hand.py',
        '.where(mid_rows & mid_rows.shift(1, fill_value=False))',
        '.where(mid_rows & mid_rows.shift(2, fill_value=False))',
    ),
]

PANEL_FILES = {rel for _, rel, _, _ in PANEL_BUGS}

# Bugs in the check that runs a raw ITCH day through the C++20 live engine,
# which applies export_itch.py's rules again as records arrive. They are run
# against that check on one real day, when the raw file, itchbook and the
# exports are at hand; it runs its invented ITCH day first. The rules that no
# exported symbol meets on a real day (a locked quote, a state other than T,
# a flagged record) are met on the invented day (docs/52).
ITCH_DAY_BUGS = [
    (
        "live from ITCH, rows outside the regular session are kept",
        "scripts/check_itch_day_live.py",
        "    if (r.phase != tape::kRegular) return;\n",
        "",
    ),
    (
        "live from ITCH, non-printable executions count towards flow",
        "scripts/check_itch_day_live.py",
        "r.sign != 0 && r.printable != 'N')",
        "r.sign != 0)",
    ),
    (
        "live from ITCH, mid keeps the first quote at a timestamp",
        "scripts/check_itch_day_live.py",
        "    if (r.bid_px > 0 && r.ask_px > 0 && r.bid_px < r.ask_px) {",
        "    if (!s.has_mid && r.bid_px > 0 && r.ask_px > 0 && r.bid_px < r.ask_px) {",
    ),
    (
        "live from ITCH, midnight is taken in Chicago",
        "scripts/check_itch_day_live.py",
        '    midnight = pd.Timestamp(day, tz="America/New_York").value\n    out = os.path.join(tmp, "captured_%s.bin" % day)',
        '    midnight = pd.Timestamp(day, tz="America/Chicago").value\n    out = os.path.join(tmp, "captured_%s.bin" % day)',
    ),
    (
        "live from ITCH, the engines are not flushed at the end of the day",
        "scripts/check_itch_day_live.py",
        "        s.eng->flush();\n",
        "",
    ),
    (
        "live from ITCH, the mid is half the sum of two prices in dollars",
        "scripts/check_itch_day_live.py",
        "static_cast<double>(s.mid_sum) / 20000.0",
        "0.5 * (static_cast<double>(s.mid_sum) * 1e-4)",
    ),
    (
        "live from ITCH, a locked quote gives a mid",
        "scripts/check_itch_day_live.py",
        "r.bid_px < r.ask_px) {",
        "r.bid_px <= r.ask_px) {",
    ),
    (
        "live from ITCH, records outside trading state T are kept",
        "scripts/check_itch_day_live.py",
        "    if (r.tstate != 'T') return;\n",
        "",
    ),
    (
        "live from ITCH, over-executed records are kept",
        "scripts/check_itch_day_live.py",
        "(tape::kOverExecute | tape::kOrphan | tape::kOperationalHalt)",
        "(tape::kOrphan | tape::kOperationalHalt)",
    ),
    (
        "live from ITCH, executions against an unknown order are kept",
        "scripts/check_itch_day_live.py",
        "(tape::kOverExecute | tape::kOrphan | tape::kOperationalHalt)",
        "(tape::kOverExecute | tape::kOperationalHalt)",
    ),
    (
        "live from ITCH, records under an operational halt are kept",
        "scripts/check_itch_day_live.py",
        "(tape::kOverExecute | tape::kOrphan | tape::kOperationalHalt)",
        "(tape::kOverExecute | tape::kOrphan)",
    ),
    (
        "live from ITCH, hidden executions give no mid",
        "scripts/check_itch_day_live.py",
        "if (r.type != 'E' && r.type != 'C' && r.type != 'P') return;",
        "if (r.type != 'E' && r.type != 'C') return;",
    ),
]
ITCH_DAY_FILES = {rel for _, rel, _, _ in ITCH_DAY_BUGS}

# Bugs in the measurement of what a hindsight list knows: the script that
# runs the compiled lists and makes the tables, and the script that
# repeats it at looser tests, with its second route and its drawing of
# the stocks again. They are run against scripts/fair_baseline.py, when
# the exported panel is at hand.
BASELINE_BUGS = [
    (
        "the first route reads the next return one second late",
        "scripts/demo_universe.py",
        '"move": fwd.loc[minutes].abs().to_numpy(),',
        '"move": fwd.shift(1).loc[minutes].abs().to_numpy(),',
    ),
    (
        "never active counts stocks that have no price yet",
        "scripts/demo_universe.py",
        '("never active that day", priced & ~ever),',
        '("never active that day", ~ever),',
    ),
    (
        "a group's share that move counts a price that stays put",
        "scripts/demo_universe.py",
        '(values > 0).mean() if len(values) else float("nan")))',
        '(values >= 0).mean() if len(values) else float("nan")))',
    ),
    (
        "the minutes measured start at the open",
        "scripts/demo_universe.py",
        'first, last = grid[0] + pd.Timedelta("15min"), grid[-1] - pd.Timedelta("10min")',
        'first, last = grid[0], grid[-1] - pd.Timedelta("10min")',
    ),
    (
        "counted by hand, the window is 601 seconds",
        "scripts/demo_universe.py",
        "rolling(WINDOW, min_periods=1)",
        "rolling(WINDOW + 1, min_periods=1)",
    ),
    (
        "a looser test is compiled one second stricter than asked",
        "scripts/demo_universe.py",
        'text.replace(old, "trailing, count, %d)" % needed)',
        'text.replace(old, "trailing, count, %d)" % (needed + 1))',
    ),
    (
        "counted by hand, every test is 20 seconds",
        "scripts/demo_universe.py",
        "    now = seconds >= needed\n",
        "    now = seconds >= NEEDED\n",
    ),
    (
        "the whole-day list is measured as the list of stocks active so far",
        "scripts/demo_universe.py",
        '"ever": on_ever.loc[minutes].to_numpy(),',
        '"ever": on_so_far.loc[minutes].to_numpy(),',
    ),
    (
        "the second route looks 299 seconds ahead",
        "scripts/fair_baseline.py",
        "AHEAD = 300 ",
        "AHEAD = 299 ",
    ),
    (
        "the second route's window is 601 seconds",
        "scripts/fair_baseline.py",
        'np.searchsorted(traded, minutes - WINDOW, side="right")',
        'np.searchsorted(traded, minutes - WINDOW - 1, side="right")',
    ),
    (
        "the second route calls a stock active so far from its first trade",
        "scripts/fair_baseline.py",
        "(minutes >= met[0]) & marked",
        "(minutes >= traded[0]) & marked",
    ),
    (
        "the second route fits the test into 601 seconds",
        "scripts/fair_baseline.py",
        "<= WINDOW - 1]",
        "<= WINDOW]",
    ),
    (
        "the sums behind a correlation leave out the square",
        "scripts/fair_baseline.py",
        "(x * x).sum(axis=0)",
        "x.sum(axis=0)",
    ),
    (
        "the sums behind a correlation count every cell, priced or not",
        "scripts/fair_baseline.py",
        'np.stack([have.sum(axis=0).astype("float64"), ',
        'np.stack([np.full(have.shape[1], float(have.shape[0])), ',
    ),
    (
        "a stock with no return at a minute measured is let through",
        "scripts/demo_universe.py",
        "    if unknown:\n",
        "    if unknown < 0:\n",
    ),
    (
        "the last stock is never drawn",
        "scripts/fair_baseline.py",
        "random.randint(0, stocks, size=(DRAWS, stocks))",
        "random.randint(0, stocks - 1, size=(DRAWS, stocks))",
    ),
    (
        "a stock drawn twice counts once",
        "scripts/fair_baseline.py",
        'for row in drawn]).astype("float64")',
        'for row in drawn]).clip(0, 1).astype("float64")',
    ),
]
BASELINE_FILES = {rel for _, rel, _, _ in BASELINE_BUGS}

# Bugs in the Python code generator. Its output has to be the OCaml
# generator's, character for character, so they are run against
# scripts/diff_gen.py.
# Bugs in the script that measures the leak of the published strategies.
# They are run against that script alone, since no other check reads it.
LEAK_BUGS = [
    (
        "the second route scales the honest level by the whole day",
        "scripts/shipped_leak.py",
        "            honest[k] = (base[k] - lowest) / (highest - lowest)",
        "            honest[k] = (base[k] - known.min()) / (known.max() - known.min())",
    ),
    (
        "the second route scales the leaking level by the rows so far",
        "scripts/shipped_leak.py",
        "            leaking[k] = (base[k] - known.min()) / (known.max() - known.min())",
        "            leaking[k] = (base[k] - lowest) / (highest - lowest) if highest > lowest else np.nan",
    ),
    (
        "the second route puts a row on the minute into the next bar",
        "scripts/shipped_leak.py",
        '    bar_of = -(-np.asarray(stamps, dtype="int64") // BAR)',
        '    bar_of = np.asarray(stamps, dtype="int64") // BAR + 1',
    ),
    (
        "the second route's baseline looks back 27 bars",
        "scripts/shipped_leak.py",
        "        highs, lows = high[k - WINDOW + 1 : k + 1], low[k - WINDOW + 1 : k + 1]",
        "        highs, lows = high[max(k - WINDOW, 0) : k + 1], low[max(k - WINDOW, 0) : k + 1]",
    ),
    (
        "the second route's baseline is the middle of the highs alone",
        "scripts/shipped_leak.py",
        "            base[k] = (highs.max() + lows.min()) / 2",
        "            base[k] = (highs.max() + highs.min()) / 2",
    ),
    (
        "the second route's outcome is the return the wrong way round",
        "scripts/shipped_leak.py",
        "    ahead[: count - AHEAD] = close[AHEAD:] / close[: count - AHEAD] - 1",
        "    ahead[: count - AHEAD] = close[: count - AHEAD] / close[AHEAD:] - 1",
    ),
    (
        "the program's baseline looks back 25 minutes",
        "scripts/shipped_leak.py",
        "rolling(high, 26min, trailing, max, 26) + rolling(low, 26min, trailing, min, 26)",
        "rolling(high, 25min, trailing, max, 25) + rolling(low, 25min, trailing, min, 25)",
    ),
    (
        "the program's outcome looks 29 minutes ahead",
        "scripts/shipped_leak.py",
        "label ahead    = lead(close, 30min) / close - 1",
        "label ahead    = lead(close, 29min) / close - 1",
    ),
    (
        "the program's honest level is a z-score",
        "scripts/shipped_leak.py",
        "feature honest = minmax(base, expanding)",
        "feature honest = zscore(base, expanding)",
    ),
    (
        "an entry is counted where the outcome is not known",
        "scripts/shipped_leak.py",
        "    return ahead[(level < threshold) & ~np.isnan(ahead)]",
        "    return ahead[level < threshold]",
    ),
    (
        "an entry is where the level is above the threshold",
        "scripts/shipped_leak.py",
        "    return ahead[(level < threshold) & ~np.isnan(ahead)]",
        "    return ahead[(level > threshold) & ~np.isnan(ahead)]",
    ),
    (
        "the honest test is of the days' means and not their totals",
        "scripts/shipped_leak.py",
        "    totals = np.array([returns.sum() for returns in found])",
        "    totals = np.array([returns.mean() if len(returns) else 0.0 for returns in found])",
    ),
    (
        "the invented price drifts upward",
        "scripts/shipped_leak.py",
        "np.random.RandomState(seed).normal(0.0, STEP, steps)",
        "np.random.RandomState(seed).normal(0.0002, STEP, steps)",
    ),
    (
        "the changed future is compared at every bar of the day",
        "scripts/shipped_leak.py",
        "        known = bars <= stamps[cut - 1]  # the bars that had ended by the last row left alone",
        "        known = bars <= stamps[-1]",
    ),
    (
        "the changed future counts a bar that the changed rows are in",
        "scripts/shipped_leak.py",
        "        known = bars <= stamps[cut - 1]  # the bars that had ended by the last row left alone",
        "        known = bars <= stamps[cut - 1] + BAR - SECOND",
    ),
    (
        "the changed day is the same day",
        "scripts/shipped_leak.py",
        "        changed[cut:] = walk(1000 + j, STEPS - cut, start=prices[cut - 1])",
        "        changed[cut:] = prices[cut:]",
    ),
    (
        "the leaking level as a feature is not tried",
        "scripts/shipped_leak.py",
        'PROGRAM.replace("label leaking  = minmax(base, full_sample)\\n", LEAK)',
        'PROGRAM.replace("label leaking = minmax(base, full_sample)\\n", LEAK)',
    ),
]
LEAK_FILES = {rel for _, rel, _, _ in LEAK_BUGS}

GEN_BUGS = [
    (
        'the Python generator leaves a name that ends in an underscore as it is',
        'hitherto/emit.py',
        'if name in PYTHON_WORDS or name in GENERATED_WORDS or name.endswith("_"):',
        'if name in PYTHON_WORDS or name in GENERATED_WORDS:',
    ),
    (
        'the Python generator does not know `match` is a Python word',
        'hitherto/emit.py',
        '"try", "while", "with", "yield", "match", "case", "type",',
        '"try", "while", "with", "yield", "case", "type",',
    ),
    (
        'the Python generator keeps the leading zeros of a whole number',
        'hitherto/emit.py',
        '    return text[: len(text) - 1].lstrip("0") + text[-1]',
        '    return text',
    ),
    (
        'the Python generator sorts a moved reach before the end of the sample',
        'hitherto/emit.py',
        '    if reach[0] == "sample":\n        return (0,)\n    if reach[0] == "moved":\n        return (1, order(reach[1]), reach[2])',
        '    if reach[0] == "sample":\n        return (1,)\n    if reach[0] == "moved":\n        return (0, order(reach[1]), reach[2])',
    ),
    (
        'the Python generator sorts reaches by how far they moved before what moved',
        'hitherto/emit.py',
        '        return (1, order(reach[1]), reach[2])',
        '        return (1, reach[2], order(reach[1]))',
    ),
    (
        'the Python generator keeps a reach that was moved there and back as moved',
        'hitherto/emit.py',
        '            out.append(reach[1] if total == 0 else ("moved", reach[1], total))',
        '            out.append(("moved", reach[1], total))',
    ),
    (
        'the Python generator adds a second move on top of the first',
        'hitherto/emit.py',
        '            total = wrapped(reach[2] + by)\n            out.append(reach[1] if total == 0 else ("moved", reach[1], total))',
        '            out.append(("moved", reach, by))',
    ),
    (
        'the Python generator lists the same reach twice',
        'hitherto/emit.py',
        '    return sorted(set(a + b), key=order)',
        '    return sorted(a + b, key=order)',
    ),
    (
        'the Python generator does not sort reaches',
        'hitherto/emit.py',
        '    return sorted(set(a + b), key=order)',
        '    return list(dict.fromkeys(a + b))',
    ),
    (
        'the Python generator moves the reach of a lead later',
        'hitherto/emit.py',
        '        return moved(wrapped(-duration_value(env.known, args[1])), bound_of(env, args[0]))',
        '        return moved(duration_value(env.known, args[1]), bound_of(env, args[0]))',
    ),
    (
        'the Python generator forgets that bars were stamped at their start when it works out a reach',
        'hitherto/emit.py',
        '        at_start = len(args) == 4 and word(args[3]) == "at_start"\n        width = duration_value(env.known, args[1])\n        return [("barred"',
        '        at_start = False\n        width = duration_value(env.known, args[1])\n        return [("barred"',
    ),
    (
        'the Python generator takes the reach of an as-of from the series it reads',
        'hitherto/emit.py',
        '    if f in ("asof", "as_of", "fill") and len(args) >= 2:\n        return bound_of(env, args[0])',
        '    if f in ("asof", "as_of", "fill") and len(args) >= 2:\n        return bound_of(env, args[1])',
    ),
    (
        'the Python generator takes the reach of two series from the first alone',
        'hitherto/emit.py',
        '        return latest(bound_of(env, node.children[0]), bound_of(env, node.children[1]))',
        '        return bound_of(env, node.children[0])',
    ),
    (
        'the Python generator writes a reach moved earlier as moved later',
        'hitherto/emit.py',
        '        return "hto_rt.later(%s, -%s)" % (reach_text(reach[1]), timedelta(wrapped(-by)))',
        '        return "hto_rt.later(%s, %s)" % (reach_text(reach[1]), timedelta(wrapped(-by)))',
    ),
    (
        'the Python generator does not put a negated sum in parentheses',
        'hitherto/emit.py',
        'NEG_STRENGTH = 3',
        'NEG_STRENGTH = 1',
    ),
    (
        'the Python generator groups a - (b - c) as a - b - c',
        'hitherto/emit.py',
        'lambda x, y: "%s %s %s" % (x(strength), node.text, y(strength + 1)))',
        'lambda x, y: "%s %s %s" % (x(strength), node.text, y(strength)))',
    ),
    (
        'the Python generator calls a method on a sum without parentheses',
        'hitherto/emit.py',
        'RECEIVER_STRENGTH = 4',
        'RECEIVER_STRENGTH = 0',
    ),
    (
        'the Python generator cuts a stream that a panel only reads',
        'hitherto/emit.py',
        '    if ka == PANEL and kb == STREAM and reads:',
        '    if ka == PANEL and kb == STREAM and reads and False:',
    ),
    (
        'the Python generator hands every stream beside a panel over whole',
        'hitherto/emit.py',
        '    if ka == PANEL and kb == STREAM and reads:',
        '    if ka == PANEL and kb == STREAM:',
    ),
    (
        'the Python generator swaps a number and a panel',
        'hitherto/emit.py',
        'ONE, body(plain(a), named(ONE)))',
        'ONE, body(named(ONE), plain(a)))',
    ),
    (
        'the Python generator writes a lead as a shift',
        'hitherto/emit.py',
        '        by = ("" if f == "shift" else "-") + timedelta(duration_value(known, args[1]))',
        '        by = timedelta(duration_value(known, args[1]))',
    ),
    (
        'the Python generator moves a universe as if it were a series',
        'hitherto/emit.py',
        '        if kind_of(env, args[0]) == UNIVERSE:',
        '        if kind_of(env, args[0]) == UNIVERSE and False:',
    ),
    (
        'the Python generator never centres a window',
        'hitherto/emit.py',
        '        centre = "center=True, " if word(args[2]) == "centred" else ""',
        '        centre = "center=True, " if word(args[2]) == "centered" else ""',
    ),
    (
        'the Python generator drops a minimum count',
        'hitherto/emit.py',
        '        least = number(args[4].text) if len(args) == 5 and args[4].kind == "number" else None',
        '        least = None',
    ),
    (
        'the Python generator holds a count to a minimum number of rows',
        'hitherto/emit.py',
        '                return "hto_rt.rolling_count(%s, %s)" % (window(False), least)',
        '                return "hto_rt.rolling_count(%s, %s)" % (window(True), least)',
    ),
    (
        'the Python generator leaves a standard deviation to pandas',
        'hitherto/emit.py',
        '            if how == "std":\n                return "hto_rt.rolling_std(%s)" % window(True)\n',
        '',
    ),
    (
        "the Python generator takes the last value of a window as pandas' own",
        'hitherto/emit.py',
        '    if how == "last":\n        return ".apply(hto_rt.last_valid, raw=True)"',
        '    if how == "last":\n        return ".apply(hto_rt.first_valid, raw=True)"',
    ),
    (
        "the Python generator lets every stream's bars stop at its last row, one made from a panel too",
        'hitherto/emit.py',
        '        if bound_of(env, args[0]):\n            until = ", until=" + bound_text(bound_of(env, args[0]))',
        '        if False:\n            until = ", until=" + bound_text(bound_of(env, args[0]))',
    ),
    (
        'the Python generator stamps every bar at its end',
        'hitherto/emit.py',
        '        stamp = \', stamp="at_start"\' if len(args) == 4 and word(args[3]) == "at_start" else ""',
        '        stamp = ""',
    ),
    (
        "the Python generator uses the panel's bars for a single stream",
        'hitherto/emit.py',
        "        if kind_of(env, args[0]) == PANEL:\n            return 'hto_rt.bar_panel(",
        "        if kind_of(env, args[0]) in (PANEL, STREAM):\n            return 'hto_rt.bar_panel(",
    ),
    (
        'the Python generator reads every as-of backward',
        'hitherto/emit.py',
        '        direction = \', direction="forward"\' if len(args) == 3 and word(args[2]) == "forward" else ""',
        '        direction = ""',
    ),
    (
        'the Python generator fills from a sum without parentheses around what is filled',
        'hitherto/emit.py',
        'lambda s, x: "%s.fillna(%s)" % (s(RECEIVER_STRENGTH), x(0)), reads=True)',
        'lambda s, x: "%s.fillna(%s)" % (s(0), x(0)), reads=True)',
    ),
    (
        'the Python generator passes `across` its universe first',
        'hitherto/emit.py',
        '(expr_at(env, 0, args[0]), expr_at(env, 0, args[1]), word(args[2]))',
        '(expr_at(env, 0, args[1]), expr_at(env, 0, args[0]), word(args[2]))',
    ),
    (
        'the Python generator writes `ever` as `present`',
        'hitherto/emit.py',
        '        return "hto_rt.%s(%s)" % (f, expr_at(env, 0, args[0]))',
        '        return "hto_rt.present(%s)" % expr_at(env, 0, args[0])',
    ),
    (
        'the Python generator keeps the leading zeros of the count in `top`',
        'hitherto/emit.py',
        '        return "hto_rt.top(%s, %s)" % (expr_at(env, 0, args[0]), number(args[1].text))',
        '        return "hto_rt.top(%s, %s)" % (expr_at(env, 0, args[0]), args[1].text)',
    ),
    (
        'the Python generator calls a mean across stocks a panel',
        'hitherto/emit.py',
        'COLLAPSING = ("mean", "sum", "count")',
        'COLLAPSING = ("sum", "count")',
    ),
    (
        'the Python generator does not check a universe input',
        'hitherto/emit.py',
        '            if value[0] in (STREAM, PANEL, UNIVERSE, BITEMPORAL):\n                bar = ',
        '            if value[0] in (STREAM, PANEL, BITEMPORAL):\n                bar = ',
    ),
    (
        'the Python generator checks a bar-grid input as if it were on the event grid',
        'hitherto/emit.py',
        '                bar = "None" if value[1] is None else timedelta(value[1])',
        '                bar = "None"',
    ),
    (
        'the Python generator reads the end of the sample off universes too',
        'hitherto/emit.py',
        '            if value[0] in (STREAM, PANEL):\n                series_params.append(param)',
        '            if value[0] in (STREAM, PANEL, UNIVERSE):\n                series_params.append(param)',
    ),
    (
        'the Python generator works out the end of the sample in every program',
        'hitherto/emit.py',
        '    if env.uses_end:\n        lines.append(',
        '    if True:\n        lines.append(',
    ),
    (
        'the Python generator works out the end of the sample after the inputs are checked',
        'hitherto/emit.py',
        '    lines += checks + with_frees(freeable, body)\n',
        '    lines += checks\n    if env.uses_end:\n        lines.append(lines.pop(len(lines) - len(checks) - 1))\n    lines += with_frees(freeable, body)\n',
    ),
    (
        'the Python generator does not follow a duration named through another name',
        'hitherto/emit.py',
        '            elif node.kind == "var" and node.text in env.known:\n                env.known[name] = env.known[node.text]\n',
        '',
    ),
    (
        'the Python generator returns the labels among the features',
        'hitherto/emit.py',
        '        elif decl["word"] == "feature":\n            features.append(name)\n        elif decl["word"] == "label":\n            labels.append(name)',
        '        elif decl["word"] in ("feature", "label"):\n            features.append(name)',
    ),
    (
        'the Python generator returns a let among the labels',
        'hitherto/emit.py',
        '        elif decl["word"] == "label":\n            labels.append(name)',
        '        else:\n            labels.append(name)',
    ),
    (
        'the Python generator returns outputs under their Python names',
        'hitherto/emit.py',
        '        return "{" + ", ".join(\'"%s": %s\' % (n, py_name(n)) for n in names) + "}"',
        '        return "{" + ", ".join(\'"%s": %s\' % (py_name(n), py_name(n)) for n in names) + "}"',
    ),
    (
        'the Python generator names another version in its first line',
        'hitherto/version.py',
        'VERSION = "0.13.0"',
        'VERSION = "0.13.1"',
    ),
    (
        'the Python generator does not wrap a 64-bit sum',
        'hitherto/emit.py',
        '    return (n + 2**63) % 2**64 - 2**63',
        '    return n',
    ),
    (
        'the Python generator names the file by its whole path',
        'hitherto/emit.py',
        'return compile_text(src, os.path.basename(path), base_dir=',
        'return compile_text(src, path, base_dir=',
    ),
    # --- minmax ---
    (
        'the Python generator takes a minmax of a panel for one of a stream',
        'hitherto/emit.py',
        'if f in ("shift", "lead", "rolling", "bar", "zscore", "minmax", "ewm", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:\n        return kind_of(env, args[0])',
        'if f in ("shift", "lead", "rolling", "bar", "zscore", "ewm", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:\n        return kind_of(env, args[0])',
    ),
    (
        "the Python generator's minmax forgets where the bars under it end",
        'hitherto/emit.py',
        'if f in ("rolling", "zscore", "minmax", "ewm", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:\n        return bound_of(env, args[0])',
        'if f in ("rolling", "zscore", "ewm", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:\n        return bound_of(env, args[0])',
    ),
    (
        "the Python generator writes every minmax as a zscore",
        "hitherto/emit.py",
        """lambda s: 'hto_rt.%s(%s, "%s")' % (f, s(0), word(args[1])))""",
        """lambda s: 'hto_rt.%s(%s, "%s")' % ("zscore", s(0), word(args[1])))""",
    ),
    (
        "the Python generator does not know minmax",
        "hitherto/emit.py",
        'if f in ("zscore", "minmax") and len(args) == 2:',
        'if f in ("zscore",) and len(args) == 2:',
    ),
]
GEN_FILES = {rel for _, rel, _, _ in GEN_BUGS}

# Bugs in the tokenizer, parser and type checker of the Python compiler.
# They are run against every check, like the bugs in the OCaml compiler:
# the two are compared with each other, so a bug in either shows.
PY_BUGS = [
    (
        'the Python tokenizer does not know `label` is a keyword',
        'hitherto/lexer.py',
        '    "label": "LABEL",\n',
        '',
    ),
    (
        'the Python tokenizer reads a millisecond as a microsecond',
        'hitherto/lexer.py',
        '    "ms": 10**6,',
        '    "ms": 10**3,',
    ),
    (
        'the Python tokenizer counts a tab as eight columns',
        'hitherto/lexer.py',
        '        if ch in " \\t\\r":\n            i += 1\n            col += 1\n',
        '        if ch in " \\t\\r":\n            i += 1\n            col += 8 if ch == "\\t" else 1\n',
    ),
    (
        'the Python tokenizer starts a comment at a semicolon',
        'hitherto/lexer.py',
        '        if ch == "#":',
        '        if ch == ";":',
    ),
    (
        'the Python tokenizer allows a duration one nanosecond too large',
        'hitherto/lexer.py',
        '                if value > INT64_MAX:',
        '                if value > INT64_MAX + 1:',
    ),
    (
        'the Python tokenizer takes 1.5s for a duration',
        'hitherto/lexer.py',
        '                if fractional:\n                    raise LexError(',
        '                if False:\n                    raise LexError(',
    ),
    (
        'the Python parser gives + the strength of *',
        'hitherto/parser.py',
        'BINARY = {"PLUS": ("+", 1),',
        'BINARY = {"PLUS": ("+", 2),',
    ),
    (
        'the Python parser groups a - b - c to the right',
        'hitherto/parser.py',
        '            right = self.expr(strength + 1)  # +1 makes operators group to the left',
        '            right = self.expr(strength)',
    ),
    (
        'the Python parser lets a leading minus take in a whole product',
        'hitherto/parser.py',
        '            operand = self.unary()\n',
        '            operand = self.expr(2)\n',
    ),
    (
        'the Python parser does not widen an expression over its parentheses',
        'hitherto/parser.py',
        '            inner.start, inner.stop = start, self.last_stop  # widen over the parentheses\n',
        '',
    ),
    (
        'the Python parser drops the minus of a declared lag',
        'hitherto/parser.py',
        '            return -self.duration()',
        '            return self.duration()',
    ),
    (
        'the Python parser never writes a duration in minutes',
        'hitherto/parser.py',
        'UNITS = [("min", 60 * 10**9), ("s", 10**9),',
        'UNITS = [("s", 10**9),',
    ),
    (
        'the Python parser words the end of a file its own way',
        'hitherto/parser.py',
        '"syntax error: unexpected end of file"',
        '"syntax error: unexpected end of input"',
    ),
    (
        'the Python checker adds the amount of a shift to the lag',
        'hitherto/checker.py',
        'later(stream[2], direction * amount), causes)',
        'later(stream[2], amount), causes)',
    ),
    (
        'the Python checker does not hold a lag to 64 bits at the low end',
        'hitherto/checker.py',
        '    return max(lag, INT64_MIN)',
        '    return lag',
    ),
    (
        'the Python checker lets a feature have any lag',
        'hitherto/checker.py',
        '                if word == "feature" and not lag_at_most(value[2], 0):',
        '                if word == "feature" and False:',
    ),
    (
        'the Python checker gives a forward as-of the lag of its first series',
        'hitherto/checker.py',
        'return (together(left, right), left[1], FUTURE, causes + ((line, hint),))',
        'return (together(left, right), left[1], left[2], causes + ((line, hint),))',
    ),
    (
        'the Python checker gives `ever` the lag of its panel',
        'hitherto/checker.py',
        'return ("universe", panel[1], FUTURE, panel[3] + ((line, hint),))',
        'return ("universe", panel[1], panel[2], panel[3] + ((line, hint),))',
    ),
    (
        'the Python checker calls two streams together a panel',
        'hitherto/checker.py',
        '    return "panel" if "panel" in (a[0], b[0]) else "stream"',
        '    return "panel"',
    ),
    (
        'the Python checker lets a name be defined twice',
        'hitherto/checker.py',
        '        if name in env:\n            first = env[name][1]',
        '        if False:\n            first = env[name][1]',
    ),
    (
        'the Python checker gives a full-sample z-score the lag of its stream',
        'hitherto/checker.py',
        'return (stream[0], stream[1], FUTURE, stream[3] + ((line, "use `expanding`"),))',
        'return (stream[0], stream[1], stream[2], stream[3] + ((line, "use `expanding`"),))',
    ),
    (
        'the Python checker wants a lag strictly below the one it is held to',
        'hitherto/checker.py',
        '    return a <= b\n',
        '    return a < b\n',
    ),
    # --- minmax ---
    (
        "the Python checker does not know minmax",
        "hitherto/checker.py",
        'if name in ("zscore", "minmax"):',
        'if name in ("zscore",):',
    ),
    (
        "the Python checker names zscore in what it says of minmax",
        "hitherto/checker.py",
        '    fname = node.text\n    if len(node.children) != 2:\n        raise CheckProblem(\n            node.start,\n            "`%s` takes 2 arguments (a stream and a %s mode)',
        '    fname = "zscore"\n    if len(node.children) != 2:\n        raise CheckProblem(\n            node.start,\n            "`%s` takes 2 arguments (a stream and a %s mode)',
    ),
    (
        "the Python checker leaves minmax out of the list of functions in the hint",
        "hitherto/checker.py",
        "`asof`, `zscore`, \"\n        \"`minmax`, `ewm`",
        "`asof`, `zscore`, \"\n        \"`ewm`",
    ),
    (
        "the Python checker lets a full-sample minmax keep its lag",
        "hitherto/checker.py",
        '    return (stream[0], stream[1], FUTURE, stream[3] + ((line, "use `expanding`"),))',
        '    return (stream[0], stream[1], FUTURE if fname == "zscore" else stream[2], stream[3] + ((line, "use `expanding`"),))',
    ),
]

# Bugs in what is around the Python compiler: its functions, its command
# line and what pip installs. They are run against scripts/check_package.py.
PACKAGE_BUGS = [
    (
        'the functions read text one character to a byte',
        'hitherto/api.py',
        '        return source.encode("utf-8").decode("latin-1")',
        '        return source',
    ),
    (
        'an error from the functions leaves out the word error',
        'hitherto/api.py',
        'super().__init__("%s:%d:%d: error: %s" % (name, line, col, message))',
        'super().__init__("%s:%d:%d: %s" % (name, line, col, message))',
    ),
    (
        'an error from the functions gives the column as the line',
        'hitherto/api.py',
        '        self.col = col\n',
        '        self.col = line\n',
    ),
    (
        'compile_file calls the program by its file name alone',
        'hitherto/api.py',
        '    checked = _checked(raw, str(path), base_dir=os.path.dirname(abs_path), source_path=abs_path)',
        '    checked = _checked(raw, os.path.basename(str(path)), base_dir=os.path.dirname(abs_path), source_path=abs_path)',
    ),
    (
        'the generated code names the program by its whole path',
        'hitherto/api.py',
        'return Program(name, checked, emitter.program(os.path.basename(name), checked), backend=backend)',
        'return Program(name, checked, emitter.program(name, checked), backend=backend)',
    ),
    (
        'run hands inputs given by position to the wrong names',
        'hitherto/api.py',
        '        given = dict(zip(self.inputs, positional))',
        '        given = dict(zip(reversed(self.inputs), positional))',
    ),
    (
        'run lets a name override an input given by position',
        'hitherto/api.py',
        '            if name in given:\n                raise TypeError("the input `%s` was given twice" % name)\n',
        '',
    ),
    (
        'run does not notice a missing input',
        'hitherto/api.py',
        '        if missing:\n            raise TypeError(',
        '        if False:\n            raise TypeError(',
    ),
    (
        'run passes the inputs in order of name',
        'hitherto/api.py',
        '        return self._function(*[given[name] for name in self.inputs])',
        '        return self._function(*[given[name] for name in sorted(self.inputs)])',
    ),
    (
        'run takes an input the program does not have',
        'hitherto/api.py',
        '            if name not in self.inputs:\n                raise TypeError(',
        '            if False:\n                raise TypeError(',
    ),
    (
        'a program lists its labels among its features',
        'hitherto/api.py',
        'if decl["word"] == "feature"]',
        'if decl["word"] in ("feature", "label")]',
    ),
    (
        'check leaves out the inputs',
        'hitherto/api.py',
        '        for decl, value in _checked(source, name, base_dir=base_dir)\n    ]',
        '        for decl, value in _checked(source, name, base_dir=base_dir)\n        if decl["word"] != "input"\n    ]',
    ),
    (
        'the runtime is looked for in the wrong folder of a copy of the repository',
        'hitherto/api.py',
        '"runtime")\n        if not os.path.exists',
        '"rt")\n        if not os.path.exists',
    ),
    (
        'the Python command line exits with 0 for a refused program',
        'hitherto/__main__.py',
        '        sys.stdout.buffer.write(stdout_text.encode("latin-1"))\n    return code\n',
        '        sys.stdout.buffer.write(stdout_text.encode("latin-1"))\n    return 0\n',
    ),
    (
        'the Python command line writes the output file for a refused program',
        'hitherto/__main__.py',
        '    if code == 0 and out_path is not None:',
        '    if out_path is not None:',
    ),
    (
        'the Python command line prints the plain form for --ast',
        'hitherto/__main__.py',
        '        "--ast": lambda path: parser.run(path, "ast"),',
        '        "--ast": lambda path: parser.run(path, "parse"),',
    ),
    (
        'the Python command line treats a missing file as a refused program',
        'hitherto/__main__.py',
        '        sys.stderr.write("hitherto: no such file: %s\\n" % path)\n        return 2',
        '        sys.stderr.write("hitherto: no such file: %s\\n" % path)\n        return 1',
    ),
    (
        'pip does not install the module the generated code imports',
        'pyproject.toml',
        'py-modules = ["hto_rt", "hto_rt_polars", "hto_rt_stream"]',
        'py-modules = []',
    ),
    (
        'pip does not install the command',
        'pyproject.toml',
        '[project.scripts]\nhitherto = "hitherto.__main__:main"\n',
        '',
    ),
    (
        'the package claims another version than the compiler',
        'pyproject.toml',
        'version = { attr = "hitherto.version.VERSION" }',
        'version = { attr = "hitherto.version.OTHER" }',
    ),
    (
        'the scripts use htoc even when the Python compiler is asked for',
        'scripts/itch_inputs.py',
        '    if choice != "python" and os.path.exists(HTOC):',
        '    if os.path.exists(HTOC):',
    ),
    (
        'asked for htoc where it is not built, the scripts quietly use the Python compiler',
        'scripts/itch_inputs.py',
        '    if choice == "htoc":\n        raise SystemExit("htoc is not built. Run `dune build` first.")\n',
        '',
    ),
    (
        'any word is taken for a choice of compiler',
        'scripts/itch_inputs.py',
        '    if choice not in ("", "htoc", "python"):',
        '    if False:',
    ),
    (
        'the Python compiler is started without being told where its package is',
        'scripts/itch_inputs.py',
        '    return [sys.executable, "-m", "hitherto"], env',
        '    return [sys.executable, "-m", "hitherto"], None',
    ),
    (
        'the build leaves the OCaml runtime out of the package',
        'setup.py',
        'NATIVE = ["hto_rt.hpp", "hto_rt.rs", "hto_rt_incr.ml"]',
        'NATIVE = ["hto_rt.hpp", "hto_rt.rs"]',
    ),
    (
        'the build puts the native runtimes in the package folder itself, not in runtime/',
        'setup.py',
        'out = os.path.join(self.build_lib, "hitherto", "runtime")',
        'out = os.path.join(self.build_lib, "hitherto")',
    ),
    (
        'the sdist leaves out hto_rt.hpp',
        'MANIFEST.in',
        'include runtime/hto_rt.hpp runtime/hto_rt.rs runtime/hto_rt_incr.ml',
        'include runtime/hto_rt.rs runtime/hto_rt_incr.ml',
    ),
    (
        'an install looks for its runtimes only where a checkout keeps them',
        'hitherto/native.py',
        'for folder in (os.path.join(package, "runtime"), ',
        'for folder in (os.path.join(os.path.dirname(package), "runtime"), ',
    ),
    (
        '`hitherto --runtime-dir` prints the folder above the runtimes',
        'hitherto/__main__.py',
        'print(native.runtime_dir())',
        'print(os.path.dirname(native.runtime_dir()))',
    ),
    (
        "the build copies the Rust runtime under the C++ runtime's name",
        'setup.py',
        'shutil.copyfile(os.path.join(here, "runtime", name), os.path.join(out, name))',
        'shutil.copyfile(os.path.join(here, "runtime", NATIVE[1] if name == NATIVE[0] else name), os.path.join(out, name))',
    ),
]
PACKAGE_FILES = {rel for _, rel, _, _ in PACKAGE_BUGS}

# Bugs in hitherto.audit, run against scripts/check_audit.py alone: nothing
# else calls it.
AUDIT_BUGS = [
    (
        'audit takes rows after the cut for known',
        'hitherto/auditing.py',
        'old_known, new_known = np.asarray(a[1] <= cut), np.asarray(b[1] <= cut)',
        'old_known, new_known = np.asarray(a[1] >= a[1].min()), np.asarray(b[1] >= b[1].min())',
    ),
    (
        'audit leaves the row at the cut out of what is known',
        'hitherto/auditing.py',
        'old_known, new_known = np.asarray(a[1] <= cut), np.asarray(b[1] <= cut)',
        'old_known, new_known = np.asarray(a[1] < cut), np.asarray(b[1] < cut)',
    ),
    (
        'audit changes the row at the cut as well',
        'hitherto/auditing.py',
        'later = {p: np.asarray(t.stamps > cut)',
        'later = {p: np.asarray(t.stamps >= cut)',
    ),
    (
        'audit counts the steps ahead one short',
        'hitherto/auditing.py',
        'return at - int(steps.searchsorted(stamp)) + 1',
        'return at - int(steps.searchsorted(stamp))',
    ),
    (
        'audit pairs the rows of two outputs by position',
        'hitherto/auditing.py',
        'at = np.array([b[2].get(k, -1) for k in a[2]], dtype=int)',
        'at = np.array([i if i < len(b[2]) else -1 for i in range(len(a[2]))], dtype=int)',
    ),
    (
        'audit does not see a value go missing',
        'hitherto/auditing.py',
        'return (none_x != none_y) | (~none_x & ~none_y & apart)',
        'return ~none_x & ~none_y & apart',
    ),
    (
        'audit compares numbers to three digits',
        'hitherto/auditing.py',
        'tolerance=1e-9):',
        'tolerance=1e-3):',
    ),
    (
        'audit never makes a later value larger than before',
        'hitherto/auditing.py',
        '_other_values(rng, t, later[p], 3.0)',
        '_other_values(rng, t, later[p], 1 / 3.0)',
    ),
    (
        'audit passes a column that never reacts',
        'hitherto/auditing.py',
        '        elif not side.reacted:',
        '        elif False:',
    ),
    (
        'audit passes a column with no value',
        'hitherto/auditing.py',
        '        elif not side.had_value:',
        '        elif False:',
    ),
    (
        'audit passes when nothing was tested',
        'hitherto/auditing.py',
        'return bool(self.clean) and not',
        'return not',
    ),
    (
        'audit keeps every symbol trading',
        'hitherto/auditing.py',
        'if rng.random() < 0.5}\n',
        'if rng.random() < 0}\n',
    ),
    (
        'audit compares the text a short table gives instead',
        'hitherto/auditing.py',
        'if change == "end" and not set(first) & set(second):',
        'if False:',
    ),
    (
        'audit cuts the table off at the very start too',
        'hitherto/auditing.py',
        'if change == "end" and early:',
        'if False:',
    ),
    (
        'audit hands out its own table',
        'hitherto/auditing.py',
        'return new[path].copy(deep=True)',
        'return new[path]',
    ),
    (
        'audit draws a row from another symbol',
        'hitherto/auditing.py',
        'mine = codes[where]',
        'mine = codes[where] * 0',
    ),
    (
        "audit's `--audit` exits with 0 on a leak",
        'hitherto/auditing.py',
        '0 if report.ok else 1',
        '0',
    ),
    (
        'audit takes every leak for one of a fixed reach',
        'hitherto/auditing.py',
        'elif _grows(by_cut):',
        'elif False:',
    ),
    (
        'audit takes labels for features',
        'hitherto/auditing.py',
        'if name in labels or name in unstable:',
        'if name in unstable:',
    ),
    (
        'audit gives up the rows that went missing',
        'hitherto/auditing.py',
        'if len(lost):\n',
        'if False:\n',
    ),
]
AUDIT_FILES = {rel for _, rel, _, _ in AUDIT_BUGS}

# Bugs in the demo, which prints numbers people will read. They are run
# against scripts/check_demo.py, which reaches the same numbers by a
# second route. It works on invented data, so these can always be run.
DEMO_BUGS = [
    (
        "the demo correlates with the last five seconds, not the next",
        "scripts/demo.py",
        'LABEL = "label fwd_ret = lead(mid_1s, 5s) / mid_1s - 1\\n"',
        'LABEL = "label fwd_ret = mid_1s / shift(mid_1s, 5s) - 1\\n"',
    ),
    (
        "the demo's different future is the same future",
        "scripts/demo.py",
        "    values[later] = values[later] * rng.uniform(0.5, 1.5, len(later)) + rng.uniform(-1, 1, len(later))",
        "    values[later] = values[later] * 1.0",
    ),
    (
        "the demo counts rows after the cut as already known",
        "scripts/demo.py",
        "    a, b = before[before.index <= cut_time], after[after.index <= cut_time]",
        "    a, b = before, after",
    ),
    (
        "the demo's correlation counts a missing value as zero",
        "scripts/demo.py",
        "    both = both[np.isfinite(both).all(axis=1)]",
        "    both = both.fillna(0.0)",
    ),
]
DEMO_CHECK = ("demo check", [sys.executable, "scripts/check_demo.py"])
REAL_DATA_CHECK = ("real data", [sys.executable, "scripts/diff_itch.py", "--quick", "--require-tape"])
# The checks on many real stocks run on every exported day. The panel
# bugs take turns, so eight days would make the run hours longer; they
# use the one day they always used (docs/51).
os.environ.setdefault("HITHERTO_PANEL_DAYS", "2020-01-30")
PANEL_CHECK = ("many real stocks", [sys.executable, "scripts/diff_panel.py", "--quick", "--require-tape"])
# The copies of the repository are not beside itchbook, so the check is told where it is.
os.environ.setdefault("HITHERTO_ITCHBOOK", os.path.join(os.path.dirname(ROOT), "itchbook"))
ITCH_DAY_CHECK = ("a raw ITCH day, live", [sys.executable, "scripts/check_itch_day_live.py",
                                          "--day", "2019-12-30", "--no-timing"])
BASELINE_CHECK = ("a fairer baseline", [sys.executable, "scripts/fair_baseline.py"])
GEN_CHECK = ("generator differential", [sys.executable, "scripts/diff_gen.py", "1000", "0"])
PACKAGE_CHECK = ("the package", [sys.executable, "scripts/check_package.py"])
LEAK_CHECK = ("a leak that shipped", [sys.executable, "scripts/shipped_leak.py"])
POLARS_CHECK = ("polars backend", [sys.executable, "scripts/check_polars_backend.py"])
OCAML_INCR_CHECK = ("ocaml incremental", [sys.executable, "scripts/check_ocaml_panels.py", "--run"])
OCAML_INCR_LIVE_CHECK = ("ocaml incremental live", [sys.executable, "scripts/check_ocaml_live.py"])
CPP_LIVE_CHECK = ("cpp live", [sys.executable, "scripts/check_cpp_live.py"])
CPP_BACKEND_CHECK = ("cpp backend", [sys.executable, "scripts/check_cpp_backend.py"])
STREAM_LIVE_CHECK = ("stream live", [sys.executable, "scripts/check_stream_live.py"])
STREAM_BACKEND_CHECK = ("stream backend", [sys.executable, "scripts/check_stream_backend.py"])
NATIVE_RUST_CHECK = ("native operators, Rust", [sys.executable, "scripts/check_native_operators.py", "--only", "rust"])
NATIVE_CPP_CHECK = ("native operators, C++", [sys.executable, "scripts/check_native_operators.py", "--only", "cpp"])
MIXES_CHECK = ("where and clip mixes", [sys.executable, "scripts/check_native_operators.py", "--only", "python"])
RANDOM_RUST_CHECK = ("random programs, Rust", [sys.executable, "scripts/check_random_native.py", "--only", "rust"])
RANDOM_CPP_CHECK = ("random programs, C++", [sys.executable, "scripts/check_random_native.py", "--only", "cpp"])
RANDOM_LIVE_CHECK = ("random features live", [sys.executable, "scripts/check_random_live.py", "300", "0"])
ORDER_CHECK = ("input order", [sys.executable, "scripts/check_input_order.py"])
LEAN_MODEL_CHECK = ("lean model", [sys.executable, "scripts/check_lean_model.py"])
RUST_CHECK = ("rust backend", [sys.executable, "scripts/check_ir_and_rust.py"])
NAMES_CHECK = ("names", [sys.executable, "scripts/check_names.py"])
AUDIT_CHECK = ("audit", [sys.executable, "scripts/check_audit.py", "8"])
RUST_LIVE_CHECK = ("rust live", [sys.executable, "scripts/check_rust_live.py"])
LATE_CHECK = ("late rows", [sys.executable, "scripts/check_late_rows.py"])
RUST_FILES = {"runtime/hto_rt.rs", "hitherto/emit_rust.py"}
STREAM_FILES = {"runtime/hto_rt_stream.py", "hitherto/emit_stream.py"}
POLARS_FILES = {"runtime/hto_rt_polars.py", "hitherto/emit_polars.py"}
OCAML_INCR_FILES = {"runtime/hto_rt_incr.ml", "hitherto/emit_ocaml.py"}
CPP_LIVE_FILES = {"runtime/hto_rt.hpp", "hitherto/emit_cpp.py"}
# The IR is read only by the Rust, C++ and OCaml generators.
IR_FILES = {"hitherto/ir.py"}

# Whether this pandas leaves anything behind in the spread of a window of
# identical values. Version 3.0.5 does and 2.3.3 does not. Where it does
# not, the bug named RESIDUE_BUG changes nothing and cannot be caught.
RESIDUE_PROBE = """
import random
import pandas as pd
rng = random.Random(133)
values = [rng.uniform(-1e-3, 1e-3) for _ in range(rng.randrange(60, 300))] + [0.0] * 12
index = pd.to_datetime([i * 10**9 for i in range(len(values))], unit="ns", utc=True)
tail = pd.Series(values, index=index).rolling(pd.Timedelta("5s"), closed="right").std().iloc[-6:]
raise SystemExit(0 if (tail != 0).any() else 1)
"""

# Up to pandas 3.0 a grouped sum is added up the way the runtime adds up a
# bar, so leaving a bar's sum to pandas changes no digit and the bug named
# GROUPED_SUM_BUG cannot be caught. From 3.1 it can. The probe is the ten
# rows of scripts/diff_emit.py.
GROUPED_SUM_PROBE = """
import pandas as pd
rows = [-1.533, 7.881, -3.354, -6.015, -8.62, -1.021, 3.899, 0.404, 0.42, 6.616]
total = float(pd.Series(rows + [1.0]).groupby([0] * 10 + [1]).sum()[0])
raise SystemExit(0 if total != -1.3229999999999986 else 1)
"""

# Every check is run for every bug, so the output shows which ones can see it.
# OCaml has no Bitemporal to differ from.
BITEMPORAL_CHECK = ("bitemporal", [sys.executable, "scripts/check_bitemporal.py"])
CHECKS = [
    ("expect tests", ["dune", "test"]),
    ("lexer differential", [sys.executable, "scripts/diff_lexer.py", "1000", "0"]),
    ("parser differential", [sys.executable, "scripts/diff_parser.py", "1000", "0"]),
    ("checker differential", [sys.executable, "scripts/diff_check.py", "1000", "0"]),
    ("generated code", [sys.executable, "scripts/diff_emit.py", "300", "0"]),
    ("generator differential", [sys.executable, "scripts/diff_gen.py", "1000", "0"]),
    BITEMPORAL_CHECK,
    ("random leaks", [sys.executable, "scripts/check_random_leaks.py", "300", "0"]),  # nor most of what this draws
    ("lean lags", [sys.executable, "scripts/check_lean_lags.py", "300", "0"]),  # says nothing without lean
]


# The longest one check may take. A check that hangs would otherwise
# stop the run for good, and stopping it by hand makes it look like a
# check that failed, which this script counts as a bug caught.
CHECK_SECONDS = 1800
TIMED_OUT = "timed out"
ONE_AT_A_TIME = threading.Lock()
# Set by --first: stop at the first check that catches a bug. The run is
# several times shorter and still says of every bug whether some check
# catches it. It no longer says which other checks would have.
FIRST_ONLY = False


def run(cmd, cwd):
    """Run a command. Returns (exit code, output), with TIMED_OUT in place
    of the exit code if it did not finish in CHECK_SECONDS."""
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=CHECK_SECONDS)
    except subprocess.TimeoutExpired:
        return TIMED_OUT, ""
    return p.returncode, (p.stdout + p.stderr)


def try_bug(work, bug):
    """Apply one bug to the copy at `work`, run the checks, undo it.
    Returns (caught, line to print)."""
    description, rel, old, new = bug
    path = os.path.join(work, rel)
    with open(path, encoding="utf-8") as f:
        original = f.read()
    if original.count(old) != 1:
        return False, "NOT APPLIED  %s (the text to replace was found %d times)" % (
            description, original.count(old))
    with open(path, "w", encoding="utf-8") as f:
        f.write(original.replace(old, new))
    try:
        code, _ = run(["dune", "build"], work)
        if code != 0:
            return False, "DOES NOT BUILD  %s" % description
        if rel in REAL_DATA_FILES:
            checks = [REAL_DATA_CHECK]
        elif rel in PANEL_FILES:
            checks = [PANEL_CHECK]
        elif rel in ITCH_DAY_FILES:
            checks = [ITCH_DAY_CHECK]
        elif rel in BASELINE_FILES:
            checks = [BASELINE_CHECK]
        elif rel in GEN_FILES:
            checks = [GEN_CHECK, BITEMPORAL_CHECK]
        elif rel in LEAK_FILES:
            checks = [LEAK_CHECK]
        elif rel in AUDIT_FILES:
            checks = [AUDIT_CHECK]
        elif rel in PACKAGE_FILES:
            checks = [PACKAGE_CHECK, NAMES_CHECK]
        elif rel in POLARS_FILES:
            checks = [POLARS_CHECK, MIXES_CHECK]
        elif rel in STREAM_FILES:
            # The C++ live check holds the Python engine to C++ push for
            # push, which sees a row the Python engine lets out a push late.
            checks = [STREAM_LIVE_CHECK, RANDOM_LIVE_CHECK, LATE_CHECK, STREAM_BACKEND_CHECK, MIXES_CHECK, NAMES_CHECK,
                      CPP_LIVE_CHECK]
        elif rel in RUST_FILES:
            checks = [ORDER_CHECK, NATIVE_RUST_CHECK, RANDOM_RUST_CHECK, RUST_CHECK, RUST_LIVE_CHECK, NAMES_CHECK, LEAN_MODEL_CHECK]
        elif rel in OCAML_INCR_FILES:
            checks = [OCAML_INCR_CHECK, OCAML_INCR_LIVE_CHECK]
        elif rel in CPP_LIVE_FILES:
            checks = [ORDER_CHECK, CPP_LIVE_CHECK, CPP_BACKEND_CHECK, NATIVE_CPP_CHECK, RANDOM_CPP_CHECK, NAMES_CHECK]
        elif rel in IR_FILES:
            checks = [NATIVE_RUST_CHECK, NATIVE_CPP_CHECK, RUST_CHECK, RUST_LIVE_CHECK, CPP_LIVE_CHECK,
                      OCAML_INCR_LIVE_CHECK]
        elif rel == "scripts/demo.py":
            checks = [DEMO_CHECK]
        else:
            checks = CHECKS
        def run_checks():
            codes = []
            for name, cmd in checks:
                code = run(cmd, work)[0]
                codes.append((name, code))
                # With --first, one check that catches the bug is enough,
                # and the checks after it are not run. A check that did
                # not finish, or was stopped by a signal, has caught
                # nothing, so the ones after it still get their turn.
                if FIRST_ONLY and code != TIMED_OUT and isinstance(code, int) and code > 0:
                    break
            return codes

        if checks in ([PANEL_CHECK], [ITCH_DAY_CHECK]):
            # These checks hold a whole day in memory (200 stocks several
            # times over, or the whole market's book and an engine for every
            # symbol, about 7 GB). Two of them at once can run a machine out
            # of memory, so they take turns.
            with ONE_AT_A_TIME:
                codes = run_checks()
        else:
            codes = run_checks()
        caught_first = FIRST_ONLY and [name for name, code in codes if code != TIMED_OUT and isinstance(code, int) and code > 0]
        if caught_first:
            return True, "caught  %-50s by %s" % (description, caught_first[0])
        stalled = [name for name, code in codes if code == TIMED_OUT]
        if stalled:
            # No verdict: a check that never finished says nothing about the bug.
            return False, "NO RESULT  %s (%s did not finish in %d seconds)" % (
                description, ", ".join(stalled), CHECK_SECONDS)
        killed = [name for name, code in codes if isinstance(code, int) and code < 0]
        if killed:
            # No verdict either: a check stopped by a signal, as when the
            # machine runs out of memory, did not fail because of the bug.
            return False, "NO RESULT  %s (%s was stopped by a signal)" % (description, ", ".join(killed))
        by = [name for name, code in codes if code != 0]
        if by:
            return True, "caught  %-50s by %s" % (description, ", ".join(by))
        return False, "MISSED  %s" % description
    finally:
        with open(path, "w", encoding="utf-8") as f:
            f.write(original)


def main():
    global FIRST_ONLY
    jobs = min(4, os.cpu_count() or 1)
    args = sys.argv[1:]
    if "--first" in args:
        FIRST_ONLY = True
        args.remove("--first")
    if args[:1] == ["--jobs"] and len(args) == 2 and args[1].isdigit() and int(args[1]) > 0:
        jobs = int(args[1])
    elif args:
        print("usage: planted_bugs.py [--first] [--jobs N]")
        return 2

    with tempfile.TemporaryDirectory() as tmp:
        # Each worker gets its own copy of the repo, so bugs never mix.
        works = []
        for n in range(jobs):
            work = os.path.join(tmp, "copy%d" % n, "hitherto")
            # shutil.copy and not copy2: a copy keeps no old dates, because
            # macOS deletes files in its temporary folder that look more than
            # three days old, and took files out of the copies mid-run.
            shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(".git"), copy_function=shutil.copy)
            works.append(work)

        code, out = run(["dune", "build"], works[0])
        if code != 0:
            print("the unmodified copy does not build:\n" + out)
            return 2
        for name, cmd in CHECKS + [DEMO_CHECK, PACKAGE_CHECK, LEAK_CHECK, NAMES_CHECK, MIXES_CHECK, AUDIT_CHECK]:
            if run(cmd, works[0])[0] != 0:
                print("the unmodified copy fails its own %s" % name)
                return 2

        bugs, skipped = list(BUGS) + DEMO_BUGS + GEN_BUGS + PY_BUGS + PACKAGE_BUGS + AUDIT_BUGS + LEAK_BUGS, []
        if run([sys.executable, "-c", RESIDUE_PROBE], works[0])[0] != 0:
            bugs = [bug for bug in bugs if bug[0] != RESIDUE_BUG]
            skipped.append("%s (this pandas already gives exactly zero there)" % RESIDUE_BUG)
        if run([sys.executable, "-c", GROUPED_SUM_PROBE], works[0])[0] != 0:
            bugs = [bug for bug in bugs if bug[0] != GROUPED_SUM_BUG]
            skipped.append("%s (this pandas adds a group up as the runtime does)" % GROUPED_SUM_BUG)
        if run([sys.executable, "-c", "import polars"], works[0])[0] != 0:
            kept, dropped = [], []
            for bug in bugs:
                (dropped if bug[1] in POLARS_FILES else kept).append(bug)
            bugs = kept
            skipped += ["%s (polars is not installed in this Python)" % bug[0] for bug in dropped]
        if run(OCAML_INCR_CHECK[1], works[0])[0] != 0 or run(OCAML_INCR_LIVE_CHECK[1], works[0])[0] != 0:
            kept, dropped = [], []
            for bug in bugs:
                (dropped if bug[1] in OCAML_INCR_FILES else kept).append(bug)
            bugs = kept
            skipped += ["%s (OCaml Incremental check does not pass here: needs core + incremental)" % bug[0] for bug in dropped]
        if run(CPP_LIVE_CHECK[1], works[0])[0] != 0:
            kept, dropped = [], []
            for bug in bugs:
                (dropped if bug[1] in CPP_LIVE_FILES else kept).append(bug)
            bugs = kept
            skipped += ["%s (C++20 live check does not pass here: needs a C++20 compiler)" % bug[0] for bug in dropped]
        if (run(NATIVE_RUST_CHECK[1], works[0])[0] != 0 or run(RUST_CHECK[1], works[0])[0] != 0
                or run(RUST_LIVE_CHECK[1], works[0])[0] != 0):
            kept, dropped = [], []
            for bug in bugs:
                (dropped if bug[1] in RUST_FILES else kept).append(bug)
            bugs = kept
            skipped += ["%s (the Rust checks do not pass here: they need rustc)" % bug[0] for bug in dropped]
        if run(NATIVE_CPP_CHECK[1], works[0])[0] != 0:
            kept, dropped = [], []
            for bug in bugs:
                (dropped if bug[1] in CPP_LIVE_FILES else kept).append(bug)
            bugs = kept
            skipped += ["%s (the C++20 operator check does not pass here)" % bug[0] for bug in dropped]
        if run(REAL_DATA_CHECK[1], works[0])[0] == 0:
            bugs += REAL_DATA_BUGS
        else:
            skipped += [
                "%s (the real-data check does not pass here: it needs demo/data, the tape, pandas and pyarrow)"
                % bug[0]
                for bug in REAL_DATA_BUGS
            ]
        if run(PANEL_CHECK[1], works[0])[0] == 0:
            bugs += PANEL_BUGS
        else:
            skipped += [
                "%s (the check on many real stocks does not pass here: it needs demo/data/panels, "
                "the tape, pandas and pyarrow)" % bug[0]
                for bug in PANEL_BUGS
            ]
        if run(ITCH_DAY_CHECK[1], works[0])[0] == 0:
            bugs += ITCH_DAY_BUGS
        else:
            skipped += [
                "%s (the raw ITCH check does not pass here: it needs the raw file, itchbook, zlib "
                "and the exports in demo/data)" % bug[0]
                for bug in ITCH_DAY_BUGS
            ]
        if run(BASELINE_CHECK[1], works[0])[0] == 0:
            bugs += BASELINE_BUGS
        else:
            skipped += [
                "%s (the fairer baseline does not pass here: it needs demo/data/panels, pandas and pyarrow)" % bug[0]
                for bug in BASELINE_BUGS
            ]

        # The bugs whose checks take turns (ONE_AT_A_TIME) have a queue of
        # their own, which the first worker empties before it joins the
        # others. Left in the one queue, they came last and every worker
        # ended up waiting for its turn at once, with the bugs after them
        # still queued.
        todo, heavy = queue.Queue(), queue.Queue()
        for index, bug in enumerate(bugs):
            (heavy if bug[1] in PANEL_FILES | ITCH_DAY_FILES else todo).put((index, bug))
        results = {}  # index -> (caught, line)
        lock = threading.Lock()
        printed = [0]

        def worker(work, queues):
            while True:
                for source in queues:
                    try:
                        index, bug = source.get_nowait()
                        break
                    except queue.Empty:
                        continue
                else:
                    return
                outcome = try_bug(work, bug)
                with lock:
                    results[index] = outcome
                    # Print in the order of the list, as soon as each line is ready.
                    while printed[0] in results:
                        print(results[printed[0]][1], flush=True)
                        printed[0] += 1

        threads = [threading.Thread(target=worker, args=(works[0], (heavy, todo)))]
        threads += [threading.Thread(target=worker, args=(work, (todo,))) for work in works[1:]]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    for line in skipped:
        print("skipped  " + line)
    caught_all = len(results) == len(bugs) and all(caught for caught, _ in results.values())
    if not caught_all:
        print("some planted bugs were NOT caught")
    elif skipped:
        print("every planted bug that was run was caught: %d run, %d skipped" % (len(bugs), len(skipped)))
    else:
        print("every planted bug was caught")
    return 0 if caught_all else 1


if __name__ == "__main__":
    sys.exit(main())
