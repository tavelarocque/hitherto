(* Source locations.

   Lines and columns are 1-based. [start] is the first character of the
   span and [stop] is the position just after its last character, so a
   one-character token at line 3, column 5 has start = 3:5 and stop = 3:6.
   Columns count bytes, which equals characters for ASCII source. *)

type pos = { line : int; col : int }
type t = { file : string; start : pos; stop : pos }

let pos_of_lexing (p : Lexing.position) : pos =
  { line = p.pos_lnum; col = p.pos_cnum - p.pos_bol + 1 }

let of_lexing (s : Lexing.position) (e : Lexing.position) : t =
  { file = s.pos_fname; start = pos_of_lexing s; stop = pos_of_lexing e }

(* "line:col-line:col", start to stop, for dumps that show whole spans. *)
let span_to_string (l : t) : string =
  Printf.sprintf "%d:%d-%d:%d" l.start.line l.start.col l.stop.line l.stop.col

(* "file:line:col", the form editors and terminals know how to jump to. *)
let to_string (l : t) : string =
  Printf.sprintf "%s:%d:%d" l.file l.start.line l.start.col
