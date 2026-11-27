(* Source text in, syntax tree out.

   This is the one entry point that runs the lexer and the parser
   together and turns either kind of failure into the same shape of
   error: a location and a message. *)

let syntax_error (lexbuf : Lexing.lexbuf) : Loc.t * string =
  (* When the parser gives up, the lexbuf still holds the token it could
     not accept. An empty lexeme means that token was the end of file. *)
  let l = Loc.of_lexing (Lexing.lexeme_start_p lexbuf) (Lexing.lexeme_end_p lexbuf) in
  let text = Lexing.lexeme lexbuf in
  let msg =
    if String.equal text "" then "syntax error: unexpected end of file"
    else Printf.sprintf "syntax error: unexpected `%s`" text
  in
  (l, msg)

let program ~file (src : string) : (Ast.program, Loc.t * string) result =
  let lexbuf = Lexing.from_string src in
  Lexing.set_filename lexbuf file;
  match Parser.program Lexer.token lexbuf with
  | p -> Ok p
  | exception Lexer.Error (l, msg) -> Error (l, msg)
  | exception Parser.Error -> Error (syntax_error lexbuf)
