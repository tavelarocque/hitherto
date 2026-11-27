(* The tokens of the language.

   This module is the single definition of the token type. The lexer
   produces these values and the parser consumes the same type. Menhir
   looks for the name [token], so that is the name of the definition and
   [t] is an alias for it. *)

type token =
  (* declaration keywords *)
  | INPUT
  | LET
  | FEATURE
  | LABEL
  (* type keywords *)
  | STREAM
  | PANEL
  | UNIVERSE
  | NUM
  | DURATION_KW
  | EVENT
  | BAR
  | LAG
  (* literals and names *)
  | IDENT of string
  | NUMBER of string (* the literal exactly as written, e.g. "1" or "0.5" *)
  | DURATION of int64 (* a whole number of nanoseconds, never negative *)
  (* punctuation *)
  | COLON
  | EQUALS
  | COMMA
  | LPAREN
  | RPAREN
  | LBRACKET
  | RBRACKET
  (* operators *)
  | PLUS
  | MINUS
  | STAR
  | SLASH
  | EOF

type t = token

let to_string : t -> string = function
  | INPUT -> "INPUT"
  | LET -> "LET"
  | FEATURE -> "FEATURE"
  | LABEL -> "LABEL"
  | STREAM -> "STREAM"
  | PANEL -> "PANEL"
  | UNIVERSE -> "UNIVERSE"
  | NUM -> "NUM"
  | DURATION_KW -> "DURATION_KW"
  | EVENT -> "EVENT"
  | BAR -> "BAR"
  | LAG -> "LAG"
  | IDENT s -> "IDENT " ^ s
  | NUMBER s -> "NUMBER " ^ s
  | DURATION ns -> "DURATION " ^ Int64.to_string ns
  | COLON -> "COLON"
  | EQUALS -> "EQUALS"
  | COMMA -> "COMMA"
  | LPAREN -> "LPAREN"
  | RPAREN -> "RPAREN"
  | LBRACKET -> "LBRACKET"
  | RBRACKET -> "RBRACKET"
  | PLUS -> "PLUS"
  | MINUS -> "MINUS"
  | STAR -> "STAR"
  | SLASH -> "SLASH"
  | EOF -> "EOF"
