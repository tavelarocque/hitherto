(* The grammar: declarations, types and expressions.

   The token type is not generated here. Menhir is told to use the
   existing Token module (see the flags in lib/dune), so the %token
   lines below must match the constructors of Token.token. *)

%{
open Ast

let span (s, e) = Loc.of_lexing s e
let located v l = { v; loc = span l }
%}

%token INPUT LET FEATURE LABEL
%token STREAM PANEL UNIVERSE NUM DURATION_KW EVENT BAR LAG
%token <string> IDENT
%token <string> NUMBER
%token <int64> DURATION
%token COLON EQUALS COMMA LPAREN RPAREN LBRACKET RBRACKET
%token PLUS MINUS STAR SLASH
%token EOF

(* Operator precedence, lowest first. Operators on the same line have the
   same precedence and group to the left: a - b - c is (a - b) - c.
   UMINUS is not a token. It is a name for the precedence of a leading
   minus sign, which binds tighter than any binary operator. *)
%left PLUS MINUS
%left STAR SLASH
%nonassoc UMINUS

%start <Ast.program> program

%%

program:
  | ds = list(decl) EOF
      { ds }

decl:
  | INPUT name = IDENT COLON t = ty
      { located (Input (located name $loc(name), located t $loc(t))) $loc }
  | LET name = IDENT EQUALS e = expr
      { located (Let (located name $loc(name), None, e)) $loc }
  | LET name = IDENT COLON t = ty EQUALS e = expr
      { located (Let (located name $loc(name), Some (located t $loc(t)), e)) $loc }
  | FEATURE name = IDENT EQUALS e = expr
      { located (Feature (located name $loc(name), e)) $loc }
  | LABEL name = IDENT EQUALS e = expr
      { located (Label (located name $loc(name), e)) $loc }

ty:
  | NUM
      { TNum }
  | DURATION_KW
      { TDuration }
  | STREAM LBRACKET g = grid COMMA LAG d = signed_duration RBRACKET
      { TStream (g, d) }
  | PANEL LBRACKET g = grid COMMA LAG d = signed_duration RBRACKET
      { TPanel (g, d) }
  | UNIVERSE LBRACKET g = grid COMMA LAG d = signed_duration RBRACKET
      { TUniverse (g, d) }

grid:
  | EVENT
      { Event }
  | BAR d = DURATION
      { Bar d }

(* A declared lag may carry a sign: `lag -5ms` means the value was already
   known five milliseconds before its timestamp. *)
signed_duration:
  | d = DURATION
      { d }
  | PLUS d = DURATION
      { d }
  | MINUS d = DURATION
      { Int64.neg d }

expr:
  | e1 = expr PLUS e2 = expr
      { located (Binop (Add, e1, e2)) $loc }
  | e1 = expr MINUS e2 = expr
      { located (Binop (Sub, e1, e2)) $loc }
  | e1 = expr STAR e2 = expr
      { located (Binop (Mul, e1, e2)) $loc }
  | e1 = expr SLASH e2 = expr
      { located (Binop (Div, e1, e2)) $loc }
  | MINUS e = expr %prec UMINUS
      { located (Neg e) $loc }
  | f = fname LPAREN args = separated_list(COMMA, expr) RPAREN
      { located (Call (located f $loc(f), args)) $loc }
  | n = NUMBER
      { located (Number n) $loc }
  | d = DURATION
      { located (Duration d) $loc }
  | x = IDENT
      { located (Var x) $loc }
  | LPAREN e = expr RPAREN
      (* No node is built for the parentheses. The inner node's span is
         widened to include them, so a span always covers the full text
         of its expression. *)
      { { e with loc = span $loc } }

(* `bar` is a keyword because it also appears in types, so it has to be
   allowed here by name. Every other function is an ordinary IDENT. *)
fname:
  | x = IDENT
      { x }
  | BAR
      { "bar" }
