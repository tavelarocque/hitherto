let usage =
  "usage: htoc <file.hto>            compile to Python and print it\n\
  \       htoc <file.hto> -o <out.py>  compile to Python and write it to a file\n\
  \       htoc --tokens <file.hto>   print the tokens\n\
  \       htoc --parse <file.hto>    parse and print the program back\n\
  \       htoc --ast <file.hto>      the same, with source spans\n\
  \       htoc --check <file.hto>    type check and print each declaration's type\n\
  \       htoc --version"

let read_file path =
  let ic = open_in_bin path in
  Fun.protect
    ~finally:(fun () -> close_in ic)
    (fun () -> really_input_string ic (in_channel_length ic))

let require_file file =
  if not (Sys.file_exists file) then (
    Printf.eprintf "htoc: no such file: %s\n" file;
    exit 2)

let fail_with (l, msg) =
  Printf.eprintf "%s: error: %s\n" (Hitherto.Loc.to_string l) msg;
  exit 1

(* Print one token per line as "line:col-line:col<TAB>TOKEN", start to stop. *)
let print_tokens file =
  require_file file;
  match Hitherto.Lexer.tokens ~file (read_file file) with
  | Ok toks ->
      List.iter
        (fun (t, (l : Hitherto.Loc.t)) ->
          Printf.printf "%s\t%s\n" (Hitherto.Loc.span_to_string l)
            (Hitherto.Token.to_string t))
        toks
  | Error e -> fail_with e

let print_parsed ~(show : Hitherto.Ast.program -> string) file =
  require_file file;
  match Hitherto.Parse.program ~file (read_file file) with
  | Ok p -> print_string (show p)
  | Error e -> fail_with e

let print_checked file =
  require_file file;
  match Hitherto.Parse.program ~file (read_file file) with
  | Error e -> fail_with e
  | Ok p -> (
      match Hitherto.Check.program p with
      | Ok checked -> print_string (Hitherto.Check.report checked)
      | Error e -> fail_with e)

(* Parse, check, then generate Python. Nothing is written unless all
   three succeed. *)
let compile file (out : string option) =
  require_file file;
  match Hitherto.Parse.program ~file (read_file file) with
  | Error e -> fail_with e
  | Ok p -> (
      match Hitherto.Check.program p with
      | Error e -> fail_with e
      | Ok checked -> (
          let python = Hitherto.Emit.program ~source:(Filename.basename file) checked in
          match out with
          | None -> print_string python
          | Some path ->
              let oc = open_out_bin path in
              Fun.protect ~finally:(fun () -> close_out oc) (fun () -> output_string oc python)))

let () =
  match Array.to_list Sys.argv with
  | [ _; "--version" ] -> print_endline Hitherto.Version.version
  | [ _; "--tokens"; file ] -> print_tokens file
  | [ _; "--parse"; file ] ->
      print_parsed ~show:Hitherto.Print.program_to_string file
  | [ _; "--ast"; file ] -> print_parsed ~show:Hitherto.Print.program_with_locs file
  | [ _; "--check"; file ] -> print_checked file
  | [ _; file ] -> compile file None
  | [ _; file; "-o"; out ] -> compile file (Some out)
  | _ ->
      prerr_endline usage;
      exit 2
