{
(* The lexer: source text in, tokens out.

   Every token is paired with its source location by [tokens]. Errors
   are raised as [Error (location, message)] and never printed here. *)

open Token

exception Error of Loc.t * string

let loc lexbuf =
  Loc.of_lexing (Lexing.lexeme_start_p lexbuf) (Lexing.lexeme_end_p lexbuf)

let fail lexbuf msg = raise (Error (loc lexbuf, msg))

(* Reserved words. Everything else that looks like a name is an IDENT,
   including mode words such as `trailing` and `centred`. *)
let keyword = function
  | "input" -> Some INPUT
  | "let" -> Some LET
  | "feature" -> Some FEATURE
  | "label" -> Some LABEL
  | "Stream" -> Some STREAM
  | "Panel" -> Some PANEL
  | "Universe" -> Some UNIVERSE
  | "Num" -> Some NUM
  | "Duration" -> Some DURATION_KW
  | "event" -> Some EVENT
  | "bar" -> Some BAR
  | "lag" -> Some LAG
  | _ -> None

let ns_per_unit = function
  | "ns" -> Some 1L
  | "us" -> Some 1_000L
  | "ms" -> Some 1_000_000L
  | "s" -> Some 1_000_000_000L
  | "min" -> Some 60_000_000_000L
  | _ -> None

(* A duration literal is a whole number followed directly by a unit.
   It is stored as nanoseconds in an int64, so the arithmetic the type
   checker does on lags is exact. *)
let duration lexbuf digits unit_name =
  match ns_per_unit unit_name with
  | None ->
      fail lexbuf
        (Printf.sprintf
           "unknown duration unit `%s`; expected ns, us, ms, s or min"
           unit_name)
  | Some per -> (
      match Int64.of_string_opt digits with
      | None -> fail lexbuf "duration is too large"
      | Some n ->
          if Int64.compare n (Int64.div Int64.max_int per) > 0 then
            fail lexbuf "duration is too large"
          else DURATION (Int64.mul n per))
}

let digit = ['0'-'9']
let letter = ['a'-'z' 'A'-'Z']
let ident = (letter | '_') (letter | digit | '_')*
let int = digit+
let decimal = digit+ '.' digit+

rule token = parse
  | [' ' '\t' '\r']+        { token lexbuf }
  | '\n'                    { Lexing.new_line lexbuf; token lexbuf }
  | '#' [^ '\n']*           { token lexbuf }
  | (int as n) (ident as u) { duration lexbuf n u }
  | decimal ident
      { fail lexbuf
          "a duration must be a whole number of its unit; write 1500ms, not 1.5s" }
  | decimal as n            { NUMBER n }
  | int as n                { NUMBER n }
  | ident as s              { match keyword s with Some k -> k | None -> IDENT s }
  | ':'                     { COLON }
  | '='                     { EQUALS }
  | ','                     { COMMA }
  | '('                     { LPAREN }
  | ')'                     { RPAREN }
  | '['                     { LBRACKET }
  | ']'                     { RBRACKET }
  | '+'                     { PLUS }
  | '-'                     { MINUS }
  | '*'                     { STAR }
  | '/'                     { SLASH }
  | eof                     { EOF }
  | _ as c
      { fail lexbuf (Printf.sprintf "unexpected character `%s`" (Char.escaped c)) }

{
(* Tokenize a whole source string. The final element is always EOF. *)
let tokens ~file (src : string) : ((Token.t * Loc.t) list, Loc.t * string) result =
  let lexbuf = Lexing.from_string src in
  Lexing.set_filename lexbuf file;
  let rec go acc =
    let t = token lexbuf in
    let l = loc lexbuf in
    match t with EOF -> List.rev ((t, l) :: acc) | _ -> go ((t, l) :: acc)
  in
  match go [] with toks -> Ok toks | exception Error (l, msg) -> Error (l, msg)
}
